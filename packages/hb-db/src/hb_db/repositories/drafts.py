"""Drafts, extraction audit rows, budgets and report delivery claims."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from hb_core import DraftStatus, MonthPeriod, utcnow
from hb_db.models import Budget, Draft, Extraction, ReportDelivery

DRAFT_TTL = timedelta(hours=6)


# --------------------------------------------------------------------------- drafts


async def create_draft(
    session: AsyncSession,
    *,
    household_id: UUID,
    user_id: UUID,
    chat_id: int,
    payload: dict[str, Any],
    confidence: float,
    ttl: timedelta = DRAFT_TTL,
    batch_id: UUID | None = None,
) -> Draft:
    draft = Draft(
        household_id=household_id,
        user_id=user_id,
        chat_id=chat_id,
        batch_id=batch_id,
        payload=payload,
        confidence=confidence,
        status=DraftStatus.PENDING,
        expires_at=utcnow() + ttl,
    )
    session.add(draft)
    await session.flush()
    return draft


async def get_draft(session: AsyncSession, draft_id: UUID) -> Draft | None:
    return await session.get(Draft, draft_id)


async def set_draft_message(session: AsyncSession, draft: Draft, message_id: int) -> Draft:
    draft.message_id = message_id
    session.add(draft)
    await session.flush()
    return draft


async def update_draft_payload(
    session: AsyncSession, draft: Draft, payload: dict[str, Any], confidence: float
) -> Draft:
    draft.payload = payload
    draft.confidence = confidence
    session.add(draft)
    await session.flush()
    return draft


async def close_draft(session: AsyncSession, draft: Draft, status: DraftStatus) -> Draft:
    draft.status = status
    session.add(draft)
    await session.flush()
    return draft


async def list_batch(session: AsyncSession, batch_id: UUID) -> list[Draft]:
    """Every draft of one multi-line message, in creation order."""
    result = await session.execute(
        select(Draft).where(Draft.batch_id == batch_id).order_by(Draft.created_at)
    )
    return list(result.scalars())


async def saved_drafts_by_message(
    session: AsyncSession, *, chat_id: int, message_id: int
) -> list[Draft]:
    """Saved drafts whose message is ``message_id`` in ``chat_id`` — a reply to it can correct them.

    A single-line draft gives one row; a saved batch gives one per line, in save order.
    """
    result = await session.execute(
        select(Draft)
        .where(
            Draft.chat_id == chat_id,
            Draft.message_id == message_id,
            Draft.status == DraftStatus.SAVED,
            Draft.transaction_id.is_not(None),
        )
        .order_by(Draft.created_at, Draft.id)
    )
    return list(result.scalars())


async def latest_pending_draft(session: AsyncSession, user_id: UUID) -> Draft | None:
    result = await session.execute(
        select(Draft)
        .where(
            Draft.user_id == user_id,
            Draft.status == DraftStatus.PENDING,
            Draft.expires_at > utcnow(),
        )
        .order_by(Draft.created_at.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def expire_drafts(session: AsyncSession) -> int:
    result = await session.execute(
        update(Draft)
        .where(Draft.status == DraftStatus.PENDING, Draft.expires_at <= utcnow())
        .values(status=DraftStatus.DISCARDED)
    )
    return int(result.rowcount or 0)


async def purge_old_drafts(session: AsyncSession, *, days: int = 30) -> int:
    cutoff = utcnow() - timedelta(days=days)
    result = await session.execute(
        delete(Draft).where(Draft.status != DraftStatus.PENDING, Draft.created_at < cutoff)
    )
    return int(result.rowcount or 0)


# --------------------------------------------------------------------------- extractions


async def record_extraction(
    session: AsyncSession,
    *,
    draft_id: UUID | None,
    provider: str,
    model: str,
    capability: str,
    latency_ms: int = 0,
    tokens_in: int = 0,
    tokens_out: int = 0,
    raw_response: dict[str, Any] | None = None,
    validation_error: str | None = None,
    fell_back_from: str | None = None,
) -> Extraction:
    row = Extraction(
        draft_id=draft_id,
        provider=provider[:40],
        model=model[:80],
        capability=capability[:40],
        latency_ms=latency_ms,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        raw_response=raw_response,
        validation_error=validation_error,
        fell_back_from=fell_back_from,
    )
    session.add(row)
    await session.flush()
    return row


async def recent_extractions(session: AsyncSession, *, limit: int = 20) -> list[Extraction]:
    result = await session.execute(
        select(Extraction).order_by(Extraction.created_at.desc()).limit(limit)
    )
    return list(result.scalars())


# --------------------------------------------------------------------------- budgets


async def upsert_budget(
    session: AsyncSession,
    *,
    household_id: UUID,
    category_id: UUID,
    period: MonthPeriod | str,
    limit_minor: int,
    currency: str = "IDR",
) -> Budget:
    key = period.key if isinstance(period, MonthPeriod) else period
    statement = (
        pg_insert(Budget)
        .values(
            household_id=household_id,
            category_id=category_id,
            period=key,
            limit_minor=limit_minor,
            currency=currency,
        )
        .on_conflict_do_update(
            constraint="uq_budgets_household_category_period",
            set_={"limit_minor": limit_minor, "currency": currency},
        )
        .returning(Budget)
    )
    result = await session.execute(statement)
    await session.flush()
    return result.scalar_one()


async def delete_budget(
    session: AsyncSession, *, household_id: UUID, category_id: UUID, period: MonthPeriod | str
) -> bool:
    key = period.key if isinstance(period, MonthPeriod) else period
    result = await session.execute(
        delete(Budget).where(
            Budget.household_id == household_id,
            Budget.category_id == category_id,
            Budget.period == key,
        )
    )
    return bool(result.rowcount)


# --------------------------------------------------------------------------- reports


async def claim_delivery(
    session: AsyncSession, *, household_id: UUID, period: MonthPeriod | str
) -> bool:
    """Atomically claim the right to send a month's report.

    ``True`` means this process won the claim and should send; ``False`` means another run
    (or an earlier start after a restart) already did. This is what makes the cron idempotent.
    """
    key = period.key if isinstance(period, MonthPeriod) else period
    result = await session.execute(
        pg_insert(ReportDelivery)
        .values(household_id=household_id, period=key)
        .on_conflict_do_nothing(index_elements=["household_id", "period"])
        .returning(ReportDelivery.household_id)
    )
    claimed = result.scalar_one_or_none() is not None
    await session.flush()
    return claimed


async def release_delivery(
    session: AsyncSession, *, household_id: UUID, period: MonthPeriod | str
) -> None:
    """Give the claim back if sending failed, so the next run can retry."""
    key = period.key if isinstance(period, MonthPeriod) else period
    await session.execute(
        delete(ReportDelivery).where(
            ReportDelivery.household_id == household_id, ReportDelivery.period == key
        )
    )
    await session.flush()

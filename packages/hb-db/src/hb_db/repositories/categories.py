"""Categories: global seeds plus optional household-owned additions."""

from __future__ import annotations

from uuid import UUID, uuid5

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from hb_core import ALL_CATEGORIES, DEFAULT_CATEGORY, Category, CategoryKind, get_category
from hb_db.models import Category as CategoryRow

#: Stable namespace so re-seeding never duplicates and ids never churn.
CATEGORY_NAMESPACE = UUID("6f1b1a4e-0f5a-5c1e-9d3a-6f0c2b7d8e11")


def global_category_id(slug: str) -> UUID:
    return uuid5(CATEGORY_NAMESPACE, f"category:{slug}")


async def ensure_global_categories(session: AsyncSession) -> int:
    """Insert the taxonomy, idempotently. Returns how many rows were actually created."""
    values = [
        {
            "id": global_category_id(category.slug),
            "household_id": None,
            "slug": category.slug,
            "name": category.name,
            "kind": category.kind,
            "icon": category.icon,
            "is_system": True,
        }
        for category in ALL_CATEGORIES
    ]
    statement = (
        pg_insert(CategoryRow)
        .values(values)
        .on_conflict_do_nothing(index_elements=["id"])
        .returning(CategoryRow.id)
    )
    result = await session.execute(statement)
    return len(result.scalars().all())


async def list_categories(
    session: AsyncSession,
    household_id: UUID,
    *,
    kind: CategoryKind | None = None,
) -> list[CategoryRow]:
    """Globals first, then this household's own, both ordered like the taxonomy."""
    statement = select(CategoryRow).where(
        (CategoryRow.household_id == household_id) | (CategoryRow.household_id.is_(None))
    )
    if kind is not None:
        statement = statement.where(CategoryRow.kind == kind)
    result = await session.execute(
        statement.order_by(CategoryRow.is_system.desc(), CategoryRow.name)
    )
    return list(result.scalars())


async def get_by_slug(session: AsyncSession, household_id: UUID, slug: str) -> CategoryRow | None:
    """Household override wins over the global row with the same slug."""
    statement = (
        select(CategoryRow)
        .where(
            CategoryRow.slug == slug,
            (CategoryRow.household_id == household_id) | (CategoryRow.household_id.is_(None)),
        )
        .order_by(CategoryRow.household_id.is_(None))
        .limit(1)
    )
    result = await session.execute(statement)
    return result.scalar_one_or_none()


async def resolve(
    session: AsyncSession,
    household_id: UUID,
    slug: str | None,
    *,
    kind: CategoryKind = CategoryKind.EXPENSE,
) -> CategoryRow:
    """Never fail on an unknown slug: fall back to the taxonomy default."""
    fallback = get_category(slug if slug else DEFAULT_CATEGORY)
    if slug:
        found = await get_by_slug(session, household_id, slug)
        if found is not None:
            return found
    row = await get_by_slug(session, household_id, fallback.slug)
    if row is not None:
        return row
    # First run: seeds missing entirely, so create the global row on demand.
    await ensure_global_categories(session)
    row = await get_by_slug(session, household_id, fallback.slug)
    if row is None:  # pragma: no cover - only if the seed itself is broken
        raise LookupError(f"category seed missing for {fallback.slug}")
    return row


async def create_household_category(
    session: AsyncSession,
    *,
    household_id: UUID,
    slug: str,
    name: str,
    kind: CategoryKind = CategoryKind.EXPENSE,
    icon: str = "📦",
) -> CategoryRow:
    row = CategoryRow(
        household_id=household_id,
        slug=slug.strip().lower()[:40],
        name=name.strip()[:60],
        kind=kind,
        icon=icon[:8],
        is_system=False,
    )
    session.add(row)
    await session.flush()
    return row


def as_domain(row: CategoryRow, keywords: tuple[str, ...] = ()) -> Category:
    return Category(
        slug=row.slug,
        name=row.name,
        kind=row.kind if isinstance(row.kind, CategoryKind) else CategoryKind(row.kind),
        icon=row.icon,
        keywords=keywords,
    )

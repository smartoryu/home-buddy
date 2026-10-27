"""The extraction contract: coercions and the deterministic confidence checks."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from hb_core.models import ExtractedItem, ExtractedTransaction


def test_coerces_models_loose_output() -> None:
    tx = ExtractedTransaction.model_validate(
        {
            "amount": "Rp 45.000",
            "currency": "idr",
            "occurred_at": "12/10",
            "merchant": "  Sate   Taichan ",
            "category_slug": "Food",
            "confidence": 0.8,
        }
    )
    assert tx.amount == 45_000
    assert tx.currency == "IDR"
    assert tx.occurred_at is not None
    assert tx.occurred_at.month == 10
    assert tx.merchant == "Sate Taichan"
    assert tx.category_slug == "lain-lain"  # unknown slug falls back, visibly


def test_rejects_non_positive_amount() -> None:
    try:
        ExtractedTransaction.model_validate({"amount": 0})
    except ValueError as exc:
        assert "greater than zero" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("amount 0 should not validate")


def test_items_total_and_confidence_downgrade_on_mismatch() -> None:
    tx = ExtractedTransaction.model_validate(
        {
            "amount": 45_000,
            "items": [
                {"name": "Nasi", "total_amount": 25_000},
                {"name": "Es teh", "total_amount": 10_000},
            ],
            "confidence": 0.92,
        }
    )
    assert tx.items_total == 35_000

    checked = tx.with_confidence_checks()
    assert checked.confidence == 0.45
    assert checked.needs_review


def test_matching_items_keep_confidence() -> None:
    tx = ExtractedTransaction.model_validate(
        {
            "amount": 45_000,
            "items": [{"name": "Paket", "total_amount": 45_000}],
            "confidence": 0.9,
        }
    )
    assert not tx.with_confidence_checks().needs_review


def test_future_date_downgrades() -> None:
    future = datetime.now(UTC) + timedelta(days=40)
    tx = ExtractedTransaction(amount=10_000, occurred_at=future, confidence=0.95)
    assert tx.with_confidence_checks().confidence == 0.4


def test_qty_defaults_to_one_and_never_zero() -> None:
    item = ExtractedItem.model_validate({"name": "Kopi", "qty": 0, "total_amount": 20_000})
    assert item.qty == 1


def test_iso_strings_with_offsets_survive_a_json_round_trip() -> None:
    """Draft payloads live in JSONB, so a datetime comes back as an ISO string."""
    tx = ExtractedTransaction.model_validate(
        {"amount": 1000, "occurred_at": "2026-10-12T19:30:00+07:00"}
    )
    assert tx.occurred_at is not None
    assert tx.occurred_at.hour == 19
    assert tx.occurred_at.utcoffset() is not None

    round_tripped = ExtractedTransaction.model_validate(tx.model_dump(mode="json"))
    assert round_tripped.occurred_at == tx.occurred_at

    naive = ExtractedTransaction.model_validate(
        {"amount": 1000, "occurred_at": "2026-10-12T19:30:00"}
    )
    assert naive.occurred_at is not None and naive.occurred_at.hour == 19

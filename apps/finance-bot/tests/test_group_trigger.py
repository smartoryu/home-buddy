"""The group-chat trigger: 'catat' AND an amount, nothing else."""

from __future__ import annotations

import pytest

from finance_bot.services import text as text_service


@pytest.mark.parametrize(
    "message",
    [
        "catat makan siang 45rb",
        "CATAT bensin 100.000",
        "catat gajian 8jt",
        "catat Rp 45.000 di warung",
        "Catat 26 Oktober\nBubur 16rb\nBensin 200rb",
        "catat 2 kopi 30rb",
    ],
)
def test_trigger_and_amount_is_a_group_entry(message: str) -> None:
    assert text_service.is_group_entry(message)


@pytest.mark.parametrize(
    "message",
    [
        "makan siang 45rb",  # amount, no trigger
        "bensin 100rb",
        "catat makan siang",  # trigger, no amount
        "catat",
        "catatan 45rb",  # a different word
        "tolong catat 45rb",  # trigger must be the first word
        "@homebuddy_fina_bot catat 45rb",
        "",
        "sudah sampai?",
    ],
)
def test_anything_else_is_not_an_entry(message: str) -> None:
    assert not text_service.is_group_entry(message)


def test_strip_group_trigger_leaves_the_rest_alone() -> None:
    assert text_service.strip_group_trigger("catat makan siang 45rb") == "makan siang 45rb"
    assert text_service.strip_group_trigger("  CATAT   bensin 2,5rb ") == "bensin 2,5rb"
    assert text_service.strip_group_trigger("catat") == ""
    assert text_service.strip_group_trigger("catatan 45rb") is None
    assert text_service.strip_group_trigger("") is None


def test_has_amount_is_deterministic() -> None:
    assert text_service.has_amount("belanja 120rb")
    assert text_service.has_amount("Rp 45.000")
    assert not text_service.has_amount("tidak ada angka sama sekali")

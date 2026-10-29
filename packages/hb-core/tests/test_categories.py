"""The taxonomy must stay coherent: unique slugs, sane labels, no orphan defaults."""

from __future__ import annotations

import pytest

from hb_core.categories import (
    ALL_CATEGORIES,
    CATEGORIES_BY_SLUG,
    DEFAULT_CATEGORY,
    EXPENSE_CATEGORIES,
    INCOME_CATEGORIES,
    CategoryKind,
    categories_for,
    get_category,
    guess_category,
    slug_list,
)


def test_slugs_are_unique() -> None:
    slugs = [category.slug for category in ALL_CATEGORIES]
    assert len(slugs) == len(set(slugs))


def test_every_category_has_a_label_and_icon() -> None:
    for category in ALL_CATEGORIES:
        assert category.name
        assert category.icon
        assert category.label.startswith(category.icon)


def test_defaults_exist() -> None:
    assert DEFAULT_CATEGORY in CATEGORIES_BY_SLUG
    assert get_category("gaji").kind is CategoryKind.INCOME


def test_unknown_slug_falls_back_instead_of_raising() -> None:
    assert get_category("food").slug == DEFAULT_CATEGORY
    assert get_category(None).slug == DEFAULT_CATEGORY
    assert get_category("  MAKAN ").slug == "makan"


def test_kind_filters() -> None:
    assert categories_for(CategoryKind.EXPENSE) == EXPENSE_CATEGORIES
    assert categories_for(CategoryKind.INCOME) == INCOME_CATEGORIES
    assert set(slug_list(CategoryKind.INCOME)) == {c.slug for c in INCOME_CATEGORIES}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("kopi susu 25rb", "makan"),
        ("bensin pertamax 100rb", "transport"),
        ("belanja bulanan indomaret", "belanja"),
        ("tagihan listrik pln", "tagihan"),
        ("obat apotek", "kesehatan"),
        ("netflix langganan", "hiburan"),
        ("servis AC rumah", "rumah"),
        ("buku kuliah", "pendidikan"),
        ("tidak jelas apa ini", "lain-lain"),
    ],
)
def test_keyword_guess(text: str, expected: str) -> None:
    assert guess_category(text).slug == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Brands people type instead of the category name.
        ("Starbucks 100rb", "makan"),
        ("kfc 50rb", "makan"),
        ("mixue 15rb", "makan"),
        ("janji jiwa 18rb", "makan"),
        ("subscribe prime 25rb", "hiburan"),
        ("vidio 30rb", "hiburan"),
        ("maxim 30rb", "transport"),
        ("spbu shell 200rb", "transport"),
        ("tokped 150rb", "belanja"),
        ("tiktok shop 99rb", "belanja"),
        ("telkomsel 50rb", "tagihan"),
        ("biznet 400rb", "tagihan"),
        ("kimia farma 75rb", "kesehatan"),
        ("mesin cuci 2jt", "rumah"),
        ("bimbel 800rb", "pendidikan"),
        # A tie between "air" (tagihan) and "air mineral" (makan) resolves to the item.
        ("air mineral 5rb", "makan"),
    ],
)
def test_merchant_keywords(text: str, expected: str) -> None:
    assert guess_category(text).slug == expected


def test_keyword_guess_respects_kind() -> None:
    assert guess_category("gaji bulan ini", kind=CategoryKind.INCOME).slug == "gaji"

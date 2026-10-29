"""The category taxonomy.

Seeded into every household, never deleted — a category that disappears would orphan history.
Households may add their own later; these are the shared defaults, and the slugs are what the AI
is asked to return so a model change never rewrites the ledger's vocabulary.
"""

from __future__ import annotations

import re
from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class CategoryKind(StrEnum):
    EXPENSE = "expense"
    INCOME = "income"


class Category(BaseModel):
    """A category as the rest of the app sees it."""

    model_config = ConfigDict(frozen=True)

    slug: str
    name: str
    kind: CategoryKind
    icon: str
    #: Used for instant, offline guesses and for the quick-pick keyboard.
    keywords: tuple[str, ...] = ()

    @property
    def label(self) -> str:
        return f"{self.icon} {self.name}"


EXPENSE_CATEGORIES: tuple[Category, ...] = (
    Category(
        slug="makan",
        name="Makan & Minum",
        kind=CategoryKind.EXPENSE,
        icon="🍜",
        keywords=(
            "makan",
            "minum",
            "kopi",
            "resto",
            "restoran",
            "warung",
            "kafe",
            "cafe",
            "sate",
            "nasi",
            "ayam",
            "bakso",
            "mie",
            "pizza",
            "burger",
            "martabak",
            "gofood",
            "grabfood",
            "shopeefood",
            "sarapan",
            "siang",
            "malam",
            "jajan",
            "bubur",
            "ramen",
            "soto",
            "siomay",
            "dimsum",
            "roti",
            "kue",
            "donat",
            "gorengan",
            "camilan",
            "jus",
            "susu",
            "teh",
            "es",
            # Coffee chains and fast food people actually name.
            "starbucks",
            "kfc",
            "mcd",
            "mcdonald",
            "mcdonalds",
            "burger king",
            "janji jiwa",
            "kopi kenangan",
            "chatime",
            "mixue",
            "dunkin",
            "pizza hut",
            "hokben",
            "yoshinoya",
            "warteg",
            "padang",
            "bakmi",
            "sushi",
            "bebek",
            "geprek",
            "seblak",
            "batagor",
            "cilok",
            "pempek",
            "rendang",
            "rawon",
            "kantin",
            "foodcourt",
            "air mineral",
        ),
    ),
    Category(
        slug="transport",
        name="Transport",
        kind=CategoryKind.EXPENSE,
        icon="🛵",
        keywords=(
            "transport",
            "bensin",
            "pertalite",
            "pertamax",
            "gojek",
            "grab",
            "ojek",
            "ojol",
            "taxi",
            "taksi",
            "parkir",
            "tol",
            "krl",
            "mrt",
            "transjakarta",
            "bus",
            "travel",
            "tiket",
            "maxim",
            "indriver",
            "shell",
            "pertamina",
            "spbu",
            "damri",
            "angkot",
            "traveloka",
            "kereta",
            "pesawat",
            "bandara",
        ),
    ),
    Category(
        slug="belanja",
        name="Belanja",
        kind=CategoryKind.EXPENSE,
        icon="🛒",
        keywords=(
            "belanja",
            "indomaret",
            "alfamart",
            "supermarket",
            "hypermart",
            "transmart",
            "sayur",
            "buah",
            "dapur",
            "groceries",
            "shopee",
            "tokopedia",
            "lazada",
            "tokped",
            "tiktok shop",
            "blibli",
            "superindo",
            "indogrosir",
            "ranch market",
            "ikea",
            "ace hardware",
            "informa",
            "mr diy",
            "uniqlo",
            "miniso",
            "alfamidi",
            "lawson",
            "family mart",
        ),
    ),
    Category(
        slug="tagihan",
        name="Tagihan",
        kind=CategoryKind.EXPENSE,
        icon="🧾",
        keywords=(
            "tagihan",
            "listrik",
            "pln",
            "air",
            "pdam",
            "internet",
            "indihome",
            "wifi",
            "pulsa",
            "kuota",
            "paket data",
            "bpjs",
            "asuransi",
            "cicilan",
            "kartu kredit",
            "sewa",
            "kos",
            "telkomsel",
            "indosat",
            "im3",
            "xl",
            "axis",
            "smartfren",
            "byu",
            "biznet",
            "myrepublic",
            "first media",
            "pascabayar",
            "iuran",
            "token listrik",
        ),
    ),
    Category(
        slug="kesehatan",
        name="Kesehatan",
        kind=CategoryKind.EXPENSE,
        icon="💊",
        keywords=(
            "kesehatan",
            "obat",
            "apotek",
            "apotik",
            "dokter",
            "klinik",
            "rumah sakit",
            "rs",
            "vitamin",
            "gym",
            "olahraga",
            "kimia farma",
            "guardian",
            "watsons",
            "halodoc",
            "alodokter",
            "vaksin",
            "imunisasi",
            "dokter gigi",
            "fisioterapi",
        ),
    ),
    Category(
        slug="hiburan",
        name="Hiburan",
        kind=CategoryKind.EXPENSE,
        icon="🎬",
        keywords=(
            "hiburan",
            "bioskop",
            "film",
            "netflix",
            "spotify",
            "youtube",
            "game",
            "steam",
            "konser",
            "liburan",
            "jalan-jalan",
            "hotel",
            "subscribe",
            "subscription",
            "langganan",
            "prime",
            "disney",
            "vidio",
            "viu",
            "wetv",
            "iqiyi",
            "canva",
            "apple music",
            "joox",
            "playstation",
            "nintendo",
            "cgv",
            "xxi",
            "cinema",
            "museum",
            "wisata",
            "dufan",
        ),
    ),
    Category(
        slug="rumah",
        name="Rumah",
        kind=CategoryKind.EXPENSE,
        icon="🏠",
        keywords=(
            "rumah",
            "perabot",
            "furniture",
            "service",
            "servis",
            "perbaikan",
            "cat",
            "sabun",
            "deterjen",
            "kebersihan",
            "galon",
            "sapu",
            "pel",
            "lampu",
            "kasur",
            "bantal",
            "sprei",
            "kompor",
            "kulkas",
            "mesin cuci",
            "ac",
            "tukang",
            "renovasi",
            "keramik",
            "pipa",
        ),
    ),
    Category(
        slug="pendidikan",
        name="Pendidikan",
        kind=CategoryKind.EXPENSE,
        icon="🎓",
        keywords=(
            "pendidikan",
            "sekolah",
            "kuliah",
            "kursus",
            "buku",
            "les",
            "spp",
            "uang pangkal",
            "seminar",
            "bimbel",
            "privat",
            "kampus",
            "universitas",
            "beasiswa",
            "workshop",
            "pelatihan",
            "kelas",
        ),
    ),
    Category(
        slug="lain-lain",
        name="Lain-lain",
        kind=CategoryKind.EXPENSE,
        icon="📦",
        keywords=("lain", "lainnya", "misc", "donasi", "hadiah", "kado"),
    ),
)

INCOME_CATEGORIES: tuple[Category, ...] = (
    Category(
        slug="gaji",
        name="Gaji",
        kind=CategoryKind.INCOME,
        icon="💰",
        keywords=("gaji", "gajian", "salary", "upah", "honor", "bonus", "thr", "fee"),
    ),
    Category(
        slug="pemasukan-lain",
        name="Pemasukan Lain",
        kind=CategoryKind.INCOME,
        icon="🪙",
        keywords=("pemasukan", "income", "transfer masuk", "cashback", "refund", "jual"),
    ),
)

ALL_CATEGORIES: tuple[Category, ...] = EXPENSE_CATEGORIES + INCOME_CATEGORIES
CATEGORIES_BY_SLUG: dict[str, Category] = {category.slug: category for category in ALL_CATEGORIES}

DEFAULT_CATEGORY = "lain-lain"
DEFAULT_INCOME_CATEGORY = "pemasukan-lain"


def get_category(slug: str | None) -> Category:
    """Look up a slug, falling back to ``lain-lain`` instead of raising.

    A model that invents ``food`` should produce a usable draft, not an exception — the fallback
    is visible in the draft keyboard, so the user can correct it in one tap.
    """
    if slug is None:
        return CATEGORIES_BY_SLUG[DEFAULT_CATEGORY]
    return CATEGORIES_BY_SLUG.get(slug.strip().lower(), CATEGORIES_BY_SLUG[DEFAULT_CATEGORY])


def categories_for(kind: CategoryKind) -> tuple[Category, ...]:
    return EXPENSE_CATEGORIES if kind is CategoryKind.EXPENSE else INCOME_CATEGORIES


def guess_category(text: str, *, kind: CategoryKind = CategoryKind.EXPENSE) -> Category:
    """Cheap keyword guess — used for the fallback path and as a hint to the model.

    Keywords match on word boundaries, not substrings: "es" must catch "es teh" without also
    matching "pesan", and that is what makes short keywords safe to keep in the taxonomy.
    """
    haystack = text.lower()
    best: Category | None = None
    best_hits = 0
    for category in categories_for(kind):
        hits = sum(
            1 for keyword in category.keywords if re.search(rf"\b{re.escape(keyword)}\b", haystack)
        )
        if hits > best_hits:
            best, best_hits = category, hits
    default = DEFAULT_CATEGORY if kind is CategoryKind.EXPENSE else DEFAULT_INCOME_CATEGORY
    return best or CATEGORIES_BY_SLUG[default]


def slug_list(kind: CategoryKind | None = None) -> list[str]:
    """Slugs to offer the model as an enum."""
    if kind is None:
        return [category.slug for category in ALL_CATEGORIES]
    return [category.slug for category in categories_for(kind)]

"""Extraction: prompt + router + deterministic post-checks.

Two entry points, one contract:

* :func:`extract_receipt` — a photo of a struk goes to a vision-capable provider.
* :func:`extract_text` — a sentence goes to the cheap text provider first.

Both return an :class:`~hb_ai.router.Extraction` whose ``data`` is an
:class:`~hb_core.ExtractedTransaction` that has already been through
``with_confidence_checks()`` — so a receipt whose items do not add up arrives at the bot with
lower confidence and therefore opens in edit mode.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime
from importlib import resources

from hb_ai.config import Registry
from hb_ai.router import Extraction, Router, Runner
from hb_core import DEFAULT_CURRENCY, DEFAULT_TIMEZONE, ExtractedTransaction, MonthPeriod, slug_list
from hb_core.time import human_date, parse_day_month, utcnow

SUPPORTED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}

JSON_EXAMPLE = """Example of the exact JSON to return:

{
  "amount": 45500,
  "currency": "IDR",
  "occurred_at": "2026-10-12T19:30:00+07:00",
  "merchant": "Sate Taichan Senayan",
  "category_slug": "makan",
  "kind": "expense",
  "items": [
    {"name": "Sate ayam", "qty": 2, "unit_amount": 20000, "total_amount": 40000},
    {"name": "Es teh manis", "qty": 1, "unit_amount": 5000, "total_amount": 5000}
  ],
  "note": "termasuk service 1.000",
  "confidence": 0.86
}"""


@dataclass(frozen=True, slots=True)
class ExtractionOptions:
    currency: str = DEFAULT_CURRENCY
    timezone: str = DEFAULT_TIMEZONE
    now: datetime | None = None

    def today(self) -> str:
        moment = self.now or utcnow()
        return human_date(moment, self.timezone)


def _prompt_text(name: str) -> str:
    return resources.files("hb_ai").joinpath(f"prompts/{name}.md").read_text(encoding="utf-8")


def build_system_prompt(kind: str, options: ExtractionOptions) -> str:
    """Fill the prompt template. ``string.Template`` so the JSON example needs no escaping."""
    from string import Template

    template = Template(_prompt_text(kind))
    categories = ", ".join(f"`{slug}`" for slug in slug_list())
    return template.substitute(
        schema=_schema_block(),
        categories=categories,
        today=options.today(),
        timezone=options.timezone,
        example=JSON_EXAMPLE,
    )


def _schema_block() -> str:
    return (
        "The JSON object must have exactly these keys: "
        '`amount` (integer, > 0), `currency` (3-letter code, default "IDR"), '
        "`occurred_at` (ISO 8601 with offset, or null), `merchant` (string or null), "
        '`category_slug` (string from the list below), `kind` ("expense" or "income"), '
        "`items` (array of {name, qty, unit_amount, total_amount}), "
        "`note` (string or null), `confidence` (number 0–1)."
    )


def data_url(image: bytes, mime: str = "image/jpeg") -> str:
    normalized = (mime or "image/jpeg").lower()
    if normalized not in SUPPORTED_IMAGE_TYPES:
        normalized = "image/jpeg"
    encoded = base64.b64encode(image).decode("ascii")
    return f"data:{normalized};base64,{encoded}"


async def extract_receipt(
    router: Runner,
    image: bytes,
    *,
    mime: str = "image/jpeg",
    options: ExtractionOptions | None = None,
    capability: str = "vision.receipt",
) -> Extraction[ExtractedTransaction]:
    opts = options or ExtractionOptions()
    messages: list[dict[str, object]] = [
        {"role": "system", "content": build_system_prompt("receipt", opts)},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Baca struk ini dan kembalikan JSON."},
                {"type": "image_url", "image_url": {"url": data_url(image, mime)}},
            ],
        },
    ]
    result = await router.run(
        capability=capability,
        schema=ExtractedTransaction,
        messages=messages,
        vision=True,
    )
    return _with_checks(result, opts)


async def extract_text(
    router: Runner,
    text: str,
    *,
    options: ExtractionOptions | None = None,
    capability: str = "text.parse",
) -> Extraction[ExtractedTransaction]:
    opts = options or ExtractionOptions()
    messages: list[dict[str, object]] = [
        {"role": "system", "content": build_system_prompt("text", opts)},
        {"role": "user", "content": text.strip()},
    ]
    result = await router.run(
        capability=capability,
        schema=ExtractedTransaction,
        messages=messages,
        vision=False,
    )
    return _with_checks(result, opts)


def _with_checks(
    result: Extraction[ExtractedTransaction], options: ExtractionOptions
) -> Extraction[ExtractedTransaction]:
    """Apply the deterministic checks and normalise the date into the household timezone."""
    data = result.data
    if data.occurred_at is None:
        data = data.model_copy(update={"occurred_at": options.now or utcnow()})
    result.data = data.with_confidence_checks(tz_name=options.timezone)
    return result


def router_from_registry(registry: Registry, clients: dict[str, object] | None = None) -> Router:
    """Convenience for the bot: build a router from the registry, or reuse injected clients."""
    if clients is not None:
        return Router(registry, clients)  # type: ignore[arg-type]
    from hb_ai.client import build_clients

    return Router(registry, build_clients(registry))


def current_month(options: ExtractionOptions) -> MonthPeriod:
    return MonthPeriod.from_date((options.now or utcnow()).date())


def fallback_date(text: str, *, options: ExtractionOptions | None = None) -> datetime | None:
    """Best-effort date read used when the model is unavailable entirely."""
    try:
        day = parse_day_month(text, now=options.now if options else None)
    except ValueError:
        return None
    return datetime.combine(day, datetime.min.time())

"""hb-ai: multi-provider extraction with capability routing.

Typical use in the bot::

    registry = load_registry()
    router = router_from_registry(registry)
    result = await extract_text(router, "kopi 25rb")
    result.data  # ExtractedTransaction, already confidence-checked
"""

from hb_ai.config import (
    ConfigError,
    ProviderConfig,
    Registry,
    load_registry,
)
from hb_ai.extract import (
    ExtractionOptions,
    build_system_prompt,
    data_url,
    extract_receipt,
    extract_text,
    router_from_registry,
)
from hb_ai.router import (
    AIError,
    Attempt,
    Extraction,
    ExtractionFailed,
    NoProviderAvailable,
    Router,
    Runner,
)

__version__ = "0.3.0"

__all__ = [
    "AIError",
    "Attempt",
    "ConfigError",
    "Extraction",
    "ExtractionFailed",
    "ExtractionOptions",
    "NoProviderAvailable",
    "ProviderConfig",
    "Registry",
    "Router",
    "Runner",
    "build_system_prompt",
    "data_url",
    "extract_receipt",
    "extract_text",
    "load_registry",
    "router_from_registry",
]

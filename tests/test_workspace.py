"""The workspace must expose every package as an importable module."""

import importlib


def test_packages_import() -> None:
    for module in ("hb_core", "hb_db", "hb_ai", "finance_bot"):
        assert importlib.import_module(module).__version__ == "0.3.0"

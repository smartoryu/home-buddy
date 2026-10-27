"""The workspace must expose every package as an importable module."""

import importlib


def test_packages_import() -> None:
    for module in ("hb_core", "hb_db", "hb_ai"):
        assert importlib.import_module(module).__version__ == "0.1.0"

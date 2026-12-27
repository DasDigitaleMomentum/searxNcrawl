"""Shared pytest fixtures."""

from __future__ import annotations

import pytest
import tldextract


@pytest.fixture(autouse=True)
def _isolate_browser_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep tests from downloading Chromium or using a configured browser."""
    monkeypatch.setenv("PLAYWRIGHT_AUTO_INSTALL", "false")
    monkeypatch.delenv("SEARXNCRAWL_CDP_URL", raising=False)


@pytest.fixture(autouse=True)
def _offline_site_domains(monkeypatch: pytest.MonkeyPatch) -> None:
    """Use the bundled public suffix list for site crawls."""
    monkeypatch.setattr(
        tldextract,
        "extract",
        tldextract.TLDExtract(cache_dir=None, suffix_list_urls=()),
    )


@pytest.fixture(autouse=True)
def _clear_search_provider_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep tests offline: a local .env must not activate search providers."""
    for name in (
        "YDC_API_KEY", "SEARXNG_URL", "SEARXNG_USERNAME", "SEARXNG_PASSWORD",
        "SEARXNG_EXTRA_HEADERS",
    ):
        monkeypatch.delenv(name, raising=False)

from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import crawler
import crawler.site as site
from crawler import browser_setup


class FakeProcess:
    def __init__(self, returncode: int) -> None:
        self.returncode = returncode

    async def wait(self) -> int:
        await asyncio.sleep(0)
        return self.returncode


@pytest.fixture
def fake_exec(monkeypatch: pytest.MonkeyPatch):
    """Enable auto-install, reset module state and record subprocess calls."""
    monkeypatch.setenv("PLAYWRIGHT_AUTO_INSTALL", "true")
    monkeypatch.setattr(browser_setup, "_ensured", False)
    monkeypatch.setattr(browser_setup, "_lock", None)
    monkeypatch.setattr(browser_setup, "_lock_loop", None)
    calls: list[dict] = []
    state = {"returncode": 0, "error": None}

    async def create_subprocess_exec(*args, **kwargs):
        calls.append({"args": args, "kwargs": kwargs})
        if state["error"] is not None:
            raise state["error"]
        return FakeProcess(state["returncode"])

    monkeypatch.setattr(
        browser_setup.asyncio, "create_subprocess_exec", create_subprocess_exec
    )
    return SimpleNamespace(calls=calls, state=state)


@pytest.mark.parametrize("value", ["false", "0", "no", "off", " FALSE "])
def test_auto_install_disabled_values(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("PLAYWRIGHT_AUTO_INSTALL", value)
    assert browser_setup.auto_install_enabled() is False


@pytest.mark.parametrize("value", [None, "true", "1", "yes", ""])
def test_auto_install_enabled_by_default(
    monkeypatch: pytest.MonkeyPatch, value
) -> None:
    if value is None:
        monkeypatch.delenv("PLAYWRIGHT_AUTO_INSTALL", raising=False)
    else:
        monkeypatch.setenv("PLAYWRIGHT_AUTO_INSTALL", value)
    assert browser_setup.auto_install_enabled() is True


@pytest.mark.asyncio
async def test_runs_playwright_install_with_current_interpreter(fake_exec) -> None:
    await browser_setup.ensure_chromium()

    assert len(fake_exec.calls) == 1
    call = fake_exec.calls[0]
    assert call["args"] == (sys.executable, "-m", "playwright", "install", "chromium")
    # stdout must never be used: it carries the MCP stdio protocol.
    assert call["kwargs"]["stdout"] is sys.stderr
    assert call["kwargs"]["stderr"] is sys.stderr


@pytest.mark.asyncio
async def test_installs_only_once_per_process(fake_exec) -> None:
    await browser_setup.ensure_chromium()
    await browser_setup.ensure_chromium()

    assert len(fake_exec.calls) == 1


@pytest.mark.asyncio
async def test_concurrent_callers_share_one_install(fake_exec) -> None:
    await asyncio.gather(*(browser_setup.ensure_chromium() for _ in range(5)))

    assert len(fake_exec.calls) == 1


@pytest.mark.asyncio
async def test_disabled_does_not_start_subprocess(fake_exec, monkeypatch) -> None:
    monkeypatch.setenv("PLAYWRIGHT_AUTO_INSTALL", "false")

    await browser_setup.ensure_chromium()

    assert fake_exec.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["https://browser.example", "ws://localhost:9222"])
async def test_cdp_skips_install_without_marking_local_chromium_ready(
    fake_exec, monkeypatch, endpoint
) -> None:
    monkeypatch.setenv("SEARXNCRAWL_CDP_URL", endpoint)
    await browser_setup.ensure_chromium()
    assert fake_exec.calls == []

    monkeypatch.setenv("SEARXNCRAWL_CDP_URL", "  \t ")
    await browser_setup.ensure_chromium()
    assert len(fake_exec.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "endpoint",
    [
        "file:///tmp/browser",
        "http://",
        "ws://bad host",
        "https://host:bad",
        "http://host\\evil:9222",
        "http://localhost:9222/\x07bad",
    ],
)
async def test_invalid_cdp_url_fails_before_install(
    fake_exec, monkeypatch, endpoint
) -> None:
    monkeypatch.setenv("SEARXNCRAWL_CDP_URL", endpoint + "?token=private")
    with pytest.raises(ValueError, match="SEARXNCRAWL_CDP_URL") as exc:
        await browser_setup.ensure_chromium()
    assert "private" not in str(exc.value)
    assert fake_exec.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["ws://localhost:9222", "not-a-valid-url"])
async def test_ensure_chromium_allow_cdp_false_ignores_cdp_env(
    fake_exec, monkeypatch, endpoint
) -> None:
    monkeypatch.setenv("SEARXNCRAWL_CDP_URL", endpoint)
    await browser_setup.ensure_chromium(allow_cdp=False)
    assert len(fake_exec.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cdp_url, secret, expected_endpoint",
    [
        (
            "http://127.0.0.1:9222?token=SUPERSECRET_HTTP",
            "SUPERSECRET_HTTP",
            "http://127.0.0.1:9222",
        ),
        (
            "http://alice:SUPERSECRET_BASIC@127.0.0.1:9222",
            "SUPERSECRET_BASIC",
            "http://127.0.0.1:9222",
        ),
        (
            "ws://alice:SUPERSECRET_WS@127.0.0.1:9222/devtools/browser/1",
            "SUPERSECRET_WS",
            "ws://127.0.0.1:9222",
        ),
        (
            "wss://browser.example:9443/devtools/browser/SUPERSECRET_PATH",
            "SUPERSECRET_PATH",
            "wss://browser.example:9443",
        ),
    ],
)
async def test_open_crawler_redacts_cdp_secrets_and_disables_file_logging(
    cdp_url, secret, expected_endpoint
) -> None:
    captured: dict = {}

    class FailingCrawler:
        def __init__(self, **kwargs) -> None:
            captured.update(kwargs)

        async def __aenter__(self):
            raise RuntimeError(f"CDP endpoint at {cdp_url} is not ready")

        async def __aexit__(self, exc_type, exc, tb):
            return False

    cfg = SimpleNamespace(cdp_url=cdp_url)
    with pytest.raises(RuntimeError) as excinfo:
        async with browser_setup.open_crawler(FailingCrawler, cfg):
            pass

    message = str(excinfo.value)
    assert expected_endpoint in message
    assert secret not in message
    assert "logger" in captured
    assert captured["logger"].log_file is None
    assert captured["logger"].verbose is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "module, crawl",
    [(crawler, crawler.crawl_page_async), (site, site.crawl_site_async)],
    ids=["page", "site"],
)
@pytest.mark.parametrize(
    "endpoint",
    [
        None,
        " \t ",
        " http://[::1]:9222 ",
        "wss://browser.example/devtools/browser/id?key=test",
    ],
    ids=["unset", "blank", "loopback", "remote"],
)
@pytest.mark.parametrize("authenticated", [False, True])
async def test_cdp_browser_config(
    monkeypatch, tmp_path, module, crawl, endpoint, authenticated
) -> None:
    if endpoint is not None:
        monkeypatch.setenv("SEARXNCRAWL_CDP_URL", endpoint)
    state = tmp_path / "state.json"
    if authenticated:
        state.write_text('{"cookies": [], "origins": []}', encoding="utf-8")
    auth = {"storage_state": str(state)} if authenticated else None

    url = "https://example.com"
    doc = SimpleNamespace(request_url=url, status="success")
    factory = MagicMock()
    factory.return_value.__aenter__.return_value = SimpleNamespace(
        arun=AsyncMock(return_value=[doc])
    )
    monkeypatch.setattr(module, "AsyncWebCrawler", factory)
    monkeypatch.setattr(
        module, "build_document_from_result", lambda result, **kw: result
    )

    await crawl(url, auth=auth)

    config = factory.call_args.kwargs.get("config")
    cdp_url = (endpoint or "").strip() or None
    if not cdp_url and not auth:
        assert config is None
        return
    assert config.cdp_url == cdp_url
    assert config.storage_state == (str(state.resolve()) if auth else None)
    assert config.create_isolated_context is bool(cdp_url)
    assert config.cdp_cleanup_on_close is bool(cdp_url)
    assert config.use_persistent_context is False
    if cdp_url:
        assert config.verbose is False
        logger = factory.call_args.kwargs.get("logger")
        assert logger is not None
        assert logger.log_file is None
        assert logger.verbose is False
    else:
        assert "logger" not in factory.call_args.kwargs


@pytest.mark.asyncio
async def test_failed_install_raises_with_manual_hint_and_retries(fake_exec) -> None:
    fake_exec.state["returncode"] = 1

    with pytest.raises(browser_setup.BrowserSetupError) as excinfo:
        await browser_setup.ensure_chromium()
    assert "exit code 1" in str(excinfo.value)
    assert "playwright install chromium" in str(excinfo.value)

    # A failed attempt is not cached: the next call tries again.
    fake_exec.state["returncode"] = 0
    await browser_setup.ensure_chromium()
    assert len(fake_exec.calls) == 2


@pytest.mark.asyncio
async def test_missing_interpreter_raises_browser_setup_error(fake_exec) -> None:
    fake_exec.state["error"] = FileNotFoundError("python not found")

    with pytest.raises(browser_setup.BrowserSetupError, match="Could not start"):
        await browser_setup.ensure_chromium()


def test_retry_works_in_a_new_event_loop(fake_exec) -> None:
    """Sync wrappers use asyncio.run() per call; the lock must not leak loops."""
    fake_exec.state["returncode"] = 1
    with pytest.raises(browser_setup.BrowserSetupError):
        asyncio.run(browser_setup.ensure_chromium())

    fake_exec.state["returncode"] = 0
    asyncio.run(browser_setup.ensure_chromium())
    assert len(fake_exec.calls) == 2


@pytest.mark.asyncio
async def test_crawl_page_async_ensures_chromium_before_launch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order: list[str] = []

    async def fake_ensure() -> None:
        order.append("ensure")

    class DummyCrawler:
        async def __aenter__(self):
            order.append("launch")
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def arun(self, url, config):
            return [SimpleNamespace(url=url)]

    monkeypatch.setattr(crawler, "ensure_chromium", fake_ensure)
    monkeypatch.setattr(crawler, "AsyncWebCrawler", DummyCrawler)
    monkeypatch.setattr(
        crawler,
        "build_document_from_result",
        lambda result, *, dedup_mode="exact": SimpleNamespace(
            status="success", request_url=result.url
        ),
    )

    await crawler.crawl_page_async("https://example.com")

    assert order == ["ensure", "launch"]

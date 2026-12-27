"""Configure a CDP connection or prepare Playwright's local Chromium.

``pip install`` / ``uvx`` only install the Playwright Python package, not the
browser binaries. Without them local crawls fail with Playwright's
"please run playwright install" message. To make zero-setup runs such as
``uvx --from searxncrawl crawl-mcp`` work, :func:`ensure_chromium` runs
``python -m playwright install chromium`` once per process before the first
browser launch. The command is idempotent: if the matching Chromium build is
already present (Docker image, earlier run) it returns in about a second.

Set ``PLAYWRIGHT_AUTO_INSTALL=false`` to disable the automatic download, e.g.
on machines without internet access where browsers are provisioned separately.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import logging
import os
import sys
from typing import Any, AsyncIterator
from urllib.parse import urlsplit

from .auth import ResolvedAuth

LOGGER = logging.getLogger(__name__)

AUTO_INSTALL_ENV = "PLAYWRIGHT_AUTO_INSTALL"
CDP_URL_ENV = "SEARXNCRAWL_CDP_URL"
_FALSY = {"0", "false", "no", "off"}

MANUAL_INSTALL_HINT = (
    "Install it manually with 'python -m playwright install chromium' in the "
    "environment that runs searxNcrawl (with uvx: "
    "'uvx --from searxncrawl playwright install chromium'). "
    "On Linux, add '--with-deps' to also install the required system libraries."
)

_lock: asyncio.Lock | None = None
_lock_loop: asyncio.AbstractEventLoop | None = None
_ensured = False


class BrowserSetupError(RuntimeError):
    """Raised when Chromium cannot be installed automatically."""


def get_cdp_url() -> str | None:
    """Read the optional Chromium endpoint without exposing credentials in errors."""
    value = os.getenv(CDP_URL_ENV, "").strip()
    if not value:
        return None
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme not in {"http", "https", "ws", "wss"}
            or not parsed.hostname
            or any(
                char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value
            )
            or "\\" in parsed.netloc
            or parsed.port == 0
        ):
            raise ValueError
    except ValueError:
        raise ValueError(
            f"{CDP_URL_ENV} must be a valid http://, https://, ws:// or wss:// "
            "URL with a host"
        ) from None
    return parsed.geturl()


def safe_cdp_endpoint(cdp_url: str) -> str:
    """Format a CDP URL as scheme://host[:port], stripping credentials, path, and query."""
    parsed = urlsplit(cdp_url)
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = f":{parsed.port}" if parsed.port is not None else ""
    return f"{parsed.scheme}://{host}{port}"


def _cdp_secret_fragments(cdp_url: str) -> tuple[str, ...]:
    parsed = urlsplit(cdp_url)
    fragments = [cdp_url]
    for item in (parsed.username, parsed.password, parsed.query, parsed.fragment):
        if item:
            fragments.append(item)
    if parsed.path and parsed.path != "/":
        fragments.append(parsed.path)
    return tuple(dict.fromkeys(fragments))


def _contains_cdp_secret(exc: BaseException, cdp_url: str) -> bool:
    text = f"{exc}\n{exc!r}"
    return any(fragment in text for fragment in _cdp_secret_fragments(cdp_url))


def browser_config_kwargs(auth: ResolvedAuth | None) -> dict[str, Any]:
    """Build only the browser overrides needed for this crawl."""
    kwargs: dict[str, Any] = {}
    if cdp_url := get_cdp_url():
        # Never reuse the connected browser's tabs or load cookies into its profile.
        # Keep verbose=False so Crawl4AI does not echo authenticated CDP URLs.
        kwargs.update(
            cdp_url=cdp_url,
            create_isolated_context=True,
            cdp_cleanup_on_close=True,
            verbose=False,
        )
    if auth and auth.storage_state:
        kwargs["storage_state"] = auth.storage_state
    return kwargs


@asynccontextmanager
async def open_crawler(crawler_cls: Any, browser_cfg: Any) -> AsyncIterator[Any]:
    """Enter ``AsyncWebCrawler`` while preventing CDP credentials from leaking."""
    cdp_url = getattr(browser_cfg, "cdp_url", None) if browser_cfg is not None else None
    if cdp_url:
        from crawl4ai.async_logger import AsyncLogger

        crawler_context = crawler_cls(
            config=browser_cfg,
            logger=AsyncLogger(log_file=None, verbose=False),
        )
    elif browser_cfg is not None:
        crawler_context = crawler_cls(config=browser_cfg)
    else:
        crawler_context = crawler_cls()

    try:
        crawler = await crawler_context.__aenter__()
    except Exception:
        if cdp_url:
            raise RuntimeError(
                f"Failed to connect to CDP browser at {safe_cdp_endpoint(cdp_url)}; "
                f"check {CDP_URL_ENV}"
            ) from None
        raise

    exc_info: tuple[Any, Any, Any] = (None, None, None)
    try:
        yield crawler
    except Exception as exc:
        exc_info = sys.exc_info()
        if (
            cdp_url
            and not isinstance(exc, TimeoutError)
            and _contains_cdp_secret(exc, cdp_url)
        ):
            raise RuntimeError(
                f"CDP browser request failed at {safe_cdp_endpoint(cdp_url)}; "
                f"check {CDP_URL_ENV}"
            ) from None
        raise
    finally:
        try:
            await crawler_context.__aexit__(*exc_info)
        except Exception as exc:
            if cdp_url and _contains_cdp_secret(exc, cdp_url):
                raise RuntimeError(
                    f"Failed to close CDP browser at {safe_cdp_endpoint(cdp_url)}; "
                    f"check {CDP_URL_ENV}"
                ) from None
            raise


def auto_install_enabled() -> bool:
    """Return whether the automatic Chromium install is enabled."""
    return os.getenv(AUTO_INSTALL_ENV, "true").strip().lower() not in _FALSY


async def _run_install() -> None:
    # stdout is redirected to stderr: in MCP stdio mode, stdout carries the
    # JSON-RPC stream and must not receive download progress output.
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "playwright",
        "install",
        "chromium",
        stdout=sys.stderr,
        stderr=sys.stderr,
    )
    returncode = await process.wait()
    if returncode != 0:
        raise BrowserSetupError(
            f"Automatic Chromium install failed (exit code {returncode}). "
            + MANUAL_INSTALL_HINT
        )


async def ensure_chromium(*, allow_cdp: bool = True) -> None:
    """Install Playwright's Chromium once per process if it is missing.

    Concurrent callers share one install run. Skip installation when a CDP
    endpoint is configured (unless ``allow_cdp=False`` for flows that always
    launch a local Chromium) or when disabled via ``PLAYWRIGHT_AUTO_INSTALL``.

    Raises:
        ValueError: If ``allow_cdp=True`` and ``SEARXNCRAWL_CDP_URL`` is malformed.
        BrowserSetupError: If the install command fails or cannot be started.
    """
    global _ensured, _lock, _lock_loop
    if (allow_cdp and get_cdp_url()) or _ensured or not auto_install_enabled():
        return
    # Sync wrappers call asyncio.run() repeatedly; a lock is bound to the loop
    # it was first used in, so create one per running loop.
    loop = asyncio.get_running_loop()
    if _lock is None or _lock_loop is not loop:
        _lock = asyncio.Lock()
        _lock_loop = loop
    async with _lock:
        if _ensured:
            return
        LOGGER.info("Checking Playwright Chromium (downloads once if missing)")
        try:
            await _run_install()
        except OSError as exc:
            raise BrowserSetupError(
                f"Could not start the Chromium install: {exc}. " + MANUAL_INSTALL_HINT
            ) from exc
        _ensured = True

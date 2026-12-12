"""PyTest fixtures and failure artifact capture hooks for ChaosPulse."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from typing import Generator

from playwright.sync_api import Browser, Page, sync_playwright
import pytest
import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS_FAILURES_DIR = REPO_ROOT / "artifacts" / "failures"


def _get_proxy_url() -> str:
    return os.getenv("PROXY_URL", "http://127.0.0.1:8000").rstrip("/")


def _reset_proxy_chaos(proxy_url: str) -> None:
    try:
        requests.post(
            f"{proxy_url}/chaos/config",
            json={"latency_ms": 0, "error_rate": 0.0, "corrupt_schema": False},
            timeout=2,
        )
    except requests.RequestException:
        pass


@pytest.fixture(scope="session")
def proxy_url() -> str:
    return _get_proxy_url()


@pytest.fixture(scope="session")
def target_url() -> str:
    return os.getenv("TARGET_URL", "http://127.0.0.1:8001").rstrip("/")


@pytest.fixture(autouse=True)
def reset_chaos(proxy_url: str) -> Generator[None, None, None]:
    """Ensure clean chaos config before and after each test."""
    _reset_proxy_chaos(proxy_url)
    yield
    _reset_proxy_chaos(proxy_url)


@pytest.fixture(scope="session")
def browser() -> Generator[Browser, None, None]:
    """Session-wide headless Chromium instance."""
    pw = sync_playwright().start()
    launched = pw.chromium.launch(headless=True)
    try:
        yield launched
    finally:
        launched.close()
        pw.stop()


@pytest.fixture()
def page(browser: Browser) -> Generator[Page, None, None]:
    """Isolated browser context and page per UI test with response tracking."""
    context = browser.new_context(viewport={"width": 1280, "height": 800})
    pg = context.new_page()
    pg.set_default_timeout(5000)
    responses: list[dict] = []

    def _on_response(resp) -> None:
        try:
            responses.append(
                {
                    "url": resp.url,
                    "status": resp.status,
                    "chaos_fault": resp.headers.get("x-chaos-fault", "none"),
                }
            )
        except Exception:
            pass

    pg.on("response", _on_response)
    pg._chaospulse_responses = responses  # type: ignore[attr-defined]
    try:
        yield pg
    finally:
        context.close()


@pytest.hookimpl(tryfirst=True, hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """Capture DOM snapshot, screenshot, and traceback whenever a test fails."""
    outcome = yield
    rep = outcome.get_result()
    if rep.when != "call" or not rep.failed:
        return

    sanitized_name = re.sub(r"[^a-zA-Z0-9_.-]+", "_", item.name).strip("_")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")[:19]
    failure_dir = ARTIFACTS_FAILURES_DIR / f"{sanitized_name}_{stamp}"
    failure_dir.mkdir(parents=True, exist_ok=True)

    traceback_text = rep.longreprtext or str(rep.longrepr or "")
    (failure_dir / "traceback.txt").write_text(traceback_text, encoding="utf-8")

    chaos_config = {}
    proxy_base = _get_proxy_url()
    try:
        cfg_resp = requests.get(f"{proxy_base}/chaos/config", timeout=1)
        if cfg_resp.ok:
            chaos_config = cfg_resp.json()
    except requests.RequestException:
        pass

    try:
        rel_test_file = Path(str(item.fspath)).resolve().relative_to(REPO_ROOT.resolve()).as_posix()
    except Exception:
        rel_test_file = str(item.fspath)

    exc_type = call.excinfo.type.__name__ if call.excinfo else "TestFailure"
    exc_msg = str(call.excinfo.value) if call.excinfo else ""

    page_obj = item.funcargs.get("page")
    browser_responses = []
    if page_obj is not None:
        browser_responses = getattr(page_obj, "_chaospulse_responses", [])
        try:
            (failure_dir / "dom_snapshot.html").write_text(page_obj.content(), encoding="utf-8")
        except Exception:
            pass
        try:
            page_obj.screenshot(path=str(failure_dir / "screenshot.png"), full_page=True)
        except Exception:
            pass

    meta = {
        "test_name": item.name,
        "nodeid": item.nodeid,
        "test_file": rel_test_file,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "exception_type": exc_type,
        "exception_message": exc_msg,
        "chaos_config": chaos_config,
        "browser_responses": browser_responses[-20:],
    }
    (failure_dir / "failure_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

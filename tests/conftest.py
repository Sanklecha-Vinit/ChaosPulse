"""PyTest fixtures, multi-browser Playwright parametrization, and failure artifact hooks."""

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


def _get_failures_dir() -> Path:
    return Path(
        os.getenv("CHAOSPULSE_FAILURES_DIR", str(REPO_ROOT / "artifacts" / "failures"))
    )


def _get_proxy_url() -> str:
    return os.getenv("PROXY_URL", "http://127.0.0.1:8000").rstrip("/")


def _get_target_url() -> str:
    return os.getenv("TARGET_URL", "http://127.0.0.1:8001").rstrip("/")


def _reset_services(proxy_url: str, target_url: str) -> None:
    try:
        requests.post(f"{proxy_url}/chaos/reset", timeout=2)
    except requests.RequestException:
        pass
    try:
        requests.post(f"{target_url}/api/testing/reset", timeout=2)
    except requests.RequestException:
        pass


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--browser",
        action="append",
        default=[],
        choices=["chromium", "firefox", "webkit"],
        help="Playwright browser engine(s) to run UI tests against (repeatable).",
    )


def pytest_generate_tests(metafunc: pytest.Metafunc) -> None:
    if "browser_name" in metafunc.fixturenames:
        selected = metafunc.config.getoption("--browser") or ["chromium"]
        unique = list(dict.fromkeys(selected))
        metafunc.parametrize("browser_name", unique, scope="session")


@pytest.fixture(scope="session")
def proxy_url() -> str:
    return _get_proxy_url()


@pytest.fixture(scope="session")
def target_url() -> str:
    return _get_target_url()


@pytest.fixture(autouse=True)
def reset_chaos(proxy_url: str, target_url: str) -> Generator[None, None, None]:
    """Ensure clean proxy chaos rules and target inventory before and after each test."""
    _reset_services(proxy_url, target_url)
    yield
    _reset_services(proxy_url, target_url)


@pytest.fixture(scope="session")
def _playwright_browser_pool() -> Generator[dict[str, Browser], None, None]:
    """Lazily launch requested Playwright browser engines and close them at teardown."""
    pw = sync_playwright().start()
    pool: dict[str, Browser] = {}

    def _get_or_launch(name: str) -> Browser:
        if name not in pool:
            launcher = getattr(pw, name)
            pool[name] = launcher.launch(headless=True)
        return pool[name]

    pool_wrapper = {"_get": _get_or_launch, "_instances": pool}
    try:
        yield pool_wrapper  # type: ignore[misc]
    finally:
        for browser_inst in pool.values():
            try:
                browser_inst.close()
            except Exception:
                pass
        pw.stop()


@pytest.fixture()
def page(
    browser_name: str,
    _playwright_browser_pool: dict,
) -> Generator[Page, None, None]:
    """Isolated browser context and page per UI test with response tracking."""
    browser: Browser = _playwright_browser_pool["_get"](browser_name)
    context = browser.new_context(viewport={"width": 1280, "height": 800})
    pg = context.new_page()
    pg.set_default_timeout(8000)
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

    failures_dir = _get_failures_dir()
    sanitized_name = re.sub(r"[^a-zA-Z0-9_.-]+", "_", item.name).strip("_")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")[:19]
    failure_dir = failures_dir / f"{sanitized_name}_{stamp}"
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

    browser_used = item.funcargs.get("browser_name")
    meta = {
        "test_name": item.name,
        "nodeid": item.nodeid,
        "test_file": rel_test_file,
        "browser_name": browser_used,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "exception_type": exc_type,
        "exception_message": exc_msg,
        "chaos_config": chaos_config,
        "browser_responses": browser_responses[-20:],
    }
    (failure_dir / "failure_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

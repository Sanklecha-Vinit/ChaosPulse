"""Deterministic unit tests for healer/root_cause_agent.py and conftest.py failure hooks."""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import subprocess
import sys

from healer.root_cause_agent import (
    CLASSIFICATION_BACKEND_CHAOS,
    CLASSIFICATION_CONTRACT,
    CLASSIFICATION_LATENCY_SLA,
    CLASSIFICATION_RATE_LIMIT,
    CLASSIFICATION_UI_DRIFT,
    CLASSIFICATION_UNKNOWN,
    analyze_failure_dir,
    selector_exists_in_dom,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent

SAMPLE_STOREFRONT_DOM = """
<html>
  <body>
    <form id="filter-form">
      <input id="search-box" type="text" aria-label="Search products" />
      <select id="category-filter" data-testid="category-filter"></select>
      <button type="button" data-testid="filter-btn" class="btn filter-btn">Filter Products</button>
    </form>
    <aside id="cart-drawer">
      <input id="checkout-email" type="email" aria-label="Customer email" />
      <button type="button" id="checkout-btn" data-testid="checkout-btn">Complete Checkout</button>
    </aside>
  </body>
</html>
"""


def test_classify_http_503_as_backend_chaos_fault(tmp_path: Path) -> None:
    failure_dir = tmp_path / "f503"
    failure_dir.mkdir()
    (failure_dir / "traceback.txt").write_text(
        "AssertionError: assert 503 == 200\nChaosPulse injected fault: http_503",
        encoding="utf-8",
    )
    (failure_dir / "dom_snapshot.html").write_text(SAMPLE_STOREFRONT_DOM, encoding="utf-8")
    (failure_dir / "failure_meta.json").write_text(
        json.dumps(
            {
                "test_name": "test_ui_error_banner",
                "browser_responses": [{"url": "http://127.0.0.1:8000/api/products", "status": 503}],
            }
        ),
        encoding="utf-8",
    )

    report = analyze_failure_dir(failure_dir, patches_dir=tmp_path / "patches")
    assert report["classification"] == CLASSIFICATION_BACKEND_CHAOS
    assert report["suggested_selector"] is None
    assert report["unified_diff"] is None


def test_classify_http_502_bad_gateway_as_backend_chaos_fault(tmp_path: Path) -> None:
    failure_dir = tmp_path / "f502"
    failure_dir.mkdir()
    (failure_dir / "traceback.txt").write_text(
        "requests.exceptions.HTTPError: 502 Bad Gateway for url /api/products",
        encoding="utf-8",
    )
    (failure_dir / "failure_meta.json").write_text(
        json.dumps({"test_name": "test_products_list"}),
        encoding="utf-8",
    )

    report = analyze_failure_dir(failure_dir, patches_dir=tmp_path / "patches")
    assert report["classification"] == CLASSIFICATION_BACKEND_CHAOS
    assert report["suggested_selector"] is None


def test_classify_http_429_as_rate_limit_fault(tmp_path: Path) -> None:
    failure_dir = tmp_path / "f429"
    failure_dir.mkdir()
    (failure_dir / "traceback.txt").write_text(
        "AssertionError: Expected 200 but received 429 Too Many Requests",
        encoding="utf-8",
    )
    (failure_dir / "failure_meta.json").write_text(
        json.dumps(
            {
                "test_name": "test_checkout_flow",
                "browser_responses": [{"url": "http://127.0.0.1:8000/api/cart/checkout", "status": 429}],
            }
        ),
        encoding="utf-8",
    )

    report = analyze_failure_dir(failure_dir, patches_dir=tmp_path / "patches")
    assert report["classification"] == CLASSIFICATION_RATE_LIMIT
    assert report["unified_diff"] is None


def test_classify_jsonschema_validation_error_as_api_contract_violation(tmp_path: Path) -> None:
    failure_dir = tmp_path / "fcontract"
    failure_dir.mkdir()
    (failure_dir / "traceback.txt").write_text(
        "jsonschema.exceptions.ValidationError: 'price' is a required property",
        encoding="utf-8",
    )
    (failure_dir / "failure_meta.json").write_text(
        json.dumps({"test_name": "test_products_contract", "chaos_config": {"corrupt_schema": True}}),
        encoding="utf-8",
    )

    report = analyze_failure_dir(failure_dir, patches_dir=tmp_path / "patches")
    assert report["classification"] == CLASSIFICATION_CONTRACT
    assert report["unified_diff"] is None


def test_classify_timeout_under_latency_spike_as_latency_sla_breach(tmp_path: Path) -> None:
    failure_dir = tmp_path / "flatency"
    failure_dir.mkdir()
    (failure_dir / "traceback.txt").write_text(
        "playwright._impl._errors.TimeoutError: Locator.click: Timeout 3000ms exceeded.",
        encoding="utf-8",
    )
    (failure_dir / "dom_snapshot.html").write_text(SAMPLE_STOREFRONT_DOM, encoding="utf-8")
    (failure_dir / "failure_meta.json").write_text(
        json.dumps({"test_name": "test_latency", "chaos_config": {"latency_ms": 1500}}),
        encoding="utf-8",
    )

    report = analyze_failure_dir(failure_dir, patches_dir=tmp_path / "patches")
    assert report["classification"] == CLASSIFICATION_LATENCY_SLA
    assert report["unified_diff"] is None


def test_classify_missing_css_selector_as_ui_selector_drift(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    fake_test = tmp_path / "test_css_drift.py"
    fake_test.write_text(
        'def test_filter(page):\n    page.locator("#old-submit-btn").click()\n',
        encoding="utf-8",
    )

    failure_dir = tmp_path / "fcss"
    failure_dir.mkdir()
    (failure_dir / "traceback.txt").write_text(
        'Call log:\n  - waiting for locator("#old-submit-btn")\n',
        encoding="utf-8",
    )
    (failure_dir / "dom_snapshot.html").write_text(SAMPLE_STOREFRONT_DOM, encoding="utf-8")
    (failure_dir / "failure_meta.json").write_text(
        json.dumps(
            {
                "test_name": "test_keyword_search_filters_products",
                "test_file": str(fake_test),
                "exception_message": 'Locator.click: Timeout 3000ms exceeded.\nCall log:\n  - waiting for locator("#old-submit-btn")',
                "browser_responses": [{"url": "http://127.0.0.1:8000/", "status": 200}],
            }
        ),
        encoding="utf-8",
    )

    report = analyze_failure_dir(failure_dir, patches_dir=tmp_path / "patches")
    assert report["classification"] == CLASSIFICATION_UI_DRIFT
    assert report["broken_selector"] == "#old-submit-btn"
    assert report["suggested_selector"] == '[data-testid="filter-btn"]'


def test_classify_missing_xpath_selector_as_ui_selector_drift(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    fake_test = tmp_path / "test_xpath_drift.py"
    fake_test.write_text(
        'def test_checkout(page):\n    page.locator("xpath=//button[@id=\'legacy-checkout-btn\']").click()\n',
        encoding="utf-8",
    )

    failure_dir = tmp_path / "fxpath"
    failure_dir.mkdir()
    (failure_dir / "traceback.txt").write_text(
        'Call log:\n  - waiting for locator("xpath=//button[@id=\'legacy-checkout-btn\']")\n',
        encoding="utf-8",
    )
    (failure_dir / "dom_snapshot.html").write_text(SAMPLE_STOREFRONT_DOM, encoding="utf-8")
    (failure_dir / "failure_meta.json").write_text(
        json.dumps(
            {
                "test_name": "test_checkout_flow",
                "test_file": str(fake_test),
                "exception_message": 'Timeout 3000ms exceeded.\nCall log:\n  - waiting for locator("xpath=//button[@id=\'legacy-checkout-btn\']")',
            }
        ),
        encoding="utf-8",
    )

    report = analyze_failure_dir(failure_dir, patches_dir=tmp_path / "patches")
    assert report["classification"] == CLASSIFICATION_UI_DRIFT
    assert report["broken_selector"] == "xpath=//button[@id='legacy-checkout-btn']"
    assert report["suggested_selector"] == '[data-testid="checkout-btn"]'


def test_unified_diff_syntax_targets_exact_selector_and_valid_python(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    fake_test = tmp_path / "test_diff_target.py"
    original_src = 'def test_filter(page):\n    sel = "#old-submit-btn"\n    page.locator(sel).click()\n'
    fake_test.write_text(original_src, encoding="utf-8")

    failure_dir = tmp_path / "fdiff"
    failure_dir.mkdir()
    (failure_dir / "traceback.txt").write_text(
        '  - waiting for locator("#old-submit-btn")\n',
        encoding="utf-8",
    )
    (failure_dir / "dom_snapshot.html").write_text(SAMPLE_STOREFRONT_DOM, encoding="utf-8")
    (failure_dir / "failure_meta.json").write_text(
        json.dumps({"test_name": "test_filter", "test_file": str(fake_test)}),
        encoding="utf-8",
    )

    report = analyze_failure_dir(failure_dir, patches_dir=tmp_path / "patches")
    diff_text = report["unified_diff"]
    assert diff_text is not None
    assert diff_text.startswith("--- a/")
    assert "+++ b/" in diff_text
    assert "@@" in diff_text
    assert '-    sel = "#old-submit-btn"' in diff_text
    assert '+    sel = \'[data-testid="filter-btn"]\'' in diff_text

    # Reconstruct patched code and verify it parses as valid Python AST
    patched_src = original_src.replace('"#old-submit-btn"', '\'[data-testid="filter-btn"]\'')
    ast.parse(patched_src)


def test_suggested_selector_exists_in_captured_dom_snapshot(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    failure_dir = tmp_path / "fdomcheck"
    failure_dir.mkdir()
    (failure_dir / "traceback.txt").write_text(
        '  - waiting for locator("#old-search-input")\n',
        encoding="utf-8",
    )
    (failure_dir / "dom_snapshot.html").write_text(SAMPLE_STOREFRONT_DOM, encoding="utf-8")
    (failure_dir / "failure_meta.json").write_text(
        json.dumps({"test_name": "test_search_box"}),
        encoding="utf-8",
    )

    report = analyze_failure_dir(failure_dir, patches_dir=tmp_path / "patches")
    assert report["classification"] == CLASSIFICATION_UI_DRIFT
    suggested = report["suggested_selector"]
    assert suggested is not None
    assert selector_exists_in_dom(SAMPLE_STOREFRONT_DOM, suggested) is True


def test_offline_deterministic_fallback_when_api_keys_unset(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    failure_dir = tmp_path / "foffline"
    failure_dir.mkdir()
    (failure_dir / "traceback.txt").write_text(
        '  - waiting for locator("#old-submit-btn")\n',
        encoding="utf-8",
    )
    (failure_dir / "dom_snapshot.html").write_text(SAMPLE_STOREFRONT_DOM, encoding="utf-8")
    (failure_dir / "failure_meta.json").write_text(
        json.dumps({"test_name": "test_filter_button"}),
        encoding="utf-8",
    )

    report = analyze_failure_dir(failure_dir, patches_dir=tmp_path / "patches")
    assert report["engine"] == "deterministic-dom-matcher"
    assert report["confidence"] is not None and report["confidence"] >= 0.5


def test_handles_empty_and_corrupted_artifact_files_without_crashing(tmp_path: Path) -> None:
    empty_dir = tmp_path / "empty_failure"
    empty_dir.mkdir()
    empty_report = analyze_failure_dir(empty_dir, patches_dir=tmp_path / "patches")
    assert empty_report["classification"] == CLASSIFICATION_UNKNOWN

    corrupt_dir = tmp_path / "corrupt_failure"
    corrupt_dir.mkdir()
    (corrupt_dir / "traceback.txt").write_text("", encoding="utf-8")
    (corrupt_dir / "failure_meta.json").write_text("{corrupt-json!!!", encoding="utf-8")
    (corrupt_dir / "dom_snapshot.html").write_text("<html><<<", encoding="utf-8")
    corrupt_report = analyze_failure_dir(corrupt_dir, patches_dir=tmp_path / "patches")
    assert corrupt_report["classification"] in {CLASSIFICATION_UNKNOWN, CLASSIFICATION_BACKEND_CHAOS}


def test_conftest_failure_hook_generates_complete_artifacts(tmp_path: Path) -> None:
    isolated_failures = tmp_path / "captured_failures"
    synthetic_test = tmp_path / "test_synthetic_hook.py"
    synthetic_test.write_text(
        "def test_hook_captures_dom_and_screenshot(page):\n"
        "    page.set_content('<html><body><button data-testid=\"filter-btn\">Filter</button></body></html>')\n"
        "    page.locator('#missing-selector-hook').click(timeout=250)\n",
        encoding="utf-8",
    )

    env = os.environ.copy()
    env["CHAOSPULSE_FAILURES_DIR"] = str(isolated_failures)
    env["PYTHONPATH"] = str(REPO_ROOT)

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            str(synthetic_test),
            "--noconftest",
            "-p",
            "tests.conftest",
            "-q",
        ],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode != 0

    subdirs = [p for p in isolated_failures.iterdir() if p.is_dir()]
    assert len(subdirs) == 1
    captured = subdirs[0]
    for expected_file in ("dom_snapshot.html", "screenshot.png", "traceback.txt", "failure_meta.json"):
        assert (captured / expected_file).exists(), f"Missing {expected_file}"

    meta = json.loads((captured / "failure_meta.json").read_text(encoding="utf-8"))
    assert meta["test_name"] == "test_hook_captures_dom_and_screenshot[chromium]"
    assert meta["browser_name"] == "chromium"
    assert "#missing-selector-hook" in meta["exception_message"]

"""Offline unit tests for the ChaosPulse root-cause & self-healing agent."""

from __future__ import annotations

import json
from pathlib import Path

from healer.root_cause_agent import analyze_failure_dir


def test_classifies_http_503_as_backend_chaos_fault(tmp_path: Path) -> None:
    failure_dir = tmp_path / "api_failure"
    failure_dir.mkdir()
    (failure_dir / "traceback.txt").write_text(
        "AssertionError: assert 503 == 200\nChaosPulse injected fault: http_503",
        encoding="utf-8",
    )
    (failure_dir / "failure_meta.json").write_text(
        json.dumps({"test_name": "test_products_normal_contract"}),
        encoding="utf-8",
    )

    report = analyze_failure_dir(failure_dir, patches_dir=tmp_path / "patches")
    assert report["classification"] == "Backend/Chaos Fault"
    assert report["unified_diff"] is None


def test_classifies_schema_violation_as_backend_chaos_fault(tmp_path: Path) -> None:
    failure_dir = tmp_path / "schema_failure"
    failure_dir.mkdir()
    (failure_dir / "traceback.txt").write_text(
        "jsonschema.exceptions.ValidationError: 'price' is a required property",
        encoding="utf-8",
    )
    (failure_dir / "failure_meta.json").write_text(
        json.dumps(
            {
                "test_name": "test_products_normal_contract",
                "chaos_config": {"corrupt_schema": True},
            }
        ),
        encoding="utf-8",
    )

    report = analyze_failure_dir(failure_dir, patches_dir=tmp_path / "patches")
    assert report["classification"] == "Backend/Chaos Fault"
    assert "schema" in report["root_cause"].lower()


def test_heals_broken_selector_with_valid_diff(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    fake_test = tmp_path / "test_sample_ui.py"
    fake_test.write_text(
        'def test_filter(page):\n    page.locator("#old-submit-btn").click()\n',
        encoding="utf-8",
    )

    failure_dir = tmp_path / "ui_drift"
    failure_dir.mkdir()
    (failure_dir / "traceback.txt").write_text(
        'playwright._impl._errors.TimeoutError: Locator.click: Timeout 3000ms exceeded.\n'
        'Call log:\n  - waiting for locator("#old-submit-btn")\n',
        encoding="utf-8",
    )
    (failure_dir / "dom_snapshot.html").write_text(
        '<html><body><input id="search-box" type="text" />'
        '<button type="button" data-testid="filter-btn" class="btn filter-btn">Filter Products</button>'
        "</body></html>",
        encoding="utf-8",
    )
    (failure_dir / "failure_meta.json").write_text(
        json.dumps(
            {
                "test_name": "test_search_and_filter_products",
                "test_file": str(fake_test),
                "browser_responses": [{"url": "http://127.0.0.1:8000/", "status": 200}],
            }
        ),
        encoding="utf-8",
    )

    report = analyze_failure_dir(failure_dir, patches_dir=tmp_path / "patches")
    assert report["classification"] == "UI Selector Drift"
    assert report["broken_selector"] == "#old-submit-btn"
    assert report["suggested_selector"] == '[data-testid="filter-btn"]'
    assert report["unified_diff"] is not None
    assert "--- a/" in report["unified_diff"]
    assert "+++ b/" in report["unified_diff"]
    assert '-    page.locator("#old-submit-btn").click()' in report["unified_diff"]
    assert "+    page.locator('[data-testid=\"filter-btn\"]').click()" in report["unified_diff"]

"""Playwright UI resilience tests run through the ChaosPulse reverse proxy."""

from __future__ import annotations

import os

from playwright.sync_api import Page, expect
import requests


def test_catalog_page_loads_products(page: Page, proxy_url: str) -> None:
    page.goto(f"{proxy_url}/", wait_until="domcontentloaded")
    expect(page.locator("#search-box")).to_be_visible()
    expect(page.locator('[data-testid="filter-btn"]')).to_be_visible()
    cards = page.locator(".product-card")
    assert cards.count() >= 4


def test_search_and_filter_products(page: Page, proxy_url: str) -> None:
    page.goto(f"{proxy_url}/", wait_until="domcontentloaded")
    page.locator("#search-box").fill("Chaos")

    if os.getenv("SIMULATE_BROKEN_SELECTOR") == "1":
        filter_selector = "#old-submit-btn"
    else:
        filter_selector = '[data-testid="filter-btn"]'

    page.locator(filter_selector).click(timeout=3000)

    cards = page.locator(".product-card")
    expect(cards).to_have_count(1)
    expect(cards.first).to_contain_text("Chaos Pulse Monitor")


def test_ui_resilience_under_latency(page: Page, proxy_url: str) -> None:
    requests.post(
        f"{proxy_url}/chaos/config",
        json={"latency_ms": 300, "error_rate": 0.0, "corrupt_schema": False},
        timeout=5,
    )

    page.goto(f"{proxy_url}/", wait_until="domcontentloaded")
    page.locator("#search-box").fill("Latency")
    page.locator('[data-testid="filter-btn"]').click(timeout=4000)

    cards = page.locator(".product-card")
    expect(cards).to_have_count(1)
    expect(cards.first).to_contain_text("Latency Probe Kit")


def test_ui_graceful_degradation_on_backend_error(page: Page, proxy_url: str) -> None:
    page.goto(f"{proxy_url}/", wait_until="domcontentloaded")

    requests.post(
        f"{proxy_url}/chaos/config",
        json={"latency_ms": 0, "error_rate": 1.0, "corrupt_schema": False},
        timeout=5,
    )

    page.locator("#search-box").fill("Chaos")
    page.locator('[data-testid="filter-btn"]').click(timeout=3000)

    banner = page.locator("#error-banner")
    expect(banner).to_be_visible()
    expect(banner).to_contain_text("HTTP")

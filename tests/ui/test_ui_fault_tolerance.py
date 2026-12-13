"""Cross-browser Playwright tests for storefront resilience under proxy-injected faults."""

from __future__ import annotations

from playwright.sync_api import Page, expect
import requests


def _set_chaos(proxy_url: str, **rules) -> None:
    resp = requests.post(f"{proxy_url}/chaos/config", json=rules, timeout=5)
    assert resp.status_code == 200


def test_ui_error_banner_on_503_service_unavailable(page: Page, proxy_url: str) -> None:
    page.goto(f"{proxy_url}/", wait_until="domcontentloaded")
    _set_chaos(proxy_url, error_rate=1.0, error_status=503)

    page.locator("#search-box").fill("Chaos")
    page.locator('[data-testid="filter-btn"]').click()

    banner = page.locator("#error-banner")
    expect(banner).to_be_visible()
    expect(banner).to_contain_text("HTTP 503")


def test_ui_error_banner_on_429_rate_limit(page: Page, proxy_url: str) -> None:
    page.goto(f"{proxy_url}/", wait_until="domcontentloaded")
    _set_chaos(proxy_url, error_rate=1.0, error_status=429)

    page.locator('[data-testid="filter-btn"]').click()

    banner = page.locator("#error-banner")
    expect(banner).to_be_visible()
    expect(banner).to_contain_text("HTTP 429")


def test_ui_handles_corrupt_schema_drop_field_without_undefined(
    page: Page,
    proxy_url: str,
) -> None:
    page.goto(f"{proxy_url}/", wait_until="domcontentloaded")
    _set_chaos(proxy_url, corrupt_schema=True, corrupt_mode="drop_field")

    page.locator('[data-testid="filter-btn"]').click()

    banner = page.locator("#error-banner")
    expect(banner).to_be_visible()
    expect(banner).to_contain_text("contract schema mismatch")
    assert "undefined" not in page.locator("#product-grid").inner_text().lower()


def test_ui_handles_corrupt_schema_wrong_type_gracefully(
    page: Page,
    proxy_url: str,
) -> None:
    page.goto(f"{proxy_url}/", wait_until="domcontentloaded")
    _set_chaos(proxy_url, corrupt_schema=True, corrupt_mode="wrong_type")

    page.locator('[data-testid="filter-btn"]').click()

    banner = page.locator("#error-banner")
    expect(banner).to_be_visible()
    expect(banner).to_contain_text("malformed product catalog payload")


def test_ui_recovers_gracefully_under_high_latency(page: Page, proxy_url: str) -> None:
    _set_chaos(proxy_url, latency_ms=1500)
    page.goto(f"{proxy_url}/", wait_until="domcontentloaded")

    page.locator("#search-box").fill("Latency Probe")
    page.locator('[data-testid="filter-btn"]').click(timeout=5000)

    cards = page.locator(".product-card")
    expect(cards).to_have_count(1, timeout=6000)
    expect(cards.first).to_contain_text("Latency Probe Kit")
    expect(page.locator("#error-banner")).to_be_hidden()


def test_checkout_shows_error_banner_when_cart_api_injects_503(
    page: Page,
    proxy_url: str,
) -> None:
    page.goto(f"{proxy_url}/", wait_until="domcontentloaded")
    page.locator('[data-testid="add-to-cart-1"]').click()

    _set_chaos(
        proxy_url,
        error_rate=1.0,
        error_status=503,
        target_path_prefix="/api/cart",
    )
    page.locator('[data-testid="checkout-btn"]').click()

    banner = page.locator("#error-banner")
    expect(banner).to_be_visible()
    expect(banner).to_contain_text("Checkout failed (HTTP 503)")
    # Cart must not be wiped when checkout fails
    expect(page.locator('[data-testid="cart-count"]')).to_have_text("1 item")
    expect(page.locator('[data-testid="checkout-btn"]')).to_be_enabled()


def test_ui_recovers_after_chaos_reset(page: Page, proxy_url: str) -> None:
    page.goto(f"{proxy_url}/", wait_until="domcontentloaded")
    _set_chaos(proxy_url, error_rate=1.0, error_status=503)

    page.locator('[data-testid="filter-btn"]').click()
    expect(page.locator("#error-banner")).to_be_visible()

    assert requests.post(f"{proxy_url}/chaos/reset", timeout=5).status_code == 200
    page.locator("#search-box").fill("Canary")
    page.locator('[data-testid="filter-btn"]').click()

    expect(page.locator("#error-banner")).to_be_hidden()
    cards = page.locator(".product-card")
    expect(cards).to_have_count(1)
    expect(cards.first).to_contain_text("Canary Deploy Hub")

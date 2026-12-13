"""Cross-browser Playwright storefront end-to-end, responsive, and accessibility tests."""

from __future__ import annotations

import os

from playwright.sync_api import Page, expect


def test_initial_catalog_renders_products_and_controls(page: Page, proxy_url: str) -> None:
    page.goto(f"{proxy_url}/", wait_until="domcontentloaded")
    expect(page.locator("#search-box")).to_be_visible()
    expect(page.locator('[data-testid="category-filter"]')).to_be_visible()
    expect(page.locator('[data-testid="max-price-input"]')).to_be_visible()
    expect(page.locator('[data-testid="filter-btn"]')).to_be_visible()
    expect(page.locator('[data-testid="cart-summary"]')).to_be_visible()
    expect(page.locator(".product-card")).to_have_count(8)


def test_keyword_search_filters_products_with_self_healing_toggle(
    page: Page,
    proxy_url: str,
) -> None:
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


def test_combined_category_and_max_price_filtering(page: Page, proxy_url: str) -> None:
    page.goto(f"{proxy_url}/", wait_until="domcontentloaded")
    page.locator('[data-testid="category-filter"]').select_option("Networking")
    page.locator('[data-testid="max-price-input"]').fill("200")
    page.locator('[data-testid="filter-btn"]').click()

    cards = page.locator(".product-card")
    expect(cards).to_have_count(1)
    expect(cards.first).to_contain_text("Edge TLS Gateway")


def test_empty_state_message_when_no_products_match(page: Page, proxy_url: str) -> None:
    page.goto(f"{proxy_url}/", wait_until="domcontentloaded")
    page.locator("#search-box").fill("NonExistentQuantumWidgetXYZ")
    page.locator('[data-testid="filter-btn"]').click()

    expect(page.locator(".product-card")).to_have_count(0)
    empty = page.locator('[data-testid="empty-state"]')
    expect(empty).to_be_visible()
    expect(empty).to_contain_text("No matching products found")


def test_add_multiple_items_recalculates_cart_quantity_and_total(
    page: Page,
    proxy_url: str,
) -> None:
    page.goto(f"{proxy_url}/", wait_until="domcontentloaded")

    # Add product #1 ($149.99) twice and product #3 ($89.00) once -> 3 items, $388.98
    page.locator('[data-testid="add-to-cart-1"]').click()
    page.locator('[data-testid="add-to-cart-1"]').click()
    page.locator('[data-testid="add-to-cart-3"]').click()

    expect(page.locator('[data-testid="cart-count"]')).to_have_text("3 items")
    expect(page.locator('[data-testid="cart-total"]')).to_have_text("$388.98")
    expect(page.locator('[data-testid="checkout-btn"]')).to_be_enabled()


def test_out_of_stock_product_button_is_disabled(page: Page, proxy_url: str) -> None:
    page.goto(f"{proxy_url}/", wait_until="domcontentloaded")
    # Product #4 and #6 are out of stock
    oos_btn = page.locator('[data-testid="add-to-cart-4"]')
    expect(oos_btn).to_be_disabled()
    expect(oos_btn).to_have_text("Unavailable")


def test_end_to_end_checkout_flow_displays_order_confirmation(
    page: Page,
    proxy_url: str,
) -> None:
    page.goto(f"{proxy_url}/", wait_until="domcontentloaded")
    page.locator('[data-testid="add-to-cart-1"]').click()
    page.locator("#checkout-email").fill("buyer@chaospulse.dev")
    page.locator('[data-testid="checkout-btn"]').click()

    confirmation = page.locator('[data-testid="checkout-confirmation"]')
    expect(confirmation).to_be_visible()
    expect(confirmation).to_contain_text("ORD-")
    expect(confirmation).to_contain_text("$149.99")
    expect(page.locator('[data-testid="cart-count"]')).to_have_text("0 items")
    expect(page.locator('[data-testid="cart-total"]')).to_have_text("$0.00")


def test_responsive_mobile_and_desktop_no_horizontal_overflow(
    page: Page,
    proxy_url: str,
) -> None:
    for width, height in ((375, 812), (1440, 900)):
        page.set_viewport_size({"width": width, "height": height})
        page.goto(f"{proxy_url}/", wait_until="domcontentloaded")
        has_overflow = page.evaluate(
            "() => document.documentElement.scrollWidth > window.innerWidth"
        )
        assert not has_overflow, f"Horizontal overflow detected at {width}x{height}"


def test_keyboard_navigation_and_aria_accessibility(page: Page, proxy_url: str) -> None:
    page.goto(f"{proxy_url}/", wait_until="domcontentloaded")

    search_box = page.locator("#search-box")
    expect(search_box).to_have_attribute("aria-label", "Search products")
    expect(page.locator("#error-banner")).to_have_attribute("role", "alert")
    expect(page.locator('[data-testid="category-filter"]')).to_have_attribute(
        "aria-label", "Filter by category"
    )

    search_box.focus()
    search_box.fill("Latency Probe")
    page.keyboard.press("Enter")

    cards = page.locator(".product-card")
    expect(cards).to_have_count(1)
    expect(cards.first).to_contain_text("Latency Probe Kit")

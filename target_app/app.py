"""Target FastAPI product catalog & checkout application for ChaosPulse testing."""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import html
import threading
import time
from typing import Optional

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator

app = FastAPI(title="ChaosPulse Target Catalog", version="2.0.0")

APP_START_TIME = time.monotonic()

INITIAL_PRODUCTS: list[dict] = [
    {
        "id": 1,
        "name": "Chaos Pulse Monitor",
        "price": 149.99,
        "in_stock": True,
        "stock_qty": 50,
        "category": "Observability",
        "description": "Real-time latency, error-rate, and SLO anomaly detector for distributed services.",
    },
    {
        "id": 2,
        "name": "Resilient Mesh Router",
        "price": 299.50,
        "in_stock": True,
        "stock_qty": 50,
        "category": "Networking",
        "description": "Adaptive L7 reverse proxy with circuit-breaking and automatic retry budgets.",
    },
    {
        "id": 3,
        "name": "Latency Probe Kit",
        "price": 89.00,
        "in_stock": True,
        "stock_qty": 50,
        "category": "Diagnostics",
        "description": "Precision p50/p95/p99 tail-latency tracer for synthetic and production paths.",
    },
    {
        "id": 4,
        "name": "Contract Validator Pro",
        "price": 199.00,
        "in_stock": False,
        "stock_qty": 0,
        "category": "Diagnostics",
        "description": "Strict JSON Schema contract verifier for CI pipelines and API gateways.",
    },
    {
        "id": 5,
        "name": "Canary Deploy Hub",
        "price": 249.00,
        "in_stock": True,
        "stock_qty": 50,
        "category": "Observability",
        "description": "Automated progressive delivery controller with instant rollback gates.",
    },
    {
        "id": 6,
        "name": "Fault Injector Mini",
        "price": 59.95,
        "in_stock": False,
        "stock_qty": 0,
        "category": "Chaos",
        "description": "Compact edge fault generator for HTTP 503, 429, and jitter simulation.",
    },
    {
        "id": 7,
        "name": "Packet Jitter Emulator",
        "price": 119.00,
        "in_stock": True,
        "stock_qty": 50,
        "category": "Chaos",
        "description": "Deterministic and stochastic network delay engine for resilience validation.",
    },
    {
        "id": 8,
        "name": "Edge TLS Gateway",
        "price": 179.00,
        "in_stock": True,
        "stock_qty": 50,
        "category": "Networking",
        "description": "Zero-trust ingress terminator with automatic mTLS certificate rotation.",
    },
]

_state_lock = threading.Lock()
_inventory: dict[int, dict] = {}
_orders: list[dict] = []
_idempotency_store: dict[str, dict] = {}


def _reset_state() -> None:
    with _state_lock:
        _inventory.clear()
        for item in INITIAL_PRODUCTS:
            _inventory[item["id"]] = copy.deepcopy(item)
        _orders.clear()
        _idempotency_store.clear()


_reset_state()


class CheckoutItem(BaseModel):
    """Single line item in a cart checkout request."""

    product_id: int = Field(..., ge=1)
    quantity: int = Field(..., ge=1, le=50)


class CheckoutRequest(BaseModel):
    """Validated checkout payload."""

    customer_email: str = Field(..., min_length=3, max_length=254)
    items: list[CheckoutItem] = Field(..., min_length=1)

    @field_validator("customer_email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        cleaned = value.strip()
        if "@" not in cleaned or len(cleaned) < 3 or cleaned.startswith("@") or cleaned.endswith("@"):
            raise ValueError("Invalid customer_email format")
        return cleaned


def _render_product_cards(items: list[dict]) -> str:
    if not items:
        return '<div class="empty-state" data-testid="empty-state">No matching products found.</div>'
    cards: list[str] = []
    for product in items:
        in_stock = bool(product["in_stock"]) and product["stock_qty"] > 0
        stock_label = f"In Stock ({product['stock_qty']})" if in_stock else "Out of Stock"
        stock_class = "in-stock" if in_stock else "out-of-stock"
        name_esc = html.escape(str(product["name"]))
        category_esc = html.escape(str(product.get("category", "General")))
        desc_esc = html.escape(str(product.get("description", "")))
        disabled_attr = "" if in_stock else " disabled"
        btn_label = "Add to Cart" if in_stock else "Unavailable"
        cards.append(
            f"""
            <article class="product-card" data-product-id="{product['id']}">
              <div class="card-header">
                <span class="category-tag">{category_esc}</span>
                <span class="stock-badge {stock_class}">{stock_label}</span>
              </div>
              <h2 class="product-name">{name_esc}</h2>
              <p class="product-desc">{desc_esc}</p>
              <div class="product-footer">
                <span class="product-price">${product['price']:.2f}</span>
                <button
                  type="button"
                  class="btn add-to-cart-btn"
                  data-testid="add-to-cart-{product['id']}"
                  data-product-id="{product['id']}"
                  aria-label="Add {name_esc} to cart"{disabled_attr}
                >{btn_label}</button>
              </div>
            </article>
            """.strip()
        )
    return "\n".join(cards)


@app.get("/api/health")
def health_check() -> JSONResponse:
    """Return service health status, uptime, and dependency checks."""
    with _state_lock:
        product_count = len(_inventory)
    uptime = round(time.monotonic() - APP_START_TIME, 3)
    return JSONResponse(
        content={
            "status": "ok",
            "service": "target_app",
            "uptime_seconds": uptime,
            "dependencies": {
                "catalog_store": "healthy",
                "inventory_lock": "healthy",
            },
            "product_count": product_count,
        }
    )


@app.get("/api/products")
def list_products(
    q: Optional[str] = Query(default=None, description="Case-insensitive name/description search"),
    category: Optional[str] = Query(default=None, description="Case-insensitive category filter"),
    max_price: Optional[float] = Query(default=None, ge=0.0, description="Maximum unit price"),
    in_stock: Optional[bool] = Query(default=None, description="Filter by stock availability"),
    limit: int = Query(default=50, ge=1, le=100, description="Max number of items to return"),
    offset: int = Query(default=0, ge=0, description="Zero-based pagination offset"),
) -> JSONResponse:
    """Return filtered and paginated product catalog items."""
    with _state_lock:
        results = [copy.deepcopy(item) for item in _inventory.values()]

    results.sort(key=lambda item: item["id"])

    if q is not None and q.strip():
        needle = q.strip().lower()
        results = [
            item
            for item in results
            if needle in item["name"].lower() or needle in item.get("description", "").lower()
        ]
    if category is not None and category.strip():
        cat_needle = category.strip().lower()
        results = [item for item in results if item["category"].lower() == cat_needle]
    if max_price is not None:
        results = [item for item in results if item["price"] <= max_price]
    if in_stock is not None:
        results = [item for item in results if item["in_stock"] is in_stock]

    total_count = len(results)
    paged = results[offset : offset + limit]
    return JSONResponse(
        content=paged,
        headers={"X-Total-Count": str(total_count)},
    )


@app.get("/api/products/{product_id}")
def get_product_detail(product_id: int) -> JSONResponse:
    """Return full details for a single product or 404 when missing."""
    with _state_lock:
        item = _inventory.get(product_id)
        if item is None:
            raise HTTPException(status_code=404, detail=f"Product {product_id} not found")
        return JSONResponse(content=copy.deepcopy(item))


@app.post("/api/cart/checkout")
def checkout_cart(
    payload: CheckoutRequest,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
) -> JSONResponse:
    """Process cart checkout with stock checks and Idempotency-Key replay safety."""
    if idempotency_key is None or not idempotency_key.strip():
        raise HTTPException(
            status_code=400,
            detail="Missing required Idempotency-Key header",
        )
    idem_key = idempotency_key.strip()

    with _state_lock:
        if idem_key in _idempotency_store:
            cached = copy.deepcopy(_idempotency_store[idem_key])
            return JSONResponse(
                status_code=201,
                content=cached,
                headers={"X-Idempotency-Replayed": "true"},
            )

        requested_totals: dict[int, int] = {}
        for line in payload.items:
            if line.product_id not in _inventory:
                raise HTTPException(
                    status_code=404,
                    detail=f"Product {line.product_id} not found",
                )
            requested_totals[line.product_id] = (
                requested_totals.get(line.product_id, 0) + line.quantity
            )

        for pid, qty in requested_totals.items():
            product = _inventory[pid]
            if not product["in_stock"] or product["stock_qty"] < qty:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Insufficient stock for '{product['name']}' "
                        f"(requested={qty}, available={product['stock_qty']})"
                    ),
                )

        order_items: list[dict] = []
        total_amount = 0.0
        for pid, qty in requested_totals.items():
            product = _inventory[pid]
            product["stock_qty"] -= qty
            product["in_stock"] = product["stock_qty"] > 0
            line_subtotal = round(product["price"] * qty, 2)
            total_amount += line_subtotal
            order_items.append(
                {
                    "product_id": pid,
                    "name": product["name"],
                    "quantity": qty,
                    "unit_price": product["price"],
                    "subtotal": line_subtotal,
                }
            )

        order_record = {
            "order_id": f"ORD-{len(_orders) + 1:05d}",
            "status": "confirmed",
            "customer_email": payload.customer_email,
            "items": order_items,
            "total_amount": round(total_amount, 2),
            "idempotency_key": idem_key,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        _orders.append(order_record)
        _idempotency_store[idem_key] = copy.deepcopy(order_record)

    return JSONResponse(
        status_code=201,
        content=order_record,
        headers={"X-Idempotency-Replayed": "false"},
    )


@app.post("/api/testing/reset")
def reset_target_state() -> JSONResponse:
    """Reset inventory, orders, and idempotency cache for isolated test runs."""
    _reset_state()
    return JSONResponse(content={"status": "reset", "product_count": len(_inventory)})


@app.get("/", response_class=HTMLResponse)
def catalog_page() -> HTMLResponse:
    """Serve the expanded, responsive product catalog & cart storefront UI."""
    with _state_lock:
        snapshot = sorted(
            [copy.deepcopy(item) for item in _inventory.values()],
            key=lambda item: item["id"],
        )
    initial_cards = _render_product_cards(snapshot)
    categories = sorted({item["category"] for item in snapshot})
    category_options = "\n".join(
        f'<option value="{html.escape(cat)}">{html.escape(cat)}</option>'
        for cat in categories
    )
    initial_catalog_json = html.escape(
        __import__("json").dumps(snapshot),
        quote=False,
    )

    page_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>ChaosPulse Storefront</title>
  <style>
    :root {{
      --bg: #0f172a;
      --surface: #1e293b;
      --surface-alt: #162032;
      --border: #334155;
      --text: #f8fafc;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --accent-hover: #0ea5e9;
      --ok-bg: rgba(34, 197, 94, 0.16);
      --ok-fg: #4ade80;
      --warn-bg: rgba(248, 113, 113, 0.16);
      --warn-fg: #f87171;
    }}
    * {{ box-sizing: border-box; }}
    html, body {{
      margin: 0;
      padding: 0;
      max-width: 100%;
      overflow-x: hidden;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      min-height: 100vh;
    }}
    header {{
      border-bottom: 1px solid var(--border);
      padding: 18px 20px;
      background: rgba(15, 23, 42, 0.94);
    }}
    .container {{
      max-width: 1200px;
      margin: 0 auto;
      padding: 20px;
    }}
    h1 {{
      margin: 0 0 6px 0;
      font-size: 1.55rem;
    }}
    .subtitle {{
      margin: 0;
      color: var(--muted);
      font-size: 0.92rem;
    }}
    .search-bar {{
      display: flex;
      gap: 10px;
      margin-bottom: 16px;
      flex-wrap: wrap;
      align-items: center;
    }}
    #search-box, #category-filter, #max-price-input, #checkout-email {{
      padding: 11px 13px;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text);
      font-size: 0.92rem;
      min-width: 0;
    }}
    #search-box {{ flex: 2 1 220px; }}
    #category-filter {{ flex: 1 1 150px; }}
    #max-price-input {{ flex: 1 1 130px; }}
    #search-box:focus, #category-filter:focus, #max-price-input:focus, #checkout-email:focus, .btn:focus {{
      outline: 2px solid var(--accent);
      outline-offset: 2px;
    }}
    .btn {{
      padding: 11px 16px;
      border: none;
      border-radius: 8px;
      background: var(--accent);
      color: #082f49;
      font-weight: 700;
      font-size: 0.9rem;
      cursor: pointer;
    }}
    .btn:hover:not(:disabled) {{
      background: var(--accent-hover);
    }}
    .btn:disabled {{
      opacity: 0.45;
      cursor: not-allowed;
    }}
    .btn-secondary {{
      background: var(--surface-alt);
      color: var(--text);
      border: 1px solid var(--border);
    }}
    #error-banner {{
      padding: 12px 16px;
      margin-bottom: 16px;
      border-radius: 8px;
      border: 1px solid rgba(248, 113, 113, 0.45);
      background: var(--warn-bg);
      color: var(--warn-fg);
      font-weight: 600;
    }}
    #loading-indicator {{
      margin-bottom: 12px;
      color: var(--accent);
      font-size: 0.9rem;
      font-weight: 600;
    }}
    .status-row {{
      margin-bottom: 14px;
      color: var(--muted);
      font-size: 0.9rem;
    }}
    .layout-split {{
      display: grid;
      grid-template-columns: minmax(0, 1fr) 320px;
      gap: 20px;
      align-items: start;
    }}
    @media (max-width: 900px) {{
      .layout-split {{
        grid-template-columns: minmax(0, 1fr);
      }}
    }}
    #product-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(230px, 1fr));
      gap: 14px;
    }}
    .product-card {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 16px;
      display: flex;
      flex-direction: column;
      gap: 10px;
      min-width: 0;
    }}
    .card-header {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
    }}
    .category-tag {{
      font-size: 0.74rem;
      color: var(--accent);
      text-transform: uppercase;
      letter-spacing: 0.05em;
      font-weight: 600;
    }}
    .stock-badge {{
      font-size: 0.74rem;
      padding: 3px 8px;
      border-radius: 999px;
      font-weight: 600;
    }}
    .in-stock {{ background: var(--ok-bg); color: var(--ok-fg); }}
    .out-of-stock {{ background: var(--warn-bg); color: var(--warn-fg); }}
    .product-name {{
      margin: 0;
      font-size: 1.04rem;
    }}
    .product-desc {{
      margin: 0;
      color: var(--muted);
      font-size: 0.84rem;
      line-height: 1.4;
    }}
    .product-footer {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      margin-top: auto;
      padding-top: 10px;
      border-top: 1px solid rgba(148, 163, 184, 0.15);
    }}
    .product-price {{
      font-size: 1.1rem;
      font-weight: 700;
      color: #e2e8f0;
    }}
    .add-to-cart-btn {{
      padding: 8px 12px;
      font-size: 0.82rem;
    }}
    .cart-drawer {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 18px;
      display: flex;
      flex-direction: column;
      gap: 12px;
      min-width: 0;
    }}
    .cart-header {{
      display: flex;
      justify-content: space-between;
      align-items: center;
    }}
    .cart-header h2 {{
      margin: 0;
      font-size: 1.1rem;
    }}
    .cart-list {{
      list-style: none;
      margin: 0;
      padding: 0;
      display: flex;
      flex-direction: column;
      gap: 8px;
    }}
    .cart-item-row {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      padding: 8px 10px;
      background: var(--surface-alt);
      border-radius: 8px;
      font-size: 0.86rem;
    }}
    .cart-total-row {{
      display: flex;
      justify-content: space-between;
      font-weight: 700;
      font-size: 1.02rem;
      padding-top: 8px;
      border-top: 1px solid var(--border);
    }}
    .checkout-form {{
      display: flex;
      flex-direction: column;
      gap: 10px;
    }}
    #checkout-confirmation {{
      padding: 10px 12px;
      border-radius: 8px;
      background: var(--ok-bg);
      color: var(--ok-fg);
      font-size: 0.86rem;
      font-weight: 600;
    }}
    .empty-state {{
      grid-column: 1 / -1;
      text-align: center;
      padding: 32px;
      border: 1px dashed var(--border);
      border-radius: 12px;
      color: var(--muted);
    }}
  </style>
</head>
<body>
  <header>
    <div class="container" style="padding: 0;">
      <h1>ChaosPulse Catalog</h1>
      <p class="subtitle">Resilience-tested product storefront backed by FastAPI</p>
    </div>
  </header>

  <main class="container">
    <form class="search-bar" id="filter-form" onsubmit="return false;" aria-label="Product filters">
      <input
        id="search-box"
        name="q"
        type="text"
        placeholder="Search products..."
        aria-label="Search products"
      />
      <select
        id="category-filter"
        name="category"
        data-testid="category-filter"
        aria-label="Filter by category"
      >
        <option value="">All Categories</option>
        {category_options}
      </select>
      <input
        id="max-price-input"
        name="max_price"
        type="number"
        min="0"
        step="1"
        placeholder="Max price ($)"
        data-testid="max-price-input"
        aria-label="Maximum price"
      />
      <button type="button" data-testid="filter-btn" class="btn filter-btn">
        Filter Products
      </button>
    </form>

    <div id="error-banner" role="alert" aria-live="assertive" hidden></div>
    <div id="loading-indicator" aria-live="polite" hidden>Loading catalog...</div>
    <div class="status-row" id="result-summary">Showing {len(snapshot)} products</div>

    <div class="layout-split">
      <section id="product-grid" aria-label="Product catalog">
        {initial_cards}
      </section>

      <aside class="cart-drawer" id="cart-drawer" data-testid="cart-summary" aria-label="Shopping cart">
        <div class="cart-header">
          <h2>Cart Summary</h2>
          <span class="stock-badge in-stock" id="cart-count" data-testid="cart-count">0 items</span>
        </div>
        <ul class="cart-list" id="cart-items">
          <li class="muted" style="color: var(--muted); font-size: 0.85rem;">Cart is empty.</li>
        </ul>
        <div class="cart-total-row">
          <span>Total</span>
          <span id="cart-total" data-testid="cart-total">$0.00</span>
        </div>
        <form class="checkout-form" id="checkout-form" onsubmit="return false;">
          <input
            id="checkout-email"
            type="email"
            placeholder="you@example.com"
            value="sdet@chaospulse.dev"
            aria-label="Customer email"
            required
          />
          <button
            type="button"
            class="btn"
            id="checkout-btn"
            data-testid="checkout-btn"
            disabled
          >
            Complete Checkout
          </button>
        </form>
        <div id="checkout-confirmation" data-testid="checkout-confirmation" role="status" hidden></div>
      </aside>
    </div>
  </main>

  <script id="initial-catalog-data" type="application/json">{initial_catalog_json}</script>
  <script>
    (function () {{
      const searchBox = document.getElementById("search-box");
      const categorySelect = document.getElementById("category-filter");
      const maxPriceInput = document.getElementById("max-price-input");
      const filterBtn = document.querySelector('[data-testid="filter-btn"]');
      const productGrid = document.getElementById("product-grid");
      const errorBanner = document.getElementById("error-banner");
      const loadingIndicator = document.getElementById("loading-indicator");
      const resultSummary = document.getElementById("result-summary");
      const cartCountEl = document.getElementById("cart-count");
      const cartItemsEl = document.getElementById("cart-items");
      const cartTotalEl = document.getElementById("cart-total");
      const checkoutEmailEl = document.getElementById("checkout-email");
      const checkoutBtn = document.getElementById("checkout-btn");
      const checkoutConfEl = document.getElementById("checkout-confirmation");

      let catalogById = new Map();
      try {{
        const seed = JSON.parse(document.getElementById("initial-catalog-data").textContent || "[]");
        seed.forEach((item) => catalogById.set(item.id, item));
      }} catch (_) {{}}

      const cart = new Map();

      function escapeHtml(value) {{
        return String(value)
          .replace(/&/g, "&amp;")
          .replace(/</g, "&lt;")
          .replace(/>/g, "&gt;")
          .replace(/"/g, "&quot;")
          .replace(/'/g, "&#39;");
      }}

      function showError(message) {{
        errorBanner.textContent = message;
        errorBanner.hidden = false;
      }}

      function clearError() {{
        errorBanner.textContent = "";
        errorBanner.hidden = true;
      }}

      function validateProductsPayload(data) {{
        if (!Array.isArray(data)) {{
          return false;
        }}
        return data.every(
          (item) =>
            item &&
            typeof item === "object" &&
            typeof item.id === "number" &&
            typeof item.name === "string" &&
            item.name.length > 0 &&
            typeof item.price === "number" &&
            Number.isFinite(item.price)
        );
      }}

      function renderCart() {{
        let totalQty = 0;
        let totalAmount = 0;
        const rows = [];

        cart.forEach((entry) => {{
          totalQty += entry.quantity;
          totalAmount += entry.price * entry.quantity;
          rows.push(`
            <li class="cart-item-row" data-cart-product-id="${{escapeHtml(entry.id)}}">
              <span>${{escapeHtml(entry.name)}} &times; ${{entry.quantity}}</span>
              <span>$${{(entry.price * entry.quantity).toFixed(2)}}</span>
            </li>
          `);
        }});

        cartCountEl.textContent = `${{totalQty}} item${{totalQty === 1 ? "" : "s"}}`;
        cartTotalEl.textContent = `$${{totalAmount.toFixed(2)}}`;
        checkoutBtn.disabled = totalQty === 0;

        if (rows.length === 0) {{
          cartItemsEl.innerHTML = '<li style="color: var(--muted); font-size: 0.85rem;">Cart is empty.</li>';
        }} else {{
          cartItemsEl.innerHTML = rows.join("");
        }}
      }}

      function addToCart(productId) {{
        const item = catalogById.get(productId);
        if (!item || !item.in_stock) {{
          return;
        }}
        checkoutConfEl.hidden = true;
        const existing = cart.get(productId);
        if (existing) {{
          existing.quantity += 1;
        }} else {{
          cart.set(productId, {{
            id: item.id,
            name: item.name,
            price: item.price,
            quantity: 1,
          }});
        }}
        renderCart();
      }}

      function bindAddButtons() {{
        productGrid.querySelectorAll(".add-to-cart-btn").forEach((btn) => {{
          btn.addEventListener("click", () => {{
            const pid = parseInt(btn.getAttribute("data-product-id") || "0", 10);
            if (pid > 0) addToCart(pid);
          }});
        }});
      }}

      function renderProducts(items) {{
        if (items.length === 0) {{
          productGrid.innerHTML = '<div class="empty-state" data-testid="empty-state">No matching products found.</div>';
          resultSummary.textContent = "Showing 0 products";
          return;
        }}
        items.forEach((item) => catalogById.set(item.id, item));
        resultSummary.textContent = `Showing ${{items.length}} product${{items.length === 1 ? "" : "s"}}`;
        productGrid.innerHTML = items
          .map((item) => {{
            const inStock = Boolean(item.in_stock) && (item.stock_qty === undefined || item.stock_qty > 0);
            const qtySuffix = typeof item.stock_qty === "number" && inStock ? ` (${{item.stock_qty}})` : "";
            const stockLabel = inStock ? `In Stock${{qtySuffix}}` : "Out of Stock";
            const stockClass = inStock ? "in-stock" : "out-of-stock";
            const disabledAttr = inStock ? "" : " disabled";
            const btnLabel = inStock ? "Add to Cart" : "Unavailable";
            return `
              <article class="product-card" data-product-id="${{escapeHtml(item.id)}}">
                <div class="card-header">
                  <span class="category-tag">${{escapeHtml(item.category || "General")}}</span>
                  <span class="stock-badge ${{stockClass}}">${{stockLabel}}</span>
                </div>
                <h2 class="product-name">${{escapeHtml(item.name)}}</h2>
                <p class="product-desc">${{escapeHtml(item.description || "")}}</p>
                <div class="product-footer">
                  <span class="product-price">$${{item.price.toFixed(2)}}</span>
                  <button
                    type="button"
                    class="btn add-to-cart-btn"
                    data-testid="add-to-cart-${{escapeHtml(item.id)}}"
                    data-product-id="${{escapeHtml(item.id)}}"
                    aria-label="Add ${{escapeHtml(item.name)}} to cart"${{disabledAttr}}
                  >${{btnLabel}}</button>
                </div>
              </article>
            `;
          }})
          .join("");
        bindAddButtons();
      }}

      async function applyFilter() {{
        clearError();
        loadingIndicator.hidden = false;
        const params = new URLSearchParams();
        const query = searchBox.value.trim();
        const category = categorySelect.value.trim();
        const maxPrice = maxPriceInput.value.trim();

        if (query) params.set("q", query);
        if (category) params.set("category", category);
        if (maxPrice) params.set("max_price", maxPrice);

        const qs = params.toString();
        const url = qs ? `/api/products?${{qs}}` : "/api/products";

        try {{
          const response = await fetch(url, {{ headers: {{ Accept: "application/json" }} }});
          if (!response.ok) {{
            showError(`Catalog service unavailable (HTTP ${{response.status}}). Please retry shortly.`);
            return;
          }}
          const data = await response.json();
          if (!validateProductsPayload(data)) {{
            showError("Received malformed product catalog payload (contract schema mismatch).");
            return;
          }}
          renderProducts(data);
        }} catch (err) {{
          showError(`Network error while loading products: ${{err.message}}`);
        }} finally {{
          loadingIndicator.hidden = true;
        }}
      }}

      async function submitCheckout() {{
        clearError();
        checkoutConfEl.hidden = true;
        if (cart.size === 0) return;

        const email = checkoutEmailEl.value.trim();
        const items = Array.from(cart.values()).map((entry) => ({{
          product_id: entry.id,
          quantity: entry.quantity,
        }}));
        const idemKey = `ui-${{Date.now()}}-${{Math.random().toString(36).slice(2, 10)}}`;

        checkoutBtn.disabled = true;
        try {{
          const response = await fetch("/api/cart/checkout", {{
            method: "POST",
            headers: {{
              "Content-Type": "application/json",
              "Idempotency-Key": idemKey,
            }},
            body: JSON.stringify({{ customer_email: email, items }}),
          }});
          const payload = await response.json().catch(() => ({{}}));
          if (!response.ok) {{
            showError(`Checkout failed (HTTP ${{response.status}}): ${{payload.detail || payload.error || "Service error"}}`);
            renderCart();
            return;
          }}
          cart.clear();
          renderCart();
          checkoutConfEl.textContent = `Order ${{payload.order_id}} confirmed ($${{Number(payload.total_amount).toFixed(2)}}).`;
          checkoutConfEl.hidden = false;
        }} catch (err) {{
          showError(`Checkout network error: ${{err.message}}`);
          renderCart();
        }}
      }}

      bindAddButtons();
      renderCart();

      filterBtn.addEventListener("click", applyFilter);
      checkoutBtn.addEventListener("click", submitCheckout);
      searchBox.addEventListener("keydown", (event) => {{
        if (event.key === "Enter") {{
          event.preventDefault();
          applyFilter();
        }}
      }});
    }})();
  </script>
</body>
</html>
"""
    return HTMLResponse(content=page_html)

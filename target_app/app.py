"""Target FastAPI product catalog application for ChaosPulse testing."""

from __future__ import annotations

import html
from typing import Optional

from fastapi import FastAPI, Query
from fastapi.responses import HTMLResponse, JSONResponse

app = FastAPI(title="ChaosPulse Target Catalog", version="1.0.0")

PRODUCTS: list[dict] = [
    {
        "id": 1,
        "name": "Chaos Pulse Monitor",
        "price": 149.99,
        "in_stock": True,
        "category": "Observability",
    },
    {
        "id": 2,
        "name": "Resilient Mesh Router",
        "price": 299.50,
        "in_stock": True,
        "category": "Networking",
    },
    {
        "id": 3,
        "name": "Latency Probe Kit",
        "price": 89.00,
        "in_stock": True,
        "category": "Diagnostics",
    },
    {
        "id": 4,
        "name": "Contract Validator Pro",
        "price": 199.00,
        "in_stock": False,
        "category": "Testing",
    },
    {
        "id": 5,
        "name": "Canary Deploy Hub",
        "price": 249.00,
        "in_stock": True,
        "category": "Deployment",
    },
    {
        "id": 6,
        "name": "Fault Injector Mini",
        "price": 59.95,
        "in_stock": False,
        "category": "Chaos",
    },
]


def _render_product_cards(items: list[dict]) -> str:
    if not items:
        return '<div class="empty-state">No matching products found.</div>'
    cards: list[str] = []
    for product in items:
        stock_label = "In Stock" if product["in_stock"] else "Out of Stock"
        stock_class = "in-stock" if product["in_stock"] else "out-of-stock"
        name_esc = html.escape(str(product["name"]))
        category_esc = html.escape(str(product.get("category", "General")))
        cards.append(
            f"""
            <article class="product-card" data-product-id="{product['id']}">
              <div class="card-header">
                <span class="category-tag">{category_esc}</span>
                <span class="stock-badge {stock_class}">{stock_label}</span>
              </div>
              <h2 class="product-name">{name_esc}</h2>
              <div class="product-footer">
                <span class="product-price">${product['price']:.2f}</span>
                <span class="product-id">SKU #{product['id']}</span>
              </div>
            </article>
            """.strip()
        )
    return "\n".join(cards)


@app.get("/api/health")
def health_check() -> JSONResponse:
    """Return service health status."""
    return JSONResponse(content={"status": "ok", "service": "target_app"})


@app.get("/api/products")
def list_products(
    q: Optional[str] = Query(default=None, description="Case-insensitive name filter"),
    in_stock: Optional[bool] = Query(default=None, description="Filter by stock availability"),
) -> list[dict]:
    """Return filtered product catalog items."""
    results = PRODUCTS
    if q is not None and q.strip():
        needle = q.strip().lower()
        results = [item for item in results if needle in item["name"].lower()]
    if in_stock is not None:
        results = [item for item in results if item["in_stock"] is in_stock]
    return results


@app.get("/", response_class=HTMLResponse)
def catalog_page() -> HTMLResponse:
    """Serve the product catalog UI."""
    initial_cards = _render_product_cards(PRODUCTS)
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
    body {{
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      min-height: 100vh;
    }}
    header {{
      border-bottom: 1px solid var(--border);
      padding: 20px 24px;
      background: rgba(15, 23, 42, 0.9);
    }}
    .container {{
      max-width: 1040px;
      margin: 0 auto;
      padding: 24px;
    }}
    h1 {{
      margin: 0 0 6px 0;
      font-size: 1.65rem;
    }}
    .subtitle {{
      margin: 0;
      color: var(--muted);
      font-size: 0.95rem;
    }}
    .search-bar {{
      display: flex;
      gap: 12px;
      margin-bottom: 20px;
      flex-wrap: wrap;
    }}
    #search-box {{
      flex: 1 1 280px;
      padding: 12px 14px;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--text);
      font-size: 0.95rem;
    }}
    #search-box:focus {{
      outline: 2px solid var(--accent);
      border-color: transparent;
    }}
    .btn.filter-btn {{
      padding: 12px 20px;
      border: none;
      border-radius: 8px;
      background: var(--accent);
      color: #082f49;
      font-weight: 700;
      font-size: 0.95rem;
      cursor: pointer;
    }}
    .btn.filter-btn:hover {{
      background: var(--accent-hover);
    }}
    #error-banner {{
      padding: 12px 16px;
      margin-bottom: 18px;
      border-radius: 8px;
      border: 1px solid rgba(248, 113, 113, 0.45);
      background: var(--warn-bg);
      color: var(--warn-fg);
      font-weight: 600;
    }}
    .status-row {{
      margin-bottom: 16px;
      color: var(--muted);
      font-size: 0.9rem;
    }}
    #product-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
      gap: 16px;
    }}
    .product-card {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 18px;
      display: flex;
      flex-direction: column;
      gap: 12px;
    }}
    .card-header {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
    }}
    .category-tag {{
      font-size: 0.75rem;
      color: var(--accent);
      text-transform: uppercase;
      letter-spacing: 0.05em;
      font-weight: 600;
    }}
    .stock-badge {{
      font-size: 0.75rem;
      padding: 3px 9px;
      border-radius: 999px;
      font-weight: 600;
    }}
    .in-stock {{ background: var(--ok-bg); color: var(--ok-fg); }}
    .out-of-stock {{ background: var(--warn-bg); color: var(--warn-fg); }}
    .product-name {{
      margin: 0;
      font-size: 1.08rem;
    }}
    .product-footer {{
      display: flex;
      justify-content: space-between;
      align-items: baseline;
      margin-top: auto;
      padding-top: 8px;
      border-top: 1px solid rgba(148, 163, 184, 0.15);
    }}
    .product-price {{
      font-size: 1.15rem;
      font-weight: 700;
      color: #e2e8f0;
    }}
    .product-id {{
      font-size: 0.8rem;
      color: var(--muted);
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
    <form class="search-bar" id="filter-form" onsubmit="return false;">
      <input
        id="search-box"
        name="q"
        type="text"
        placeholder="Search products..."
        aria-label="Search products"
      />
      <button type="button" data-testid="filter-btn" class="btn filter-btn">
        Filter Products
      </button>
    </form>

    <div id="error-banner" role="alert" hidden></div>
    <div class="status-row" id="result-summary">Showing {len(PRODUCTS)} products</div>

    <section id="product-grid" aria-label="Product catalog">
      {initial_cards}
    </section>
  </main>

  <script>
    (function () {{
      const searchBox = document.getElementById("search-box");
      const filterBtn = document.querySelector('[data-testid="filter-btn"]');
      const productGrid = document.getElementById("product-grid");
      const errorBanner = document.getElementById("error-banner");
      const resultSummary = document.getElementById("result-summary");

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

      function renderProducts(items) {{
        if (!Array.isArray(items) || items.length === 0) {{
          productGrid.innerHTML = '<div class="empty-state">No matching products found.</div>';
          resultSummary.textContent = "Showing 0 products";
          return;
        }}
        resultSummary.textContent = `Showing ${{items.length}} product${{items.length === 1 ? "" : "s"}}`;
        productGrid.innerHTML = items
          .map((item) => {{
            const inStock = Boolean(item.in_stock);
            const stockLabel = inStock ? "In Stock" : "Out of Stock";
            const stockClass = inStock ? "in-stock" : "out-of-stock";
            const priceText = typeof item.price === "number" ? `$${{item.price.toFixed(2)}}` : "N/A";
            return `
              <article class="product-card" data-product-id="${{escapeHtml(item.id)}}">
                <div class="card-header">
                  <span class="category-tag">${{escapeHtml(item.category || "General")}}</span>
                  <span class="stock-badge ${{stockClass}}">${{stockLabel}}</span>
                </div>
                <h2 class="product-name">${{escapeHtml(item.name)}}</h2>
                <div class="product-footer">
                  <span class="product-price">${{priceText}}</span>
                  <span class="product-id">SKU #${{escapeHtml(item.id)}}</span>
                </div>
              </article>
            `;
          }})
          .join("");
      }}

      async function applyFilter() {{
        clearError();
        const query = searchBox.value.trim();
        const url = query
          ? `/api/products?q=${{encodeURIComponent(query)}}`
          : "/api/products";

        try {{
          const response = await fetch(url, {{ headers: {{ Accept: "application/json" }} }});
          if (!response.ok) {{
            showError(`Catalog service unavailable (HTTP ${{response.status}}). Please retry shortly.`);
            return;
          }}
          const data = await response.json();
          renderProducts(data);
        }} catch (err) {{
          showError(`Network error while loading products: ${{err.message}}`);
        }}
      }}

      filterBtn.addEventListener("click", applyFilter);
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

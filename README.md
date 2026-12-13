# ChaosPulse

**ChaosPulse** is a production-grade SDET resilience engineering, fault-injection proxy, cross-browser UI automation, live observability dashboard, and AI-assisted Playwright self-healing framework.

## Architecture

```text
+----------------------------------+       +---------------------------------------------+       +-----------------------------------+
|  PyTest SDET Suite (87 runs)     |       |  ChaosPulse Reverse Proxy (:8000)           |       |  Target Storefront App (:8001)    |
|  - tests/api/  (27 tests)        | HTTP  |  - /chaos/config (GET / POST)               | HTTP  |  - GET / (Catalog + Cart UI)      |
|  - tests/ui/   (16 x 3 browsers) +------>+  - latency_ms + latency_jitter_ms           +------>+  - GET /api/health (uptime/deps)  |
|  - tests/unit/ (12 healer tests) |       |  - error_rate + error_status (503/429/502)  |       |  - GET /api/products (filter/page)|
|  - conftest.py failure hooks     |       |  - corrupt_schema (drop_field / wrong_type) |       |  - GET /api/products/{id}         |
+----------------+-----------------+       |  - target_path_prefix (scoped chaos)        |       |  - POST /api/cart/checkout        |
                 |                         |  - SQLite metrics (/chaos/metrics)          |       |    (Idempotency-Key + stock lock) |
                 | On Failure              |  - Live Dashboard (/dashboard)              |       +-----------------------------------+
                 v                         +----------------------+----------------------+
+----------------------------------+                              ^
|  artifacts/failures/             |                              | Reads /chaos/report
|  - dom_snapshot.html             +------------------------------+----------------------+
|  - screenshot.png                |  healer/root_cause_agent.py                         |
|  - traceback.txt                 |  - 5-class triage: API_CONTRACT_VIOLATION,          |
|  - failure_meta.json             |    RATE_LIMIT_FAULT, BACKEND_CHAOS_FAULT,           |
+----------------------------------+    LATENCY_SLA_BREACH, UI_SELECTOR_DRIFT            |
                                   |  - Gemini/OpenAI REST + offline DOM fuzzy matcher   |
                                   |  - Validates DOM existence & emits unified .diff    |
                                   +-----------------------------------------------------+
```

## Automated Test Suite Breakdown (55 Unique / 87 Executed Tests)

| Layer | Directory / File | Count | What Is Verified |
| :--- | :--- | :---: | :--- |
| **API Contracts & Validation** | `tests/api/test_contracts.py` | **11** | `jsonschema` contracts for `/api/health`, `/api/products`, `/api/products/{id}`, and `POST /api/cart/checkout` (`201`, `400`, `404`, `409`, `422`), pagination, negative/injection boundary inputs, malformed JSON |
| **Chaos Resilience** | `tests/api/test_chaos_resilience.py` | **10** | Exact `503`/`429`/`502`/`500` injection, statistical `error_rate=0.5` bounds, `drop_field` & `wrong_type` schema corruption, latency + jitter accuracy, strict client timeout failure, `target_path_prefix` isolation |
| **Concurrency & Idempotency** | `tests/api/test_concurrency_and_idempotency.py` | **6** | `Idempotency-Key` replay safety, 10-thread duplicate key burst, 8-thread unique key burst, 20-thread SQLite metrics integrity, 15-request async mixed-chaos burst, stock oversell race guard |
| **Cross-Browser UI Flows** | `tests/ui/test_storefront_flows.py` | **9 × 3 = 27** | Initial render, keyword/category/max-price filters, empty state, multi-item cart math, out-of-stock button disabled, E2E checkout, mobile (`375x812`) & desktop (`1440x900`) layout, keyboard/ARIA accessibility |
| **Cross-Browser Fault Tolerance** | `tests/ui/test_ui_fault_tolerance.py` | **7 × 3 = 21** | Error banners on `503` and `429`, safe handling of `drop_field` & `wrong_type` corrupted JSON without `undefined`, high-latency (`1500ms`) recovery, cart preservation on checkout `503`, recovery after `/chaos/reset` |
| **Failure-Analysis Unit Tests** | `tests/unit/test_healer.py` | **12** | All 5 root-cause classifications, CSS & XPath selector drift detection, unified `.diff` AST syntax validity, DOM element existence verification, offline fallback, corrupt artifact resilience, `conftest.py` hook E2E |
| **Total** | | **55 unique / 87 executed** | Executed across **Chromium**, **Firefox**, and **WebKit** |

## Project Structure

```text
ChaosPulse/
├── target_app/
│   └── app.py                  # FastAPI catalog, cart, idempotent checkout & storefront UI
├── proxy/
│   └── main.py                 # Granular fault-injection proxy, SQLite metrics & /dashboard
├── dashboard/
│   └── index.html              # Live observability dashboard
├── healer/
│   └── root_cause_agent.py     # 5-category root-cause classifier & unified .diff generator
├── tests/
│   ├── conftest.py             # Multi-browser Playwright fixtures & failure artifact capture
│   ├── api/
│   │   ├── test_contracts.py
│   │   ├── test_chaos_resilience.py
│   │   └── test_concurrency_and_idempotency.py
│   ├── ui/
│   │   ├── test_storefront_flows.py
│   │   └── test_ui_fault_tolerance.py
│   └── unit/
│       └── test_healer.py
├── .github/workflows/
│   └── chaospulse-ci.yml
├── requirements.txt
├── Dockerfile
├── docker-compose.yml
└── README.md
```

## Quickstart (Local Virtual Environment)

### 1. Install Dependencies & Browsers

**Windows (PowerShell):**
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
playwright install chromium firefox webkit
```

**macOS / Linux:**
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium firefox webkit
```

### 2. Start Services

```bash
uvicorn target_app.app:app --host 127.0.0.1 --port 8001
uvicorn proxy.main:app --host 127.0.0.1 --port 8000
```

Open the storefront at `http://127.0.0.1:8000/` and the live observability dashboard at `http://127.0.0.1:8000/dashboard`.

### 3. Run Suites

```bash
# Full 87-test suite across Chromium, Firefox, and WebKit
pytest -v --browser chromium --browser firefox --browser webkit

# Targeted suites
pytest tests/api -v
pytest tests/unit -v
pytest tests/ui -v --browser chromium
pytest tests/ui -v --browser firefox --browser webkit
```

### 4. Simulate Selector Drift & Run Self-Healing Agent

**Windows (PowerShell):**
```powershell
$env:SIMULATE_BROKEN_SELECTOR = "1"
pytest tests/ui/test_storefront_flows.py -k test_keyword_search_filters_products_with_self_healing_toggle --browser chromium -v
Remove-Item Env:SIMULATE_BROKEN_SELECTOR
python healer/root_cause_agent.py
```

**macOS / Linux:**
```bash
SIMULATE_BROKEN_SELECTOR=1 pytest tests/ui/test_storefront_flows.py -k test_keyword_search_filters_products_with_self_healing_toggle --browser chromium -v
python healer/root_cause_agent.py
```

## Runtime Chaos API

- `GET /chaos/config` — inspect active chaos rules
- `POST /chaos/config` — update `latency_ms`, `latency_jitter_ms`, `error_rate`, `error_status` (`429`/`500`/`502`/`503`), `corrupt_schema`, `corrupt_mode` (`drop_field`/`wrong_type`), `target_path_prefix`
- `POST /chaos/reset` — reset all fault rules to clean defaults
- `GET /chaos/metrics` — view `total_requests`, `status_counts`, `fault_counts`, `p50`/`p95`/`avg`/`max` latency, and recent requests
- `POST /chaos/metrics/reset` — clear SQLite metrics
- `GET /chaos/report` — fetch the latest healer analysis JSON

Example (path-scoped fault injection targeting only `/api/cart`):
```bash
curl -X POST http://127.0.0.1:8000/chaos/config \
  -H "Content-Type: application/json" \
  -d '{"error_rate": 1.0, "error_status": 503, "target_path_prefix": "/api/cart"}'
```

## Docker Compose

```bash
docker compose up --build
```

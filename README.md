# ChaosPulse

**ChaosPulse** is an end-to-end resilience testing, fault-injection proxy, live observability dashboard, and AI-assisted Playwright self-healing suite.

## Architecture

```text
+-----------------------+        +-----------------------------------+        +---------------------------+
|  PyTest + Playwright  |  HTTP  |  ChaosPulse Reverse Proxy (:8000) |  HTTP  |  Target Catalog App       |
|  - test_api_contracts +------->+  - /chaos/config (GET / POST)     +------->+  (:8001)                  |
|  - test_ui_resilience |        |  - latency_ms / error_rate (503/  |        |  - GET / (HTML Catalog)   |
|  - conftest.py hooks  |        |    429) / corrupt_schema          |        |  - GET /api/health        |
+-----------+-----------+        |  - SQLite metrics (/chaos/metrics)|        |  - GET /api/products      |
            |                    |  - Live UI (/dashboard)           |        +---------------------------+
            | On Failure         +-----------------+-----------------+
            v                                      ^
+-----------------------+                          | Reads /chaos/report
|  artifacts/failures/  |        +-----------------+-----------------+
|  - dom_snapshot.html  +------->+  healer/root_cause_agent.py       |
|  - screenshot.png     |        |  - Classifies Chaos vs UI Drift   |
|  - traceback.txt      |        |  - Gemini/OpenAI REST + Offline   |
|  - failure_meta.json  |        |    Deterministic DOM Fuzzy Matcher|
+-----------------------+        |  - Emits unified .diff patches    |
                                 +-----------------------------------+
```

## Features

- **Target Product Catalog (`target_app/app.py`)**: FastAPI app serving a dark-themed product catalog UI at `/` (`#search-box`, `[data-testid="filter-btn"]`, `.product-card`) and structured JSON APIs at `/api/health` and `/api/products`.
- **Fault-Injection Reverse Proxy (`proxy/main.py`)**: Forwards HTTP traffic to `target_app` while applying runtime fault rules configured at `/chaos/config` (`latency_ms`, `error_rate` returning HTTP 503/429, and `corrupt_schema`). Logs every request to SQLite exposed at `/chaos/metrics`.
- **Automatic Failure Capture (`tests/conftest.py`)**: `pytest_runtest_makereport` hook saves `dom_snapshot.html`, `screenshot.png`, `traceback.txt`, and `failure_meta.json` under `artifacts/failures/` on any test failure.
- **Contract & UI Resilience Tests (`tests/`)**: `jsonschema` contract assertions under latency and corrupted payloads, plus Playwright browser resilience checks with a toggleable `SIMULATE_BROKEN_SELECTOR=1` mode.
- **Self-Healing Root-Cause Agent (`healer/root_cause_agent.py`)**: Distinguishes backend/chaos faults from UI selector drift, uses Gemini or OpenAI REST APIs if `GEMINI_API_KEY`/`OPENAI_API_KEY` are set (with a deterministic offline DOM fuzzy-matcher fallback), and generates unified `.diff` patches under `artifacts/patches/`.
- **Live Observability Dashboard (`dashboard/index.html`)**: Served at `http://127.0.0.1:8000/dashboard` with live request counts, fault breakdown, `p50`/`p95` latency metrics, runtime chaos controls, and latest healer `.diff` reports.

## Project Structure

```text
ChaosPulse/
├── target_app/
│   └── app.py
├── proxy/
│   └── main.py
├── dashboard/
│   └── index.html
├── healer/
│   └── root_cause_agent.py
├── tests/
│   ├── conftest.py
│   ├── test_api_contracts.py
│   ├── test_ui_resilience.py
│   └── test_healer.py
├── .github/workflows/
│   └── chaospulse-ci.yml
├── requirements.txt
├── Dockerfile
├── docker-compose.yml
└── README.md
```

## Quickstart (Local Virtual Environment)

### 1. Install Dependencies

**Windows (PowerShell):**
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
playwright install chromium
```

**macOS / Linux:**
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

### 2. Start Services

In two terminals (or background jobs):
```bash
uvicorn target_app.app:app --host 127.0.0.1 --port 8001
uvicorn proxy.main:app --host 127.0.0.1 --port 8000
```

Open the live dashboard at: `http://127.0.0.1:8000/dashboard`

### 3. Run Normal Test Suite

```bash
pytest -v
```

### 4. Simulate Selector Drift & Run Self-Healing Agent

**Windows (PowerShell):**
```powershell
$env:SIMULATE_BROKEN_SELECTOR = "1"
pytest tests/test_ui_resilience.py -k test_search_and_filter_products -v
Remove-Item Env:SIMULATE_BROKEN_SELECTOR
python healer/root_cause_agent.py
```

**macOS / Linux:**
```bash
SIMULATE_BROKEN_SELECTOR=1 pytest tests/test_ui_resilience.py -k test_search_and_filter_products -v
python healer/root_cause_agent.py
```

Inspect the generated patch under `artifacts/patches/` and refresh `http://127.0.0.1:8000/dashboard` to view the root-cause analysis and diff.

## Runtime Chaos API

- `GET /chaos/config` — inspect active chaos rules
- `POST /chaos/config` — update `latency_ms`, `error_rate`, `corrupt_schema`
- `POST /chaos/reset` — reset all fault rules to defaults
- `GET /chaos/metrics` — view total requests, status counts, fault breakdown, `p50`/`p95` latency, and recent requests
- `GET /chaos/report` — fetch the latest healer analysis JSON

Example:
```bash
curl -X POST http://127.0.0.1:8000/chaos/config \
  -H "Content-Type: application/json" \
  -d '{"latency_ms": 300, "error_rate": 0.25, "corrupt_schema": false}'
```

## Docker Compose

```bash
docker compose up --build
```

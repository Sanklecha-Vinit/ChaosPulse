"""FastAPI fault-injection reverse proxy and observability control plane."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import random
import sqlite3
import threading
import time
from typing import Literal, Optional

from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
import httpx
from pydantic import BaseModel, Field, field_validator

REPO_ROOT = Path(__file__).resolve().parent.parent
TARGET_URL = os.getenv("TARGET_URL", "http://127.0.0.1:8001").rstrip("/")
METRICS_DB_PATH = Path(
    os.getenv("METRICS_DB_PATH", str(REPO_ROOT / "artifacts" / "chaos_metrics.db"))
)
HEALER_REPORT_PATH = Path(
    os.getenv("HEALER_REPORT_PATH", str(REPO_ROOT / "artifacts" / "healer_report.json"))
)
DASHBOARD_PATH = REPO_ROOT / "dashboard" / "index.html"

ALLOWED_ERROR_STATUSES = {429, 500, 502, 503}

HOP_BY_HOP_REQUEST_HEADERS = {
    "host",
    "content-length",
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
}

HOP_BY_HOP_RESPONSE_HEADERS = {
    "content-length",
    "content-encoding",
    "transfer-encoding",
    "connection",
    "keep-alive",
    "te",
    "trailers",
    "upgrade",
}


class ChaosConfig(BaseModel):
    """Runtime fault-injection rules."""

    latency_ms: int = Field(default=0, ge=0, description="Base artificial delay in milliseconds")
    latency_jitter_ms: int = Field(
        default=0,
        ge=0,
        description="Optional symmetric +/- jitter around latency_ms",
    )
    error_rate: float = Field(
        default=0.0,
        ge=0.0,
        le=1.0,
        description="Probability (0.0-1.0) of injecting an HTTP error response",
    )
    error_status: Optional[int] = Field(
        default=None,
        description="Specific HTTP status code to inject (429, 500, 502, 503) or null for random 503/429",
    )
    corrupt_schema: bool = Field(
        default=False,
        description="Mutate JSON responses to trigger contract validation failures",
    )
    corrupt_mode: Literal["drop_field", "wrong_type"] = Field(
        default="drop_field",
        description="How corrupt_schema mutates payloads: drop_field or wrong_type",
    )
    target_path_prefix: Optional[str] = Field(
        default=None,
        description="Optional path prefix filter (e.g. '/api/cart') scoping fault injection",
    )

    @field_validator("error_status")
    @classmethod
    def validate_error_status(cls, value: Optional[int]) -> Optional[int]:
        if value is not None and value not in ALLOWED_ERROR_STATUSES:
            raise ValueError(f"error_status must be one of {sorted(ALLOWED_ERROR_STATUSES)}")
        return value


class ChaosConfigUpdate(BaseModel):
    """Partial or full update payload for chaos configuration."""

    latency_ms: Optional[int] = Field(default=None, ge=0)
    latency_jitter_ms: Optional[int] = Field(default=None, ge=0)
    error_rate: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    error_status: Optional[int] = Field(default=None)
    corrupt_schema: Optional[bool] = Field(default=None)
    corrupt_mode: Optional[Literal["drop_field", "wrong_type"]] = Field(default=None)
    target_path_prefix: Optional[str] = Field(default=None)

    @field_validator("error_status")
    @classmethod
    def validate_error_status(cls, value: Optional[int]) -> Optional[int]:
        if value is not None and value not in ALLOWED_ERROR_STATUSES:
            raise ValueError(f"error_status must be one of {sorted(ALLOWED_ERROR_STATUSES)}")
        return value


_config_lock = threading.Lock()
_chaos_config = ChaosConfig()
_db_lock = threading.Lock()


def _init_db() -> None:
    METRICS_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _db_lock:
        conn = sqlite3.connect(METRICS_DB_PATH, timeout=30.0)
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS request_metrics (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    method TEXT NOT NULL,
                    path TEXT NOT NULL,
                    status_code INTEGER NOT NULL,
                    injected_fault TEXT NOT NULL,
                    latency_ms REAL NOT NULL
                )
                """
            )
            conn.commit()
        finally:
            conn.close()


def _record_metric(
    method: str,
    path: str,
    status_code: int,
    injected_fault: str,
    latency_ms: float,
) -> None:
    timestamp = datetime.now(timezone.utc).isoformat()
    with _db_lock:
        conn = sqlite3.connect(METRICS_DB_PATH, timeout=30.0)
        try:
            conn.execute(
                """
                INSERT INTO request_metrics (timestamp, method, path, status_code, injected_fault, latency_ms)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (timestamp, method, path, status_code, injected_fault, round(latency_ms, 2)),
            )
            conn.commit()
        finally:
            conn.close()


def _percentile(sorted_values: list[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return round(sorted_values[0], 2)
    rank = (pct / 100.0) * (len(sorted_values) - 1)
    lower = math.floor(rank)
    upper = math.ceil(rank)
    if lower == upper:
        return round(sorted_values[lower], 2)
    fraction = rank - lower
    interpolated = sorted_values[lower] + (sorted_values[upper] - sorted_values[lower]) * fraction
    return round(interpolated, 2)


def _corrupt_json_payload(payload: object, mode: str = "drop_field") -> object:
    """Mutate JSON responses to simulate missing fields or wrong field types."""
    if isinstance(payload, list):
        return [_corrupt_json_payload(item, mode=mode) for item in payload]

    if isinstance(payload, dict):
        copy_payload = dict(payload)
        if isinstance(copy_payload.get("products"), list):
            copy_payload["products"] = _corrupt_json_payload(copy_payload["products"], mode=mode)
            return copy_payload

        if mode == "wrong_type":
            if "price" in copy_payload:
                copy_payload["price"] = "CORRUPT_PRICE"
                return copy_payload
            if "total_amount" in copy_payload:
                copy_payload["total_amount"] = "CORRUPT_TOTAL"
                return copy_payload
            if "product_count" in copy_payload:
                copy_payload["product_count"] = "CORRUPT_COUNT"
                return copy_payload
            if copy_payload:
                first_key = next(iter(copy_payload))
                copy_payload[first_key] = 99999 if isinstance(copy_payload[first_key], str) else "CORRUPT"
                return copy_payload

        for key in ("price", "order_id", "status", "name", "id"):
            if key in copy_payload:
                copy_payload.pop(key)
                return copy_payload
        if copy_payload:
            copy_payload.pop(next(iter(copy_payload)))
        return copy_payload

    return payload


def _get_config_snapshot() -> ChaosConfig:
    with _config_lock:
        return _chaos_config.model_copy()


def _path_matches_chaos(cfg: ChaosConfig, target_path: str) -> bool:
    prefix = (cfg.target_path_prefix or "").strip()
    if not prefix:
        return True
    return target_path.startswith(prefix)


@asynccontextmanager
async def lifespan(application: FastAPI):
    _init_db()
    async with httpx.AsyncClient(timeout=30.0) as client:
        application.state.http_client = client
        yield


app = FastAPI(
    title="ChaosPulse Fault-Injection Proxy",
    version="2.0.0",
    lifespan=lifespan,
)


@app.get("/chaos/config")
def get_chaos_config() -> dict:
    """Inspect active runtime chaos rules."""
    return _get_config_snapshot().model_dump()


@app.post("/chaos/config")
def update_chaos_config(update: ChaosConfigUpdate) -> dict:
    """Update runtime fault-injection rules."""
    global _chaos_config
    with _config_lock:
        current = _chaos_config.model_dump()
        for field_name in update.model_fields_set:
            value = getattr(update, field_name)
            if value is None and field_name not in {"error_status", "target_path_prefix"}:
                continue
            current[field_name] = value
        _chaos_config = ChaosConfig(**current)
        return _chaos_config.model_dump()


@app.post("/chaos/reset")
def reset_chaos_config() -> dict:
    """Reset runtime fault-injection rules to clean defaults."""
    global _chaos_config
    with _config_lock:
        _chaos_config = ChaosConfig()
        return _chaos_config.model_dump()


@app.post("/chaos/metrics/reset")
def reset_chaos_metrics() -> dict:
    """Clear stored proxy metrics in SQLite for deterministic measurement tests."""
    _init_db()
    with _db_lock:
        conn = sqlite3.connect(METRICS_DB_PATH, timeout=30.0)
        try:
            conn.execute("DELETE FROM request_metrics")
            conn.commit()
        finally:
            conn.close()
    return {"status": "metrics_reset"}


@app.get("/chaos/metrics")
def get_chaos_metrics() -> dict:
    """Return aggregated request, fault, and latency metrics from SQLite."""
    _init_db()
    with _db_lock:
        conn = sqlite3.connect(METRICS_DB_PATH, timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute(
                """
                SELECT id, timestamp, method, path, status_code, injected_fault, latency_ms
                FROM request_metrics
                ORDER BY id DESC
                """
            ).fetchall()
        finally:
            conn.close()

    total_requests = len(rows)
    status_counts: dict[str, int] = {}
    fault_counts = {
        "total_injected": 0,
        "latency": 0,
        "http_500": 0,
        "http_502": 0,
        "http_503": 0,
        "http_429": 0,
        "corrupt_schema": 0,
    }
    latencies: list[float] = []
    recent_requests: list[dict] = []

    for idx, row in enumerate(rows):
        status_key = str(row["status_code"])
        status_counts[status_key] = status_counts.get(status_key, 0) + 1
        latencies.append(float(row["latency_ms"]))

        fault_str = row["injected_fault"] or "none"
        if fault_str != "none":
            fault_counts["total_injected"] += 1
            tokens = [tok.strip() for tok in fault_str.split(",") if tok.strip()]
            for token in tokens:
                if token.startswith("latency"):
                    fault_counts["latency"] += 1
                elif token in {"http_500", "http_502", "http_503", "http_429"}:
                    fault_counts[token] += 1
                elif token.startswith("corrupt_schema"):
                    fault_counts["corrupt_schema"] += 1

        if idx < 50:
            recent_requests.append(
                {
                    "id": row["id"],
                    "timestamp": row["timestamp"],
                    "method": row["method"],
                    "path": row["path"],
                    "status_code": row["status_code"],
                    "injected_fault": fault_str,
                    "latency_ms": row["latency_ms"],
                }
            )

    sorted_latencies = sorted(latencies)
    avg_latency = round(sum(sorted_latencies) / len(sorted_latencies), 2) if sorted_latencies else 0.0
    max_latency = round(sorted_latencies[-1], 2) if sorted_latencies else 0.0

    return {
        "total_requests": total_requests,
        "status_counts": status_counts,
        "fault_counts": fault_counts,
        "latency_ms": {
            "p50": _percentile(sorted_latencies, 50),
            "p95": _percentile(sorted_latencies, 95),
            "avg": avg_latency,
            "max": max_latency,
        },
        "current_config": _get_config_snapshot().model_dump(),
        "recent_requests": recent_requests,
    }


@app.get("/chaos/report")
def get_chaos_report() -> JSONResponse:
    """Return the latest AI Root-Cause / Self-Healing report if present."""
    if HEALER_REPORT_PATH.exists():
        try:
            data = json.loads(HEALER_REPORT_PATH.read_text(encoding="utf-8"))
            return JSONResponse(content=data)
        except Exception as exc:
            return JSONResponse(
                status_code=500,
                content={"status": "error", "detail": f"Failed to read report: {exc}"},
            )
    return JSONResponse(
        content={
            "status": "empty",
            "total_failures_analyzed": 0,
            "analyses": [],
        }
    )


@app.get("/dashboard", response_class=HTMLResponse)
def get_dashboard() -> HTMLResponse:
    """Serve the live ChaosPulse observability dashboard."""
    if not DASHBOARD_PATH.exists():
        return HTMLResponse(
            content="<h1>Dashboard not found</h1>",
            status_code=404,
        )
    return HTMLResponse(content=DASHBOARD_PATH.read_text(encoding="utf-8"))


async def _forward_request(request: Request, target_path: str) -> Response:
    start_time = time.perf_counter()
    cfg = _get_config_snapshot()
    chaos_active = _path_matches_chaos(cfg, target_path)
    injected_faults: list[str] = []

    if chaos_active and (cfg.latency_ms > 0 or cfg.latency_jitter_ms > 0):
        jitter = (
            random.randint(-cfg.latency_jitter_ms, cfg.latency_jitter_ms)
            if cfg.latency_jitter_ms > 0
            else 0
        )
        delay_ms = max(0, cfg.latency_ms + jitter)
        if delay_ms > 0:
            await asyncio.sleep(delay_ms / 1000.0)
        injected_faults.append(f"latency:{delay_ms}ms")

    if chaos_active and cfg.error_rate > 0.0 and random.random() < cfg.error_rate:
        injected_status = cfg.error_status if cfg.error_status is not None else random.choice([503, 429])
        injected_faults.append(f"http_{injected_status}")
        elapsed_ms = (time.perf_counter() - start_time) * 1000.0
        fault_header = ",".join(injected_faults)
        _record_metric(request.method, target_path, injected_status, fault_header, elapsed_ms)
        return JSONResponse(
            status_code=injected_status,
            content={
                "error": "ChaosPulse injected fault",
                "fault": f"http_{injected_status}",
                "status_code": injected_status,
            },
            headers={
                "X-Chaos-Fault": fault_header,
                "X-Chaos-Latency-Ms": f"{elapsed_ms:.2f}",
            },
        )

    upstream_url = f"{TARGET_URL}{target_path}"
    if request.url.query:
        upstream_url = f"{upstream_url}?{request.url.query}"

    req_headers = {
        key: value
        for key, value in request.headers.items()
        if key.lower() not in HOP_BY_HOP_REQUEST_HEADERS
    }
    body = await request.body()

    client: httpx.AsyncClient = request.app.state.http_client
    try:
        upstream_response = await client.request(
            method=request.method,
            url=upstream_url,
            headers=req_headers,
            content=body,
        )
    except httpx.RequestError as exc:
        elapsed_ms = (time.perf_counter() - start_time) * 1000.0
        injected_faults.append("upstream_unreachable")
        fault_header = ",".join(injected_faults)
        _record_metric(request.method, target_path, 502, fault_header, elapsed_ms)
        return JSONResponse(
            status_code=502,
            content={"error": "Upstream target_app unreachable", "detail": str(exc)},
            headers={
                "X-Chaos-Fault": fault_header,
                "X-Chaos-Latency-Ms": f"{elapsed_ms:.2f}",
            },
        )

    resp_content = upstream_response.content
    content_type = upstream_response.headers.get("content-type", "")
    if chaos_active and cfg.corrupt_schema and "application/json" in content_type.lower():
        try:
            parsed = json.loads(resp_content.decode("utf-8"))
            corrupted = _corrupt_json_payload(parsed, mode=cfg.corrupt_mode)
            resp_content = json.dumps(corrupted).encode("utf-8")
            injected_faults.append(f"corrupt_schema:{cfg.corrupt_mode}")
        except Exception:
            pass

    elapsed_ms = (time.perf_counter() - start_time) * 1000.0
    fault_header = ",".join(injected_faults) if injected_faults else "none"
    _record_metric(
        request.method,
        target_path,
        upstream_response.status_code,
        fault_header,
        elapsed_ms,
    )

    resp_headers = {
        key: value
        for key, value in upstream_response.headers.items()
        if key.lower() not in HOP_BY_HOP_RESPONSE_HEADERS
    }
    resp_headers["X-Chaos-Fault"] = fault_header
    resp_headers["X-Chaos-Latency-Ms"] = f"{elapsed_ms:.2f}"

    return Response(
        content=resp_content,
        status_code=upstream_response.status_code,
        headers=resp_headers,
        media_type=upstream_response.headers.get("content-type"),
    )


@app.api_route("/", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])
async def proxy_root(request: Request) -> Response:
    """Proxy root path requests to target_app."""
    return await _forward_request(request, "/")


@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])
async def proxy_catch_all(request: Request, path: str) -> Response:
    """Proxy all remaining requests to target_app."""
    return await _forward_request(request, f"/{path}")

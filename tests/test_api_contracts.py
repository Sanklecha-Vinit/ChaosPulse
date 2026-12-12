"""API contract validation tests through the ChaosPulse proxy."""

from __future__ import annotations

import time

import jsonschema
import pytest
import requests

HEALTH_SCHEMA = {
    "type": "object",
    "required": ["status", "service"],
    "properties": {
        "status": {"type": "string", "const": "ok"},
        "service": {"type": "string"},
    },
    "additionalProperties": True,
}

PRODUCTS_LIST_SCHEMA = {
    "type": "array",
    "minItems": 1,
    "items": {
        "type": "object",
        "required": ["id", "name", "price", "in_stock"],
        "properties": {
            "id": {"type": "integer"},
            "name": {"type": "string", "minLength": 1},
            "price": {"type": "number", "minimum": 0},
            "in_stock": {"type": "boolean"},
            "category": {"type": "string"},
        },
        "additionalProperties": True,
    },
}


def test_health_contract(proxy_url: str) -> None:
    resp = requests.get(f"{proxy_url}/api/health", timeout=5)
    assert resp.status_code == 200
    jsonschema.validate(instance=resp.json(), schema=HEALTH_SCHEMA)


def test_products_normal_contract(proxy_url: str) -> None:
    resp = requests.get(f"{proxy_url}/api/products", timeout=5)
    assert resp.status_code == 200
    assert resp.headers.get("X-Chaos-Fault") == "none"
    jsonschema.validate(instance=resp.json(), schema=PRODUCTS_LIST_SCHEMA)


def test_latency_injection_graceful_handling(proxy_url: str) -> None:
    cfg_resp = requests.post(
        f"{proxy_url}/chaos/config",
        json={"latency_ms": 400, "error_rate": 0.0, "corrupt_schema": False},
        timeout=5,
    )
    assert cfg_resp.status_code == 200

    start = time.perf_counter()
    resp = requests.get(f"{proxy_url}/api/products", timeout=5)
    elapsed = time.perf_counter() - start

    assert resp.status_code == 200
    assert elapsed >= 0.35
    assert "latency:400ms" in resp.headers.get("X-Chaos-Fault", "")
    jsonschema.validate(instance=resp.json(), schema=PRODUCTS_LIST_SCHEMA)


def test_error_rate_injection(proxy_url: str) -> None:
    cfg_resp = requests.post(
        f"{proxy_url}/chaos/config",
        json={"latency_ms": 0, "error_rate": 1.0, "corrupt_schema": False},
        timeout=5,
    )
    assert cfg_resp.status_code == 200

    resp = requests.get(f"{proxy_url}/api/products", timeout=5)
    assert resp.status_code in (503, 429)
    assert resp.headers.get("X-Chaos-Fault", "").startswith("http_")


def test_corrupt_schema_caught_by_contract_validation(proxy_url: str) -> None:
    cfg_resp = requests.post(
        f"{proxy_url}/chaos/config",
        json={"latency_ms": 0, "error_rate": 0.0, "corrupt_schema": True},
        timeout=5,
    )
    assert cfg_resp.status_code == 200

    resp = requests.get(f"{proxy_url}/api/products", timeout=5)
    assert resp.status_code == 200
    assert "corrupt_schema" in resp.headers.get("X-Chaos-Fault", "")

    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=resp.json(), schema=PRODUCTS_LIST_SCHEMA)

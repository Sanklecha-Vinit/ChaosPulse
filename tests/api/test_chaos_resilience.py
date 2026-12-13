"""Proxy fault-injection resilience, schema corruption, and path-scoping tests."""

from __future__ import annotations

import time

import jsonschema
import pytest
import requests

from tests.api.test_contracts import HEALTH_SCHEMA, PRODUCTS_LIST_SCHEMA


def _configure_chaos(proxy_url: str, **rules) -> dict:
    resp = requests.post(f"{proxy_url}/chaos/config", json=rules, timeout=5)
    assert resp.status_code == 200
    return resp.json()


def test_inject_exact_503_at_full_error_rate(proxy_url: str) -> None:
    _configure_chaos(proxy_url, error_rate=1.0, error_status=503)
    resp = requests.get(f"{proxy_url}/api/products", timeout=5)
    assert resp.status_code == 503
    assert resp.headers.get("X-Chaos-Fault") == "http_503"
    assert resp.json()["fault"] == "http_503"


def test_inject_exact_429_at_full_error_rate(proxy_url: str) -> None:
    _configure_chaos(proxy_url, error_rate=1.0, error_status=429)
    resp = requests.get(f"{proxy_url}/api/products", timeout=5)
    assert resp.status_code == 429
    assert resp.headers.get("X-Chaos-Fault") == "http_429"
    assert resp.json()["status_code"] == 429


def test_inject_exact_502_and_500_error_statuses(proxy_url: str) -> None:
    for code in (502, 500):
        _configure_chaos(proxy_url, error_rate=1.0, error_status=code)
        resp = requests.get(f"{proxy_url}/api/products", timeout=5)
        assert resp.status_code == code
        assert resp.headers.get("X-Chaos-Fault") == f"http_{code}"


def test_statistical_error_rate_bounds_at_half(proxy_url: str) -> None:
    _configure_chaos(proxy_url, error_rate=0.5, error_status=503)
    statuses = [
        requests.get(f"{proxy_url}/api/products", timeout=5).status_code for _ in range(20)
    ]
    error_count = sum(1 for s in statuses if s == 503)
    ok_count = sum(1 for s in statuses if s == 200)
    assert error_count + ok_count == 20
    assert 3 <= error_count <= 17


def test_corrupt_schema_drop_field_triggers_validation_error(proxy_url: str) -> None:
    _configure_chaos(proxy_url, corrupt_schema=True, corrupt_mode="drop_field")
    resp = requests.get(f"{proxy_url}/api/products", timeout=5)
    assert resp.status_code == 200
    assert "corrupt_schema:drop_field" in resp.headers.get("X-Chaos-Fault", "")
    payload = resp.json()
    assert all("price" not in item for item in payload)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=payload, schema=PRODUCTS_LIST_SCHEMA)


def test_corrupt_schema_wrong_type_triggers_validation_error(proxy_url: str) -> None:
    _configure_chaos(proxy_url, corrupt_schema=True, corrupt_mode="wrong_type")
    resp = requests.get(f"{proxy_url}/api/products", timeout=5)
    assert resp.status_code == 200
    assert "corrupt_schema:wrong_type" in resp.headers.get("X-Chaos-Fault", "")
    payload = resp.json()
    assert isinstance(payload[0]["price"], str)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(instance=payload, schema=PRODUCTS_LIST_SCHEMA)


def test_latency_injection_adds_accurate_delay(proxy_url: str) -> None:
    _configure_chaos(proxy_url, latency_ms=350, latency_jitter_ms=0)
    start = time.perf_counter()
    resp = requests.get(f"{proxy_url}/api/products", timeout=5)
    elapsed_ms = (time.perf_counter() - start) * 1000.0

    assert resp.status_code == 200
    assert elapsed_ms >= 320.0
    assert "latency:350ms" in resp.headers.get("X-Chaos-Fault", "")
    jsonschema.validate(instance=resp.json(), schema=PRODUCTS_LIST_SCHEMA)


def test_latency_jitter_injection_stays_within_bounds(proxy_url: str) -> None:
    _configure_chaos(proxy_url, latency_ms=250, latency_jitter_ms=100)
    durations_ms = []
    for _ in range(4):
        start = time.perf_counter()
        resp = requests.get(f"{proxy_url}/api/health", timeout=5)
        durations_ms.append((time.perf_counter() - start) * 1000.0)
        assert resp.status_code == 200
        assert "latency:" in resp.headers.get("X-Chaos-Fault", "")
    assert min(durations_ms) >= 120.0


def test_strict_client_timeout_fails_deterministically_under_latency(proxy_url: str) -> None:
    _configure_chaos(proxy_url, latency_ms=800)
    with pytest.raises(requests.exceptions.Timeout):
        requests.get(f"{proxy_url}/api/products", timeout=0.2)


def test_path_scoped_chaos_isolates_cart_from_health(proxy_url: str) -> None:
    _configure_chaos(
        proxy_url,
        error_rate=1.0,
        error_status=503,
        target_path_prefix="/api/cart",
    )

    health_resp = requests.get(f"{proxy_url}/api/health", timeout=5)
    assert health_resp.status_code == 200
    assert health_resp.headers.get("X-Chaos-Fault") == "none"
    jsonschema.validate(instance=health_resp.json(), schema=HEALTH_SCHEMA)

    products_resp = requests.get(f"{proxy_url}/api/products", timeout=5)
    assert products_resp.status_code == 200
    assert products_resp.headers.get("X-Chaos-Fault") == "none"

    checkout_resp = requests.post(
        f"{proxy_url}/api/cart/checkout",
        headers={"Idempotency-Key": "scoped-fault-check"},
        json={"customer_email": "qa@chaospulse.dev", "items": [{"product_id": 1, "quantity": 1}]},
        timeout=5,
    )
    assert checkout_resp.status_code == 503
    assert checkout_resp.headers.get("X-Chaos-Fault") == "http_503"

    # Reset restores checkout cleanly
    reset_resp = requests.post(f"{proxy_url}/chaos/reset", timeout=5)
    assert reset_resp.status_code == 200
    ok_checkout = requests.post(
        f"{proxy_url}/api/cart/checkout",
        headers={"Idempotency-Key": "scoped-fault-check"},
        json={"customer_email": "qa@chaospulse.dev", "items": [{"product_id": 1, "quantity": 1}]},
        timeout=5,
    )
    assert ok_checkout.status_code == 201

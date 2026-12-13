"""Concurrency, idempotency replay safety, and SQLite metrics integrity tests."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor

import httpx
import requests


def test_idempotency_key_replay_returns_identical_order_without_double_decrement(
    proxy_url: str,
) -> None:
    before = requests.get(f"{proxy_url}/api/products/1", timeout=5).json()
    initial_stock = before["stock_qty"]

    payload = {"customer_email": "idem@chaospulse.dev", "items": [{"product_id": 1, "quantity": 3}]}
    headers = {"Idempotency-Key": "replay-safe-001"}

    first = requests.post(f"{proxy_url}/api/cart/checkout", headers=headers, json=payload, timeout=5)
    second = requests.post(f"{proxy_url}/api/cart/checkout", headers=headers, json=payload, timeout=5)

    assert first.status_code == 201
    assert first.headers.get("X-Idempotency-Replayed") == "false"
    assert second.status_code == 201
    assert second.headers.get("X-Idempotency-Replayed") == "true"
    assert first.json() == second.json()

    after = requests.get(f"{proxy_url}/api/products/1", timeout=5).json()
    assert after["stock_qty"] == initial_stock - 3


def test_concurrent_duplicate_idempotency_key_burst_is_safe(proxy_url: str) -> None:
    before = requests.get(f"{proxy_url}/api/products/2", timeout=5).json()
    initial_stock = before["stock_qty"]

    def _submit(_: int):
        return requests.post(
            f"{proxy_url}/api/cart/checkout",
            headers={"Idempotency-Key": "concurrent-dup-key"},
            json={
                "customer_email": "burst@chaospulse.dev",
                "items": [{"product_id": 2, "quantity": 2}],
            },
            timeout=5,
        )

    with ThreadPoolExecutor(max_workers=10) as pool:
        responses = list(pool.map(_submit, range(10)))

    assert all(r.status_code == 201 for r in responses)
    order_ids = {r.json()["order_id"] for r in responses}
    assert len(order_ids) == 1

    after = requests.get(f"{proxy_url}/api/products/2", timeout=5).json()
    assert after["stock_qty"] == initial_stock - 2


def test_concurrent_unique_idempotency_keys_create_distinct_orders(proxy_url: str) -> None:
    before = requests.get(f"{proxy_url}/api/products/3", timeout=5).json()
    initial_stock = before["stock_qty"]

    def _submit(idx: int):
        return requests.post(
            f"{proxy_url}/api/cart/checkout",
            headers={"Idempotency-Key": f"unique-burst-{idx}"},
            json={
                "customer_email": f"user{idx}@chaospulse.dev",
                "items": [{"product_id": 3, "quantity": 1}],
            },
            timeout=5,
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(pool.map(_submit, range(8)))

    assert all(r.status_code == 201 for r in responses)
    order_ids = {r.json()["order_id"] for r in responses}
    assert len(order_ids) == 8

    after = requests.get(f"{proxy_url}/api/products/3", timeout=5).json()
    assert after["stock_qty"] == initial_stock - 8


def test_concurrent_products_burst_records_exact_metrics(proxy_url: str) -> None:
    assert requests.post(f"{proxy_url}/chaos/metrics/reset", timeout=5).status_code == 200

    def _fetch(_: int) -> int:
        return requests.get(f"{proxy_url}/api/products", timeout=5).status_code

    with ThreadPoolExecutor(max_workers=10) as pool:
        statuses = list(pool.map(_fetch, range(20)))

    assert all(s == 200 for s in statuses)
    metrics = requests.get(f"{proxy_url}/chaos/metrics", timeout=5).json()
    assert metrics["total_requests"] == 20
    assert metrics["status_counts"].get("200") == 20
    assert metrics["latency_ms"]["p50"] > 0
    assert metrics["latency_ms"]["p95"] >= metrics["latency_ms"]["p50"]


def test_async_mixed_chaos_burst_metrics_integrity(proxy_url: str) -> None:
    assert requests.post(f"{proxy_url}/chaos/metrics/reset", timeout=5).status_code == 200
    assert (
        requests.post(
            f"{proxy_url}/chaos/config",
            json={"latency_ms": 80, "error_rate": 0.5, "error_status": 503},
            timeout=5,
        ).status_code
        == 200
    )

    async def _run_burst() -> list[int]:
        async with httpx.AsyncClient(timeout=5.0) as client:
            tasks = [client.get(f"{proxy_url}/api/products") for _ in range(15)]
            resps = await asyncio.gather(*tasks)
            return [r.status_code for r in resps]

    statuses = asyncio.run(_run_burst())
    assert len(statuses) == 15
    assert all(s in (200, 503) for s in statuses)

    metrics = requests.get(f"{proxy_url}/chaos/metrics", timeout=5).json()
    assert metrics["total_requests"] == 15
    assert metrics["fault_counts"]["latency"] == 15
    assert metrics["latency_ms"]["p50"] >= 70.0
    assert metrics["latency_ms"]["p95"] >= metrics["latency_ms"]["p50"]


def test_concurrent_stock_exhaustion_prevents_overselling(proxy_url: str) -> None:
    # Product 5 starts with stock_qty=50; two concurrent requests for 30 units cannot both succeed.
    def _buy(idx: int):
        return requests.post(
            f"{proxy_url}/api/cart/checkout",
            headers={"Idempotency-Key": f"oversell-guard-{idx}"},
            json={
                "customer_email": f"buyer{idx}@chaospulse.dev",
                "items": [{"product_id": 5, "quantity": 30}],
            },
            timeout=5,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(_buy, range(2)))

    codes = sorted(r.status_code for r in responses)
    assert codes == [201, 409]

    after = requests.get(f"{proxy_url}/api/products/5", timeout=5).json()
    assert after["stock_qty"] == 20
    assert after["in_stock"] is True

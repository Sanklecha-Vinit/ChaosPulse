"""API schema contract, boundary input, and negative validation tests."""

from __future__ import annotations

import jsonschema
import requests

HEALTH_SCHEMA = {
    "type": "object",
    "required": ["status", "service", "uptime_seconds", "dependencies", "product_count"],
    "properties": {
        "status": {"type": "string", "const": "ok"},
        "service": {"type": "string", "const": "target_app"},
        "uptime_seconds": {"type": "number", "minimum": 0},
        "dependencies": {
            "type": "object",
            "required": ["catalog_store", "inventory_lock"],
            "properties": {
                "catalog_store": {"type": "string", "const": "healthy"},
                "inventory_lock": {"type": "string", "const": "healthy"},
            },
        },
        "product_count": {"type": "integer", "minimum": 1},
    },
}

PRODUCT_ITEM_SCHEMA = {
    "type": "object",
    "required": ["id", "name", "price", "in_stock", "stock_qty", "category", "description"],
    "properties": {
        "id": {"type": "integer", "minimum": 1},
        "name": {"type": "string", "minLength": 1},
        "price": {"type": "number", "minimum": 0},
        "in_stock": {"type": "boolean"},
        "stock_qty": {"type": "integer", "minimum": 0},
        "category": {"type": "string", "minLength": 1},
        "description": {"type": "string"},
    },
}

PRODUCTS_LIST_SCHEMA = {
    "type": "array",
    "items": PRODUCT_ITEM_SCHEMA,
}

ORDER_201_SCHEMA = {
    "type": "object",
    "required": [
        "order_id",
        "status",
        "customer_email",
        "items",
        "total_amount",
        "idempotency_key",
        "created_at",
    ],
    "properties": {
        "order_id": {"type": "string", "pattern": "^ORD-[0-9]{5}$"},
        "status": {"type": "string", "const": "confirmed"},
        "customer_email": {"type": "string", "minLength": 3},
        "total_amount": {"type": "number", "minimum": 0},
        "idempotency_key": {"type": "string", "minLength": 1},
        "created_at": {"type": "string", "minLength": 10},
        "items": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "required": ["product_id", "name", "quantity", "unit_price", "subtotal"],
                "properties": {
                    "product_id": {"type": "integer", "minimum": 1},
                    "name": {"type": "string", "minLength": 1},
                    "quantity": {"type": "integer", "minimum": 1},
                    "unit_price": {"type": "number", "minimum": 0},
                    "subtotal": {"type": "number", "minimum": 0},
                },
            },
        },
    },
}

ERROR_DETAIL_SCHEMA = {
    "type": "object",
    "required": ["detail"],
}


def test_health_contract_and_uptime(proxy_url: str) -> None:
    resp = requests.get(f"{proxy_url}/api/health", timeout=5)
    assert resp.status_code == 200
    assert "application/json" in resp.headers.get("Content-Type", "")
    assert "X-Chaos-Latency-Ms" in resp.headers
    jsonschema.validate(instance=resp.json(), schema=HEALTH_SCHEMA)


def test_products_list_contract_and_headers(proxy_url: str) -> None:
    resp = requests.get(f"{proxy_url}/api/products", timeout=5)
    assert resp.status_code == 200
    assert resp.headers.get("X-Chaos-Fault") == "none"
    assert int(resp.headers.get("X-Total-Count", "0")) >= 8
    payload = resp.json()
    assert len(payload) >= 8
    jsonschema.validate(instance=payload, schema=PRODUCTS_LIST_SCHEMA)


def test_products_category_and_max_price_filtering(proxy_url: str) -> None:
    resp = requests.get(
        f"{proxy_url}/api/products",
        params={"category": "Observability", "max_price": 200},
        timeout=5,
    )
    assert resp.status_code == 200
    items = resp.json()
    jsonschema.validate(instance=items, schema=PRODUCTS_LIST_SCHEMA)
    assert len(items) == 1
    assert items[0]["name"] == "Chaos Pulse Monitor"
    assert items[0]["price"] <= 200


def test_products_pagination_limit_and_offset(proxy_url: str) -> None:
    page1 = requests.get(f"{proxy_url}/api/products", params={"limit": 3, "offset": 0}, timeout=5)
    page2 = requests.get(f"{proxy_url}/api/products", params={"limit": 3, "offset": 3}, timeout=5)
    assert page1.status_code == 200
    assert page2.status_code == 200
    assert int(page1.headers["X-Total-Count"]) == 8
    ids1 = {item["id"] for item in page1.json()}
    ids2 = {item["id"] for item in page2.json()}
    assert len(ids1) == 3
    assert len(ids2) == 3
    assert ids1.isdisjoint(ids2)


def test_product_detail_200_and_404_contracts(proxy_url: str) -> None:
    ok_resp = requests.get(f"{proxy_url}/api/products/1", timeout=5)
    assert ok_resp.status_code == 200
    jsonschema.validate(instance=ok_resp.json(), schema=PRODUCT_ITEM_SCHEMA)
    assert ok_resp.json()["id"] == 1

    missing_resp = requests.get(f"{proxy_url}/api/products/999999", timeout=5)
    assert missing_resp.status_code == 404
    jsonschema.validate(instance=missing_resp.json(), schema=ERROR_DETAIL_SCHEMA)

    bad_id_resp = requests.get(f"{proxy_url}/api/products/not-an-int", timeout=5)
    assert bad_id_resp.status_code == 422
    jsonschema.validate(instance=bad_id_resp.json(), schema=ERROR_DETAIL_SCHEMA)


def test_checkout_success_201_contract(proxy_url: str) -> None:
    resp = requests.post(
        f"{proxy_url}/api/cart/checkout",
        headers={"Idempotency-Key": "contract-checkout-201"},
        json={
            "customer_email": "qa@chaospulse.dev",
            "items": [{"product_id": 1, "quantity": 2}, {"product_id": 3, "quantity": 1}],
        },
        timeout=5,
    )
    assert resp.status_code == 201
    assert resp.headers.get("X-Idempotency-Replayed") == "false"
    body = resp.json()
    jsonschema.validate(instance=body, schema=ORDER_201_SCHEMA)
    assert body["total_amount"] == round(149.99 * 2 + 89.00, 2)


def test_checkout_missing_idempotency_key_returns_400(proxy_url: str) -> None:
    resp = requests.post(
        f"{proxy_url}/api/cart/checkout",
        json={"customer_email": "qa@chaospulse.dev", "items": [{"product_id": 1, "quantity": 1}]},
        timeout=5,
    )
    assert resp.status_code == 400
    jsonschema.validate(instance=resp.json(), schema=ERROR_DETAIL_SCHEMA)
    assert "Idempotency-Key" in resp.json()["detail"]


def test_checkout_out_of_stock_returns_409(proxy_url: str) -> None:
    # Product 4 ("Contract Validator Pro") starts with stock_qty=0 / in_stock=False
    resp = requests.post(
        f"{proxy_url}/api/cart/checkout",
        headers={"Idempotency-Key": "contract-oos-409"},
        json={"customer_email": "qa@chaospulse.dev", "items": [{"product_id": 4, "quantity": 1}]},
        timeout=5,
    )
    assert resp.status_code == 409
    jsonschema.validate(instance=resp.json(), schema=ERROR_DETAIL_SCHEMA)
    assert "Insufficient stock" in resp.json()["detail"]


def test_products_boundary_and_injection_strings(proxy_url: str) -> None:
    for probe in ("   ", "' OR 1=1 --", "<script>alert(1)</script>"):
        resp = requests.get(f"{proxy_url}/api/products", params={"q": probe}, timeout=5)
        assert resp.status_code == 200
        jsonschema.validate(instance=resp.json(), schema=PRODUCTS_LIST_SCHEMA)

    # Out-of-bounds pagination offset must return empty list cleanly rather than 500
    oob = requests.get(f"{proxy_url}/api/products", params={"offset": 1000, "limit": 10}, timeout=5)
    assert oob.status_code == 200
    assert oob.json() == []


def test_products_negative_max_price_and_invalid_pagination_return_422(proxy_url: str) -> None:
    neg_price = requests.get(f"{proxy_url}/api/products", params={"max_price": -5}, timeout=5)
    assert neg_price.status_code == 422
    jsonschema.validate(instance=neg_price.json(), schema=ERROR_DETAIL_SCHEMA)

    bad_limit = requests.get(f"{proxy_url}/api/products", params={"limit": 0}, timeout=5)
    assert bad_limit.status_code == 422

    bad_offset = requests.get(f"{proxy_url}/api/products", params={"offset": -1}, timeout=5)
    assert bad_offset.status_code == 422


def test_checkout_malformed_json_and_invalid_payload_return_422(proxy_url: str) -> None:
    malformed = requests.post(
        f"{proxy_url}/api/cart/checkout",
        headers={"Idempotency-Key": "malformed-json", "Content-Type": "application/json"},
        data="{not-valid-json",
        timeout=5,
    )
    assert malformed.status_code == 422

    empty_items = requests.post(
        f"{proxy_url}/api/cart/checkout",
        headers={"Idempotency-Key": "empty-items"},
        json={"customer_email": "not-an-email", "items": []},
        timeout=5,
    )
    assert empty_items.status_code == 422
    jsonschema.validate(instance=empty_items.json(), schema=ERROR_DETAIL_SCHEMA)

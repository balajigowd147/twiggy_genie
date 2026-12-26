"""Tests for Twiggy Genie MCP server, dietary rules, and authentication over HTTP."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from backend.api import app

client = TestClient(app)


def test_mcp_authentication():
    # No token should return 401
    res = client.post("/mcp", json={"method": "tools/list", "id": 1})
    assert res.status_code == 401

    # Bad token should return 401
    res = client.post("/mcp", json={"method": "tools/list", "id": 1}, headers={"Authorization": "Bearer bad-token"})
    assert res.status_code == 401


def test_mcp_dietary_rules():
    # Create an eggetarian user
    res = client.post("/api/eval/token", json={"diet": "eggetarian", "city": "Bengaluru"})
    token = res.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    # Try to add a non-veg item (D0014 is Chettinad Chicken, nonveg) to cart as eggetarian
    res = client.post("/mcp", json={
        "method": "tools/call",
        "params": {
            "name": "add_to_cart",
            "arguments": {"restaurant_id": "R001", "dish_id": "D0014", "quantity": 1}
        },
        "id": 2
    }, headers=headers)
    assert res.status_code == 200
    res_json = res.json()
    assert res_json["result"]["isError"] is True
    assert "Dietary violation" in res_json["result"]["content"][0]["text"]


def test_mcp_unknown_diet():
    # Create user with unknown diet
    res = client.post("/api/eval/token", json={"diet": "unknown_keto_diet", "city": "Bengaluru"})
    token = res.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    res = client.post("/mcp", json={
        "method": "tools/call",
        "params": {
            "name": "add_to_cart",
            "arguments": {"restaurant_id": "R001", "dish_id": "D0001", "quantity": 1}
        },
        "id": 3
    }, headers=headers)
    assert res.status_code == 200
    assert "Unknown or unsupported diet" in res.json()["result"]["content"][0]["text"]


def test_mcp_allergen_block():
    # Create user with dairy allergen
    res = client.post("/api/eval/token", json={"diet": "veg", "allergens": ["dairy"], "city": "Bengaluru"})
    token = res.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    # R001 D0001 is "Paneer Butter Masala" which contains dairy
    res = client.post("/mcp", json={
        "method": "tools/call",
        "params": {
            "name": "add_to_cart",
            "arguments": {"restaurant_id": "R001", "dish_id": "D0001", "quantity": 1}
        },
        "id": 4
    }, headers=headers)
    assert res.status_code == 200
    assert "Allergen conflict" in res.json()["result"]["content"][0]["text"]

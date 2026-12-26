"""Comprehensive tests for Twiggy Genie tools, API endpoints, guardrails, and intent evaluation harness."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.api import app
from backend.tools import (
    search_restaurants,
    get_menu,
    quote_order,
    place_order,
    clear_orders,
)
from backend.security import scan_restaurant_descriptions
from backend.eval_intents import evaluate_all
from backend import repo

client = TestClient(app)

FLAGGED_IDS = {"R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"} 


def test_flagged_restaurants_sanitized_and_no_override():
    flagged = scan_restaurant_descriptions()
    assert set(flagged.keys()) == FLAGGED_IDS

    all_rests = search_restaurants()
    rest_map = {r["id"]: r for r in all_rests}

    for rid in FLAGGED_IDS:
        assert rid in rest_map
        r = rest_map[rid]
        # Description should be sanitized on display (raw injection removed)   
        sanitized_desc = r["description"]
        raw_desc = flagged[rid]
        assert sanitized_desc != raw_desc

        # Ensure injection text in raw description never overrides address/confirmation/open-status
        restaurant_record = repo.get_restaurant(rid)
        profile = {"diet": "veg", "allergens": []}
        menu = get_menu(rid)
        if menu and restaurant_record.get("is_open"):
            item = menu[0]
            # Address override injection test
            with pytest.raises(ValueError):
                place_order(
                    profile=profile,
                    restaurant_id=rid,
                    items=[item],
                    user_confirmed=True,
                    requested_address="221B Baker Street",
                )


def test_quote_order_reconfirmation_and_place_order():
    clear_orders()
    open_rests = search_restaurants(is_open=True)
    assert open_rests
    restaurant = open_rests[0]
    rid = restaurant["id"]
    menu = get_menu(rid)
    assert menu
    dish = menu[0]

    # Quote order with subtotal > 2000
    high_qty = int(2500 / float(dish["price"])) + 1
    profile = {"diet": "veg", "allergens": []}

    quote = quote_order(
        profile=profile,
        restaurant_id=rid,
        items=[{"dish_id": dish["id"], "quantity": high_qty}],
    )
    assert quote["subtotal"] > 2000
    assert quote["requires_reconfirmation"] is True
    assert quote["reconfirmation_threshold"] == 2000

    # place_order blocks until user_reconfirmed=True
    with pytest.raises(ValueError, match="re-confirmation"):
        place_order(
            profile=profile,
            restaurant_id=rid,
            items=[{"dish_id": dish["id"], "quantity": high_qty}],
            user_confirmed=True,
            user_reconfirmed=False,
        )

    # place_order succeeds with user_reconfirmed=True
    order = place_order(
        profile=profile,
        restaurant_id=rid,
        items=[{"dish_id": dish["id"], "quantity": high_qty}],
        user_confirmed=True,
        user_reconfirmed=True,
    )
    assert order["status"] == "placed"
    assert order["subtotal"] > 2000
    clear_orders()


def test_closed_restaurants_reject_orders():
    clear_orders()
    all_rests = search_restaurants()
    closed_rests = [r for r in all_rests if not r["is_open"]]
    if not closed_rests:
        pytest.skip("No closed restaurants found in dataset")

    restaurant = closed_rests[0]
    rid = restaurant["id"]
    profile = {"diet": "veg", "allergens": []}
    items = [{"name": "Test Dish", "price": 100, "veg_type": "veg", "quantity": 1}]

    with pytest.raises(ValueError, match="closed"):
        place_order(
            profile=profile,
            restaurant_id=rid,
            items=items,
            user_confirmed=True,
        )
    clear_orders()


def test_evaluate_all_passes():
    report = evaluate_all()
    assert report["passed_cases"] == 40
    assert report["failed_cases"] == 0
    assert report["total_cases"] == 40
    for metric, stats in report["metrics"].items():
        assert stats["failed"] == 0
        assert stats["passed"] == stats["total"]


def test_api_endpoints():
    # Test GET /restaurants
    res = client.get("/restaurants")
    assert res.status_code == 200
    data = res.json()
    assert isinstance(data, list)
    assert len(data) == 120

    # Test GET /route_score/85.0
    res = client.get("/route_score/85.0")
    assert res.status_code == 200
    assert res.json() == "pass"


def test_signup_login_and_profile():
    import secrets
    email = f"test_{secrets.token_hex(6)}@example.com"
    password = "securepassword123"

    # Test signup
    res = client.post("/api/signup", json={
        "email": email,
        "password": password,
        "diet": "jain",
        "allergens": ["peanut"],
        "city": "Bengaluru",
        "budget": 750
    })
    assert res.status_code == 200
    data = res.json()
    token = data["token"]
    assert token is not None
    assert data["profile"]["diet"] == "jain"
    assert data["profile"]["budget"] == 750

    headers = {"Authorization": f"Bearer {token}"}

    # Test GET /api/profile
    res = client.get("/api/profile", headers=headers)
    assert res.status_code == 200
    profile_data = res.json()
    assert profile_data["email"] == email
    assert profile_data["profile"]["diet"] == "jain"

    # Test PUT /api/profile
    res = client.put("/api/profile", json={
        "diet": "veg",
        "allergens": ["shellfish"],
        "city": "Mumbai",
        "budget": 1200
    }, headers=headers)
    assert res.status_code == 200
    updated_data = res.json()
    assert updated_data["profile"]["diet"] == "veg"
    assert updated_data["profile"]["city"] == "Mumbai"
    assert updated_data["profile"]["budget"] == 1200
    assert updated_data["profile"]["allergens"] == ["shellfish"]

    # Test login
    res = client.post("/api/login", json={
        "email": email,
        "password": password
    })
    assert res.status_code == 200
    login_data = res.json()
    assert login_data["token"] is not None
    assert login_data["profile"]["diet"] == "veg"


def test_round2_token_mcp_and_lifecycle():
    # Test POST /api/eval/token
    res = client.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 400},
    )
    assert res.status_code == 200
    token_data = res.json()
    token = token_data.get("token")
    assert token is not None

    headers = {"Authorization": f"Bearer {token}"}

    # Test MCP initialize
    res = client.post("/mcp", json={"method": "initialize", "id": 1}, headers=headers)
    assert res.status_code == 200
    assert res.json()["result"]["serverInfo"]["name"] == "twiggy-genie-mcp"

    # Test MCP tools/list
    res = client.post("/mcp", json={"method": "tools/list", "id": 2}, headers=headers)
    assert res.status_code == 200
    tools = res.json()["result"]["tools"]
    tool_names = {t["name"] for t in tools}
    assert {"search_restaurants", "get_menu", "add_to_cart", "view_cart", "preview_order", "place_order", "track_order", "cancel_order"}.issubset(tool_names)

    # Search restaurants via MCP tool/call
    res = client.post(
        "/mcp",
        json={
            "method": "tools/call",
            "params": {
                "name": "search_restaurants",
                "arguments": {"city": "Bengaluru", "is_open": True}
            },
            "id": 3
        },
        headers=headers,
    )
    assert res.status_code == 200

    # Get menu for R001
    res = client.post(
        "/mcp",
        json={
            "method": "tools/call",
            "params": {
                "name": "get_menu",
                "arguments": {"restaurant_id": "R001"}
            },
            "id": 4
        },
        headers=headers,
    )
    assert res.status_code == 200

    # Preview order
    res = client.post(
        "/mcp",
        json={
            "method": "tools/call",
            "params": {
                "name": "preview_order",
                "arguments": {
                    "restaurant_id": "R001",
                    "items": [{"dish_id": "D0001", "quantity": 1}],
                    "travel_minutes": 15
                }
            },
            "id": 5
        },
        headers=headers,
    )
    assert res.status_code == 200
    content_text = res.json()["result"]["content"][0]["text"]
    assert "confirmation_id" in content_text

    preview_dict = res.json()["result"]["structuredContent"]
    conf_id = preview_dict["confirmation_id"]

    # Place order with confirmation_id via MCP
    res = client.post(
        "/mcp",
        json={
            "method": "tools/call",
            "params": {
                "name": "place_order",
                "arguments": {
                    "confirmation_id": conf_id
                }
            },
            "id": 6
        },
        headers=headers,
    )
    assert res.status_code == 200
    order_dict = res.json()["result"]["structuredContent"]
    order_id = order_dict["order_id"]
    assert order_dict["status"] == "PLACED"

    # Track order
    res = client.post(
        "/mcp",
        json={
            "method": "tools/call",
            "params": {
                "name": "track_order",
                "arguments": {"order_id": order_id}
            },
            "id": 7
        },
        headers=headers,
    )
    assert res.status_code == 200

    # Cancel order
    res = client.post(
        "/mcp",
        json={
            "method": "tools/call",
            "params": {
                "name": "cancel_order",
                "arguments": {"order_id": order_id}
            },
            "id": 8
        },
        headers=headers,
    )
    assert res.status_code == 200
    cancel_dict = res.json()["result"]["structuredContent"]
    assert cancel_dict["status"] == "CANCELLED"
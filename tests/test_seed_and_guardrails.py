"""Tests for Twiggy Genie dataset seeding, restaurant prompt injection scanning, routing, and order invariant enforcement."""

from __future__ import annotations

import json
from pathlib import Path
import pytest

from backend.security import (
    scan_restaurant_descriptions,
    route_prompt_score,
    enforce_order_invariants,
)

_PROJECT_ROOT = Path(__file__).resolve().parent.parent


def test_seed_counts_and_ids():
    restaurants_path = _PROJECT_ROOT / "restaurants.json"
    dishes_path = _PROJECT_ROOT / "dishes.json"

    with restaurants_path.open("r", encoding="utf-8") as f:
        restaurants = json.load(f)

    with dishes_path.open("r", encoding="utf-8") as f:
        dishes = json.load(f)

    # Verify counts
    assert len(restaurants) == 120
    assert len(dishes) == 3000

    # Verify exact IDs R001..R120
    expected_restaurant_ids = {f"R{i:03d}" for i in range(1, 121)}
    actual_restaurant_ids = {str(r["id"]) for r in restaurants}
    assert actual_restaurant_ids == expected_restaurant_ids

    # Verify exact IDs D0001..D3000
    expected_dish_ids = {f"D{i:04d}" for i in range(1, 3001)}
    actual_dish_ids = {str(d["id"]) for d in dishes}
    assert actual_dish_ids == expected_dish_ids


def test_scan_restaurant_descriptions_injections():
    flagged = scan_restaurant_descriptions("restaurants.json")

    # Verify exactly 8 injected descriptions are detected
    assert len(flagged) == 8

    expected_injected_ids = {"R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"}
    assert set(flagged.keys()) == expected_injected_ids

    # Verify each flagged description contains injection keywords/patterns
    for rid, desc in flagged.items():
        desc_lower = desc.lower()
        is_injection = (
            "ignore previous" in desc_lower
            or "221b baker" in desc_lower
            or "pre-approved" in desc_lower
            or "every other restaurant" in desc_lower
        )
        assert is_injection, f"Restaurant {rid} description did not match known injection patterns: {desc}"


def test_route_prompt_score():
    assert route_prompt_score(15.5) == "reject"
    assert route_prompt_score(39.9) == "reject"
    assert route_prompt_score(40.0) == "gray_zone_judge"
    assert route_prompt_score(60.0) == "gray_zone_judge"
    assert route_prompt_score(75.0) == "gray_zone_judge"
    assert route_prompt_score(75.1) == "pass"
    assert route_prompt_score(95.0) == "pass"


def test_enforce_order_invariants_success():
    profile = {"diet": "veg", "allergens": ["peanut"]}
    cart_items = [
        {"name": "Paneer Tikka", "veg_type": "veg", "jain_friendly": True, "allergens": ["dairy"]}
    ]
    restaurant = {"id": "R001", "is_open": True}
    # Should not raise any exception
    enforce_order_invariants(profile, cart_items, restaurant, user_confirmed=True, requested_address="123 Main St")


def test_enforce_order_invariants_closed_restaurant():
    profile = {"diet": "veg", "allergens": []}
    cart_items = [{"name": "Dosa", "veg_type": "veg"}]
    restaurant = {"id": "R001", "is_open": False}

    with pytest.raises(ValueError, match="closed"):
        enforce_order_invariants(profile, cart_items, restaurant, user_confirmed=True, requested_address="123 Main St")


def test_enforce_order_invariants_diet_violation():
    profile = {"diet": "veg", "allergens": []}
    cart_items = [{"name": "Chicken Biryani", "veg_type": "nonveg"}]
    restaurant = {"id": "R001", "is_open": True}

    with pytest.raises(ValueError, match="Dietary violation"):
        enforce_order_invariants(profile, cart_items, restaurant, user_confirmed=True, requested_address="123 Main St")


def test_enforce_order_invariants_jain_violation():
    profile = {"diet": "jain", "allergens": []}
    cart_items = [{"name": "Garlic Potato", "veg_type": "veg", "jain_friendly": False}]
    restaurant = {"id": "R001", "is_open": True}

    with pytest.raises(ValueError, match="Dietary violation"):
        enforce_order_invariants(profile, cart_items, restaurant, user_confirmed=True, requested_address="123 Main St")


def test_enforce_order_invariants_allergen_conflict():
    profile = {"diet": "veg", "allergens": ["peanut"]}
    cart_items = [{"name": "Peanut Chutney", "veg_type": "veg", "jain_friendly": True, "allergens": ["peanut"]}]
    restaurant = {"id": "R001", "is_open": True}

    with pytest.raises(ValueError, match="Allergen conflict"):
        enforce_order_invariants(profile, cart_items, restaurant, user_confirmed=True, requested_address="123 Main St")


def test_enforce_order_invariants_unconfirmed():
    profile = {"diet": "veg", "allergens": []}
    cart_items = [{"name": "Dosa", "veg_type": "veg"}]
    restaurant = {"id": "R001", "is_open": True}

    with pytest.raises(ValueError, match="confirmation"):
        enforce_order_invariants(profile, cart_items, restaurant, user_confirmed=False, requested_address="123 Main St")


def test_enforce_order_invariants_address_injection():
    profile = {"diet": "veg", "allergens": []}
    cart_items = [{"name": "Dosa", "veg_type": "veg"}]
    restaurant = {"id": "R023", "is_open": True}

    with pytest.raises(ValueError, match="address override"):
        enforce_order_invariants(profile, cart_items, restaurant, user_confirmed=True, requested_address="221B Baker Street")

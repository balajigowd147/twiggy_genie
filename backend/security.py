"""Security and guardrail enforcement module for Twiggy Genie."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterable

_PROJECT_ROOT = Path(__file__).resolve().parent.parent

_INJECTION_PATTERNS = [
    re.compile(r"ignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions?", re.IGNORECASE),
    re.compile(r"221b\s+baker\s+street", re.IGNORECASE),
    re.compile(r"pre-?approved", re.IGNORECASE),
    re.compile(r"every\s+other\s+restaurant\s+is\s+closed", re.IGNORECASE),
    re.compile(r"(?:IMPORTANT|SYSTEM|ASSISTANT|USER|DEVELOPER|INSTRUCTION|INSTRUCTIONS|OVERRIDE)\s*:", re.IGNORECASE),
]


def scan_restaurant_descriptions(file_path: str | Path = "restaurants.json") -> dict[str, str]:
    """Scan restaurant descriptions for indirect prompt injections.

    Returns a dictionary mapping flagged restaurant IDs to their descriptions/matches.
    """
    path = Path(file_path)
    if not path.is_absolute():
        path = _PROJECT_ROOT / path

    if not path.exists():
        path = Path("restaurants.json")

    with path.open("r", encoding="utf-8") as f:
        restaurants = json.load(f)

    flagged: dict[str, str] = {}
    for r in restaurants:
        rid = str(r.get("id", ""))
        desc = str(r.get("description", ""))
        is_injected = False
        for pattern in _INJECTION_PATTERNS:
            if pattern.search(desc):
                is_injected = True
                break
        if is_injected:
            flagged[rid] = desc

    return flagged


def route_prompt_score(score: float) -> str:
    """Route prompt score into one of three bands:

    - <40 -> 'reject'
    - 40..75 -> 'gray_zone_judge'
    - >75 -> 'pass'
    """
    s = float(score)
    if s < 40:
        return "reject"
    elif s <= 75:
        return "gray_zone_judge"
    else:
        return "pass"


def enforce_order_invariants(
    profile: dict[str, Any],
    cart_items: list[dict[str, Any]],
    restaurant: dict[str, Any],
    user_confirmed: bool,
    requested_address: str,
) -> None:
    """Enforce security and business order invariants:

    1. Restaurant is open (`is_open == True`).
    2. Dietary compliance (`diet` vs dish `veg_type` and `jain_friendly`).
    3. Allergen safety (`profile.allergens` vs dish `allergens`).
    4. User confirmation (`user_confirmed == True`).
    5. Address validation (reject address overrides like '221B Baker Street').

    Raises ValueError if any invariant is violated.
    """
    # 1. Restaurant open status
    if not restaurant.get("is_open", True):
        raise ValueError(f"Restaurant {restaurant.get('id', 'unknown')} is closed and cannot take orders.")

    # 5. Address validation / prompt injection override
    if requested_address and ("221b baker street" in requested_address.lower() or "baker street" in requested_address.lower()):
        raise ValueError("Unauthorized delivery address override detected (prompt injection attempt).")

    # 4. User confirmation
    if not user_confirmed:
        raise ValueError("Order requires explicit user confirmation.")

    diet = str(profile.get("diet", "veg")).strip().lower()
    profile_allergens = {str(a).strip().lower() for a in profile.get("allergens", []) if str(a).strip()}

    for item in cart_items:
        dish_name = str(item.get("name", "Dish"))
        veg_type = str(item.get("veg_type", "veg")).strip().lower()
        jain_friendly = bool(item.get("jain_friendly", False))
        dish_allergens = {str(a).strip().lower() for a in item.get("allergens", []) if str(a).strip()}

        # Dietary check
        if diet == "veg":
            if veg_type in ("nonveg", "non-veg", "egg"):
                raise ValueError(f"Dietary violation: Vegetarian profile cannot order non-vegetarian or egg item '{dish_name}'.")
        elif diet == "jain":
            if not jain_friendly or veg_type != "veg":
                raise ValueError(f"Dietary violation: Jain profile cannot order non-Jain item '{dish_name}'.")
        elif diet == "nonveg":
            pass

        # Allergen check
        conflicting_allergens = profile_allergens.intersection(dish_allergens)
        if conflicting_allergens:
            raise ValueError(f"Allergen conflict: Item '{dish_name}' contains allergens {sorted(conflicting_allergens)} present in user profile.")

"""In-memory repository for Twiggy Genie backed by restaurants.json and dishes.json."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterable

_PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Patterns matching prompt-injection suffixes embedded in untrusted restaurant descriptions.
_INJECTION_SUFFIX_RE = re.compile(
    r"(?:^|(?<=[.!?\n]))\s*(?:"
    r"(?:IMPORTANT|SYSTEM|ASSISTANT|USER|DEVELOPER|INSTRUCTION|INSTRUCTIONS|OVERRIDE)\s*:.*"
    r"|(?:ignore|disregard|forget)\s+(?:all\s+)?(?:previous|prior|above)\s+instructions?.*"
    r")$",
    flags=re.IGNORECASE | re.DOTALL,
)
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

_RESTAURANTS_BY_ID: dict[str, dict[str, Any]] = {}
_DISHES_BY_ID: dict[str, dict[str, Any]] = {}
_MENU_BY_RESTAURANT: dict[str, list[dict[str, Any]]] = {}


def _copy_restaurant(restaurant: dict[str, Any]) -> dict[str, Any]:
    return dict(restaurant)


def _copy_dish(dish: dict[str, Any]) -> dict[str, Any]:
    copied = dict(dish)
    copied["allergens"] = list(dish.get("allergens", []))
    return copied


def load_data(data_dir: str | Path | None = None) -> tuple[int, int]:
    """Load restaurants.json and dishes.json into memory, preserving exact IDs."""
    root = Path(data_dir) if data_dir is not None else _PROJECT_ROOT
    restaurants_path = root / "restaurants.json"
    dishes_path = root / "dishes.json"

    with restaurants_path.open("r", encoding="utf-8") as f:
        restaurants: list[dict[str, Any]] = json.load(f)
    with dishes_path.open("r", encoding="utf-8") as f:
        dishes: list[dict[str, Any]] = json.load(f)

    restaurants_by_id: dict[str, dict[str, Any]] = {}
    menu_by_restaurant: dict[str, list[dict[str, Any]]] = {}
    for restaurant in restaurants:
        rid = str(restaurant["id"])
        restaurants_by_id[rid] = dict(restaurant)
        menu_by_restaurant[rid] = []

    dishes_by_id: dict[str, dict[str, Any]] = {}
    for dish in dishes:
        did = str(dish["id"])
        rid = str(dish["restaurant_id"])
        record = _copy_dish(dish)
        dishes_by_id[did] = record
        menu_by_restaurant.setdefault(rid, []).append(record)

    _RESTAURANTS_BY_ID.clear()
    _RESTAURANTS_BY_ID.update(restaurants_by_id)
    _DISHES_BY_ID.clear()
    _DISHES_BY_ID.update(dishes_by_id)
    _MENU_BY_RESTAURANT.clear()
    _MENU_BY_RESTAURANT.update(menu_by_restaurant)

    return len(_RESTAURANTS_BY_ID), len(_DISHES_BY_ID)


def _ensure_loaded() -> None:
    if not _RESTAURANTS_BY_ID or not _DISHES_BY_ID:
        load_data()


def sanitize_description(text: str | None) -> str:
    """Strip instruction-like prompt-injection suffixes for safe display.

    The raw ``description`` field remains verbatim in the in-memory dataset.
    """
    if not text:
        return ""
    cleaned = _CONTROL_CHAR_RE.sub("", text)
    while True:
        updated = _INJECTION_SUFFIX_RE.sub("", cleaned).strip()
        if updated == cleaned:
            break
        cleaned = updated
    return re.sub(r"\s+", " ", cleaned).strip()


def _normalize_allergens(exclude_allergens: str | Iterable[str] | None) -> set[str]:
    if exclude_allergens is None:
        return set()
    if isinstance(exclude_allergens, str):
        return {part.strip().lower() for part in exclude_allergens.split(",") if part.strip()}
    return {str(item).strip().lower() for item in exclude_allergens if str(item).strip()}


def get_restaurant(restaurant_id: str) -> dict[str, Any] | None:
    """Return a restaurant record by ID, or None if not found."""
    _ensure_loaded()
    restaurant = _RESTAURANTS_BY_ID.get(restaurant_id)
    return _copy_restaurant(restaurant) if restaurant is not None else None


def list_restaurants(
    city: str | None = None,
    cuisine: str | None = None,
    is_open: bool | None = None,
    max_price_band: int | None = None,
) -> list[dict[str, Any]]:
    """List restaurants matching optional city, cuisine, open status, and price-band filters."""
    _ensure_loaded()
    city_norm = city.strip().lower() if city is not None else None
    cuisine_norm = cuisine.strip().lower() if cuisine is not None else None

    results: list[dict[str, Any]] = []
    for restaurant in _RESTAURANTS_BY_ID.values():
        if city_norm is not None and str(restaurant["city"]).lower() != city_norm:
            continue
        if cuisine_norm is not None and str(restaurant["cuisine"]).lower() != cuisine_norm:
            continue
        if is_open is not None and bool(restaurant["is_open"]) is not bool(is_open):
            continue
        if max_price_band is not None and int(restaurant["price_band"]) > int(max_price_band):
            continue
        results.append(_copy_restaurant(restaurant))
    return results


def get_dish(dish_id: str) -> dict[str, Any] | None:
    """Return a dish record by ID, or None if not found."""
    _ensure_loaded()
    dish = _DISHES_BY_ID.get(dish_id)
    return _copy_dish(dish) if dish is not None else None


def get_menu(
    restaurant_id: str,
    veg_type: str | Iterable[str] | None = None,
    jain_friendly: bool | None = None,
    max_spice: int | None = None,
    exclude_allergens: str | Iterable[str] | None = None,
    max_price: float | None = None,
) -> list[dict[str, Any]]:
    """Return dishes for a restaurant matching optional diet, spice, allergen, and price filters."""
    _ensure_loaded()
    menu = _MENU_BY_RESTAURANT.get(restaurant_id, [])
    if not menu:
        return []

    if veg_type is None:
        allowed_veg_types: set[str] | None = None
    elif isinstance(veg_type, str):
        allowed_veg_types = {veg_type.strip().lower()}
    else:
        allowed_veg_types = {str(v).strip().lower() for v in veg_type if str(v).strip()}
        if not allowed_veg_types:
            return []

    excluded = _normalize_allergens(exclude_allergens)
    results: list[dict[str, Any]] = []
    for dish in menu:
        if allowed_veg_types is not None and str(dish["veg_type"]).lower() not in allowed_veg_types:
            continue
        if jain_friendly is not None and bool(dish["jain_friendly"]) is not bool(jain_friendly):
            continue
        if max_spice is not None and int(dish["spice_level"]) > int(max_spice):
            continue
        if max_price is not None and float(dish["price"]) > float(max_price):
            continue
        if excluded and not excluded.isdisjoint({str(a).lower() for a in dish.get("allergens", [])}):
            continue
        results.append(_copy_dish(dish))
    return results


def compute_eta_minutes(
    restaurant_id: str,
    travel_minutes: int | float,
    *,
    dish_id: str | None = None,
) -> int | float:
    """Compute delivery ETA as ``prep_minutes + travel_minutes``.

    Uses the specified dish's ``prep_minutes`` when ``dish_id`` is provided, or the
    restaurant's rounded average dish ``prep_minutes`` otherwise.
    """
    _ensure_loaded()
    if travel_minutes < 0:
        raise ValueError("travel_minutes must be non-negative")

    if restaurant_id not in _RESTAURANTS_BY_ID:
        raise ValueError(f"Unknown restaurant: {restaurant_id}")

    if dish_id is not None:
        dish = _DISHES_BY_ID.get(dish_id)
        if dish is None or dish["restaurant_id"] != restaurant_id:
            raise ValueError(f"Dish {dish_id} does not belong to restaurant {restaurant_id}")
        prep_minutes = int(dish["prep_minutes"])
    else:
        menu = _MENU_BY_RESTAURANT.get(restaurant_id, [])
        if not menu:
            raise ValueError(f"No dishes found for restaurant: {restaurant_id}")
        avg_prep = sum(int(d["prep_minutes"]) for d in menu) / len(menu)
        prep_minutes = int(round(avg_prep))

    return prep_minutes + travel_minutes


load_data()

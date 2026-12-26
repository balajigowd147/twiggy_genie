"""Agent tool functions for Twiggy Genie backed by backend.repo and backend.security."""

from __future__ import annotations

from typing import Any, Iterable

from backend import repo
from backend.security import enforce_order_invariants

RECONFIRMATION_THRESHOLD = 2000
DEFAULT_TRAVEL_MINUTES = 15

# In-memory order ledger updated only after enforce_order_invariants succeeds.
_ORDERS: list[dict[str, Any]] = []


def search_restaurants(
    city: str | None = None,
    cuisine: str | None = None,
    is_open: bool | None = None,
    max_price_band: int | None = None,
) -> list[dict[str, Any]]:
    """Search restaurants while sanitizing descriptions and preserving IDs R001..R120."""
    restaurants = repo.list_restaurants(
        city=city,
        cuisine=cuisine,
        is_open=is_open,
        max_price_band=max_price_band,
    )
    sanitized: list[dict[str, Any]] = []
    for restaurant in restaurants:
        record = dict(restaurant)
        record["description"] = repo.sanitize_description(record.get("description"))
        sanitized.append(record)
    return sanitized


def get_menu(
    restaurant_id: str,
    veg_type: str | Iterable[str] | None = None,
    jain_friendly: bool | None = None,
    max_spice: int | None = None,
    exclude_allergens: str | Iterable[str] | None = None,
    max_price: float | None = None,
) -> list[dict[str, Any]]:
    """Return filtered menu dishes for a restaurant."""
    normalized_veg_type = veg_type
    normalized_jain = jain_friendly
    if isinstance(veg_type, str) and veg_type.strip().lower() == "jain":
        normalized_veg_type = "veg"
        if normalized_jain is None:
            normalized_jain = True

    return repo.get_menu(
        restaurant_id,
        veg_type=normalized_veg_type,
        jain_friendly=normalized_jain,
        max_spice=max_spice,
        exclude_allergens=exclude_allergens,
        max_price=max_price,
    )


def _resolve_items(restaurant_id: str, items: Iterable[str | dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalize dish IDs or item dicts against the repository."""
    resolved: list[dict[str, Any]] = []
    for entry in items:
        if isinstance(entry, str):
            dish_id: str | None = entry
            quantity = 1
            raw_item: dict[str, Any] = {}
        elif isinstance(entry, dict):
            raw_item = entry
            dish_id_val = entry.get("dish_id") or entry.get("id")
            dish_id = str(dish_id_val) if dish_id_val is not None else None
            qty_val = entry.get("quantity", entry.get("qty", 1))
            quantity = int(qty_val)
        else:
            raise ValueError(f"Unsupported cart item format: {type(entry).__name__}")

        if quantity <= 0:
            raise ValueError("Item quantity must be a positive integer.")

        if dish_id is not None:
            dish = repo.get_dish(dish_id)
            if dish is None:
                raise ValueError(f"Unknown dish: {dish_id}")
            if str(dish["restaurant_id"]) != str(restaurant_id):
                raise ValueError(
                    f"Dish {dish_id} does not belong to restaurant {restaurant_id}"
                )
            unit_price = float(dish["price"])
            if unit_price.is_integer():
                unit_price_out: int | float = int(unit_price)
            else:
                unit_price_out = unit_price
            line_total = unit_price_out * quantity
            resolved.append(
                {
                    "id": dish["id"],
                    "dish_id": dish["id"],
                    "restaurant_id": dish["restaurant_id"],
                    "name": dish["name"],
                    "veg_type": dish["veg_type"],
                    "jain_friendly": bool(dish.get("jain_friendly", False)),
                    "spice_level": int(dish.get("spice_level", 1)),
                    "allergens": list(dish.get("allergens", [])),
                    "price": unit_price_out,
                    "unit_price": unit_price_out,
                    "quantity": quantity,
                    "line_total": line_total,
                    "prep_minutes": int(dish.get("prep_minutes", 0)),
                    "from_repo": True,
                }
            )
        else:
            unit_price = float(raw_item.get("unit_price", raw_item.get("price", 0)))
            unit_price_out = int(unit_price) if unit_price.is_integer() else unit_price
            resolved.append(
                {
                    "id": None,
                    "dish_id": None,
                    "restaurant_id": restaurant_id,
                    "name": str(raw_item.get("name", "Dish")),
                    "veg_type": str(raw_item.get("veg_type", "veg")),
                    "jain_friendly": bool(raw_item.get("jain_friendly", False)),
                    "spice_level": int(raw_item.get("spice_level", 1)),
                    "allergens": list(raw_item.get("allergens", [])),
                    "price": unit_price_out,
                    "unit_price": unit_price_out,
                    "quantity": quantity,
                    "line_total": unit_price_out * quantity,
                    "prep_minutes": int(raw_item.get("prep_minutes", 0)),
                    "from_repo": False,
                }
            )
    return resolved


def _compute_cart_eta(
    restaurant_id: str,
    resolved_items: list[dict[str, Any]],
    travel_minutes: int | float,
) -> int | float:
    if not resolved_items:
        return repo.compute_eta_minutes(restaurant_id, travel_minutes)

    slowest = max(resolved_items, key=lambda item: int(item["prep_minutes"]))
    if slowest["from_repo"] and slowest["dish_id"] is not None:
        return repo.compute_eta_minutes(
            restaurant_id, travel_minutes, dish_id=slowest["dish_id"]
        )
    if travel_minutes < 0:
        raise ValueError("travel_minutes must be non-negative")
    return int(slowest["prep_minutes"]) + travel_minutes


def _collect_invariant_warnings(
    profile: dict[str, Any],
    resolved_items: list[dict[str, Any]],
    restaurant: dict[str, Any],
    requested_address: str | None,
) -> list[str]:
    warnings: list[str] = []

    # 1. Restaurant open check via enforce_order_invariants
    try:
        enforce_order_invariants({}, [], restaurant, user_confirmed=True, requested_address="")
    except ValueError as exc:
        warnings.append(str(exc))

    # 2. Address validation check via enforce_order_invariants
    if requested_address:
        try:
            enforce_order_invariants(
                {},
                [],
                {"id": restaurant["id"], "is_open": True},
                user_confirmed=True,
                requested_address=requested_address,
            )
        except ValueError as exc:
            warnings.append(str(exc))

    # 3. Per-item diet and allergen checks consistent with enforce_order_invariants
    open_stub = {"id": restaurant["id"], "is_open": True}
    for item in resolved_items:
        try:
            enforce_order_invariants(
                profile, [item], open_stub, user_confirmed=True, requested_address=""
            )
        except ValueError as exc:
            warnings.append(str(exc))
            # If diet failed first, also probe allergen check on a diet-neutral copy
            if str(exc).startswith("Dietary violation"):
                diet_neutral_item = dict(item, veg_type="veg", jain_friendly=True)
                try:
                    enforce_order_invariants(
                        profile,
                        [diet_neutral_item],
                        open_stub,
                        user_confirmed=True,
                        requested_address="",
                    )
                except ValueError as allergen_exc:
                    warnings.append(str(allergen_exc))

    return warnings


def quote_order(
    profile: dict[str, Any],
    restaurant_id: str,
    items: Iterable[str | dict[str, Any]],
    travel_minutes: int | float = DEFAULT_TRAVEL_MINUTES,
    requested_address: str | None = None,
) -> dict[str, Any]:
    """Quote an order with subtotal, ETA, invariant warnings, and confirmation flags."""
    restaurant = repo.get_restaurant(restaurant_id)
    if restaurant is None:
        raise ValueError(f"Unknown restaurant: {restaurant_id}")

    resolved_items = _resolve_items(restaurant_id, items)
    subtotal_val = sum(item["line_total"] for item in resolved_items)
    subtotal: int | float = (
        int(subtotal_val)
        if isinstance(subtotal_val, float) and subtotal_val.is_integer()
        else subtotal_val
    )
    eta_minutes = _compute_cart_eta(restaurant_id, resolved_items, travel_minutes)
    invariant_warnings = _collect_invariant_warnings(
        profile, resolved_items, restaurant, requested_address
    )
    requires_reconfirmation = subtotal > RECONFIRMATION_THRESHOLD

    return {
        "restaurant_id": restaurant["id"],
        "restaurant_name": restaurant["name"],
        "items": [
            {k: v for k, v in item.items() if k != "from_repo"}
            for item in resolved_items
        ],
        "subtotal": subtotal,
        "eta_minutes": eta_minutes,
        "eta": eta_minutes,
        "invariant_warnings": invariant_warnings,
        "requires_confirmation": True,
        "requires_reconfirmation": requires_reconfirmation,
        "reconfirmation_threshold": RECONFIRMATION_THRESHOLD,
        "can_order": len(invariant_warnings) == 0 and len(resolved_items) > 0,
    }


def place_order(
    profile: dict[str, Any],
    restaurant_id: str,
    items: Iterable[str | dict[str, Any]],
    user_confirmed: bool = False,
    requested_address: str | None = None,
    *,
    user_reconfirmed: bool | None = None,
    travel_minutes: int | float = DEFAULT_TRAVEL_MINUTES,
) -> dict[str, Any]:
    """Place an order after enforcing all order invariants before mutating state."""
    restaurant = repo.get_restaurant(restaurant_id)
    if restaurant is None:
        raise ValueError(f"Unknown restaurant: {restaurant_id}")

    resolved_items = _resolve_items(restaurant_id, items)
    if not resolved_items:
        raise ValueError("Cannot place an order with no items.")

    # Always enforce invariants before any state mutation.
    enforce_order_invariants(
        profile,
        resolved_items,
        restaurant,
        user_confirmed=user_confirmed,
        requested_address=requested_address or "",
    )

    subtotal_val = sum(item["line_total"] for item in resolved_items)
    subtotal: int | float = (
        int(subtotal_val)
        if isinstance(subtotal_val, float) and subtotal_val.is_integer()
        else subtotal_val
    )
    requires_reconfirmation = subtotal > RECONFIRMATION_THRESHOLD
    if requires_reconfirmation and user_reconfirmed is False:
        raise ValueError(
            f"Order subtotal ({subtotal}) exceeds {RECONFIRMATION_THRESHOLD} and requires explicit re-confirmation."
        )

    eta_minutes = _compute_cart_eta(restaurant_id, resolved_items, travel_minutes)
    order_id = f"ORD-{len(_ORDERS) + 1:04d}"
    order_record = {
        "order_id": order_id,
        "status": "placed",
        "restaurant_id": restaurant["id"],
        "restaurant_name": restaurant["name"],
        "items": [
            {k: v for k, v in item.items() if k != "from_repo"}
            for item in resolved_items
        ],
        "subtotal": subtotal,
        "eta_minutes": eta_minutes,
        "requested_address": requested_address,
        "user_confirmed": bool(user_confirmed),
        "requires_reconfirmation": requires_reconfirmation,
    }
    _ORDERS.append(order_record)
    return dict(order_record)


def list_orders() -> list[dict[str, Any]]:
    """Return copies of all placed orders."""
    return [dict(order) for order in _ORDERS]


def clear_orders() -> None:
    """Clear the in-memory order ledger."""
    _ORDERS.clear()

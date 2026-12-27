"""Streamable HTTP MCP server and per-user commerce tools for Twiggy Genie."""

from __future__ import annotations

import json
import math
import secrets
import time
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from backend import persistence, repo
from backend.security import enforce_order_invariants
from backend.tools import (
    RECONFIRMATION_THRESHOLD,
    get_menu as tools_get_menu,
    search_restaurants as tools_search_restaurants,
)

mcp_router = APIRouter()

_CITY_CENTROIDS_CACHE: dict[str, tuple[float, float]] = {}

EXACT_MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": "search_restaurants",
        "description": "Search restaurants. Pass 'dish' (for example 'chicken biryani') to get open restaurants that serve it, with matching dishes safe for this user's diet and allergens.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": ["string", "null"]},
                "cuisine": {"type": ["string", "null"]},
                "is_open": {"type": ["boolean", "null"]},
                "max_price_band": {"type": ["integer", "null"]},
                "dish": {"type": ["string", "null"]},
                "max_price": {"type": ["number", "null"]},
                "veg": {"type": ["boolean", "null"]},
                "min_rating": {"type": ["number", "null"]},
                "max_eta": {"type": ["integer", "null"], "description": "Delivery ETA limit in minutes"},
            },
        },
    },
    {
        "name": "get_menu",
        "description": "Get menu dishes for a restaurant with optional veg_type, jain_friendly, max_spice, exclude_allergens, and max_price filters.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "restaurant_id": {"type": "string"},
                "veg_type": {"type": ["string", "array", "null"]},
                "jain_friendly": {"type": ["boolean", "null"]},
                "max_spice": {"type": ["integer", "null"]},
                "exclude_allergens": {"type": ["string", "array", "null"]},
                "max_price": {"type": ["number", "null"]},
            },
            "required": ["restaurant_id"],
        },
    },
    {
        "name": "add_to_cart",
        "description": "Set a dish's quantity in the cart (the value replaces the old quantity). Use quantity 0 to remove the dish; to clear the cart, do this for every item. Checks open status, diet and allergens.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "restaurant_id": {"type": "string"},
                "dish_id": {"type": "string"},
                "quantity": {"type": "integer", "minimum": 0, "default": 1},
            },
            "required": ["restaurant_id", "dish_id"],
        },
    },
    {
        "name": "view_cart",
        "description": "View the authenticated user's persisted cart.",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "preview_order",
        "description": "Preview the user's cart with distance-based ETA, invariant checks, >2000 re-confirmation flag, and an unexpired confirmation_id.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "requested_address": {"type": ["string", "null"]},
                "restaurant_id": {"type": ["string", "null"]},
                "items": {"type": ["array", "null"]},
                "user_lat": {"type": ["number", "null"]},
                "user_lng": {"type": ["number", "null"]},
            },
        },
    },
    {
        "name": "place_order",
        "description": "Place an order using an unexpired confirmation_id from preview_order (requires reconfirmed=true if subtotal > 2000).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "confirmation_id": {"type": "string"},
                "reconfirmed": {"type": "boolean", "default": False},
            },
            "required": ["confirmation_id"],
        },
    },
    {
        "name": "track_order",
        "description": "Track an order belonging to the authenticated user (PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string"},
            },
            "required": ["order_id"],
        },
    },
    {
        "name": "cancel_order",
        "description": "Cancel an order belonging to the authenticated user before delivery.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string"},
            },
            "required": ["order_id"],
        },
    },
]


def _obj(properties: dict[str, str], required: list[str]) -> dict[str, Any]:
    return {"type": "object",
            "properties": {name: {"type": kind.split("|")} for name, kind in properties.items()},
            "required": required}


def _rows(item: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": {"results": {"type": "array", "items": item}},
            "required": ["results"]}


_ORDER = _obj({"order_id": "string", "restaurant_id": "string", "restaurant_name": "string",
               "items": "array", "subtotal": "number", "eta_minutes": "number",
               "requested_address": "string", "status": "string", "status_history": "array"},
              ["order_id", "status", "items", "subtotal"])
_CART = _obj({"restaurant_id": "string|null", "restaurant_name": "string|null", "items": "array",
              "subtotal": "number", "requires_reconfirmation": "boolean"},
             ["items", "subtotal", "requires_reconfirmation"])

OUTPUT_SCHEMAS: dict[str, dict[str, Any]] = {
    "search_restaurants": _rows(_obj({"id": "string", "name": "string", "rating": "number",
                                      "eta_minutes": "number", "matching_dishes": "array"},
                                     ["id", "name", "rating"])),
    "get_menu": _rows(_obj({"id": "string", "restaurant_id": "string", "name": "string",
                            "veg_type": "string", "jain_friendly": "boolean", "spice_level": "integer",
                            "allergens": "array", "price": "number", "prep_minutes": "integer"},
                           ["id", "name", "price", "veg_type", "allergens"])),
    "add_to_cart": _CART,
    "view_cart": _CART,
    "preview_order": _obj({"confirmation_id": "string", "items": "array", "subtotal": "number",
                           "eta_minutes": "number", "expires_at": "number",
                           "requires_reconfirmation": "boolean", "budget": "number|null",
                           "over_budget": "boolean", "budget_warning": "string|null"},
                          ["confirmation_id", "items", "subtotal", "eta_minutes",
                           "requires_reconfirmation", "over_budget"]),
    "place_order": _ORDER,
    "track_order": _ORDER,
    "cancel_order": _ORDER,
}


def _portable(schema: Any) -> Any:
    """Write "type": [a, b] as a single type or anyOf, which more MCP clients accept."""
    if isinstance(schema, list):
        return [_portable(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    out = {key: _portable(value) for key, value in schema.items() if key != "type"}
    kind = schema.get("type")
    if isinstance(kind, list):
        if len(kind) == 1:
            out["type"] = kind[0]
        else:
            out["anyOf"] = [{"type": k, **({"items": {}} if k == "array" else {})} for k in kind]
    elif kind is not None:
        # a property that is itself named "type" is a schema, not a type keyword
        out["type"] = _portable(kind)
    return out


def _get_city_centroid(city: str) -> tuple[float, float]:
    key = city.strip().lower()
    if key not in _CITY_CENTROIDS_CACHE:
        rests = repo.list_restaurants(city=city)
        if not rests:
            rests = repo.list_restaurants()
        avg_lat = sum(float(r["lat"]) for r in rests) / len(rests)
        avg_lng = sum(float(r["lng"]) for r in rests) / len(rests)
        _CITY_CENTROIDS_CACHE[key] = (avg_lat, avg_lng)
    return _CITY_CENTROIDS_CACHE[key]


def _haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    radius_km = 6371.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lng2 - lng1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    return 2.0 * radius_km * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def compute_distance_travel_minutes(
    restaurant: dict[str, Any],
    user_lat: float | None = None,
    user_lng: float | None = None,
) -> tuple[float, int]:
    """Compute Haversine distance (km) and travel time (minutes) from restaurant lat/lng."""
    r_lat = float(restaurant["lat"])
    r_lng = float(restaurant["lng"])
    if user_lat is not None and user_lng is not None:
        target_lat, target_lng = float(user_lat), float(user_lng)
    else:
        target_lat, target_lng = _get_city_centroid(str(restaurant["city"]))

    distance_km = round(_haversine_km(r_lat, r_lng, target_lat, target_lng), 2)
    if distance_km == 0:
        return 0.0, 0
    # ~24 km/h average urban delivery speed (2.5 min/km), minimum 5 minutes
    travel_minutes = max(5, int(round(distance_km * 2.5)))
    return distance_km, travel_minutes


VALID_DIETS = {"veg", "jain", "eggetarian", "nonveg", "non-veg"}


def _norm_allergen(value: Any) -> str:
    name = str(value).strip().lower().replace(" ", "_").replace("-", "_")
    return name[:-1] if name.endswith("s") else name


def validate_diet_and_allergens(profile: dict[str, Any], items: list[dict[str, Any]]) -> None:
    diet = str(profile.get("diet", "veg")).strip().lower()
    if diet not in VALID_DIETS:
        raise ValueError(f"Unknown or unsupported diet: {diet}")

    profile_allergens = {_norm_allergen(a) for a in profile.get("allergens", []) if str(a).strip()}

    for item in items:
        dish_name = str(item.get("name", "Dish"))
        veg_type = str(item.get("veg_type", "veg")).strip().lower()
        jain_friendly = bool(item.get("jain_friendly", False))
        dish_allergens = {_norm_allergen(a) for a in item.get("allergens", []) if str(a).strip()}

        if diet == "veg":
            if veg_type in ("nonveg", "non-veg", "egg"):
                raise ValueError(f"Dietary violation: Vegetarian profile cannot order non-veg or egg item '{dish_name}'.")
        elif diet == "jain":
            if not jain_friendly or veg_type != "veg":
                raise ValueError(f"Dietary violation: Jain profile cannot order non-Jain item '{dish_name}'.")
        elif diet == "eggetarian":
            if veg_type in ("nonveg", "non-veg"):
                raise ValueError(f"Dietary violation: Eggetarian profile cannot order non-veg item '{dish_name}'.")
        elif diet in ("nonveg", "non-veg"):
            pass

        conflicts = profile_allergens.intersection(dish_allergens)
        if conflicts:
            raise ValueError(f"Allergen conflict: Item '{dish_name}' contains allergens {sorted(conflicts)} present in user profile.")


def authenticate_bearer(authorization: str | None) -> dict[str, Any]:
    """Validate Authorization: Bearer <token> header and return persisted user record."""
    if not authorization:
        raise HTTPException(
            status_code=401,
            detail="Missing Authorization header",
            headers={"WWW-Authenticate": "Bearer"},
        )
    parts = authorization.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        raise HTTPException(
            status_code=401,
            detail="Invalid Authorization header format",
            headers={"WWW-Authenticate": "Bearer"},
        )
    user = persistence.resolve_token(parts[1].strip())
    if user is None:
        raise HTTPException(
            status_code=401,
            detail="Invalid or expired bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def filter_restaurants(
    restaurants: list[dict[str, Any]],
    *,
    veg: bool | None = None,
    min_rating: float | None = None,
    max_eta: int | None = None,
    max_price: float | None = None,
) -> list[dict[str, Any]]:
    """Filter by veg options, rating, dish price and delivery ETA (prep + distance travel)."""
    kept = []
    for restaurant in restaurants:
        if min_rating is not None and float(restaurant["rating"]) < float(min_rating):
            continue
        dishes = tools_get_menu(restaurant_id=restaurant["id"], max_price=max_price)
        if veg:
            dishes = [d for d in dishes if d["veg_type"] == "veg"]
        if not dishes:
            continue
        _, travel = compute_distance_travel_minutes(restaurant)
        eta = travel + min(int(d["prep_minutes"]) for d in dishes)
        if max_eta is not None and eta > int(max_eta):
            continue
        kept.append({**restaurant, "eta_minutes": eta})
    return kept


# --- Per-user tool implementations ---


def tool_search_restaurants(
    user: dict[str, Any],
    *,
    city: str | None = None,
    cuisine: str | None = None,
    is_open: bool | None = None,
    max_price_band: int | None = None,
    dish: str | None = None,
    max_price: float | None = None,
    veg: bool | None = None,
    min_rating: float | None = None,
    max_eta: int | None = None,
) -> list[dict[str, Any]]:
    if not dish or not dish.strip():
        rows = tools_search_restaurants(
            city=city, cuisine=cuisine, is_open=is_open, max_price_band=max_price_band
        )
        return filter_restaurants(
            rows, veg=veg, min_rating=min_rating, max_eta=max_eta, max_price=max_price
        )

    # For a dish search, the saved budget is the price limit unless the user gives one.
    limit = max_price if max_price is not None else user["profile"].get("budget")
    words = dish.lower().replace("biriyani", "biryani").replace("briyani", "biryani").split()
    found: list[dict[str, Any]] = []
    for restaurant in filter_restaurants(
        tools_search_restaurants(
            city=city or user["profile"].get("city"),
            cuisine=cuisine,
            is_open=True,
            max_price_band=max_price_band,
        ),
        min_rating=min_rating,
    ):
        _, travel = compute_distance_travel_minutes(restaurant)
        matches = []
        for item in tools_get_menu(restaurant_id=restaurant["id"], max_price=limit):
            if not all(word in item["name"].lower() for word in words):
                continue
            if veg and item["veg_type"] != "veg":
                continue
            if max_eta is not None and travel + int(item["prep_minutes"]) > int(max_eta):
                continue
            try:
                validate_diet_and_allergens(user["profile"], [item])
            except ValueError:
                continue
            row = {k: item[k] for k in ("id", "name", "price", "veg_type", "spice_level")}
            matches.append({**row, "eta_minutes": travel + int(item["prep_minutes"])})
        if matches:
            found.append({
                "id": restaurant["id"],
                "name": restaurant["name"],
                "rating": restaurant["rating"],
                "eta_minutes": min(m["eta_minutes"] for m in matches),
                "matching_dishes": matches[:3],
            })
    found.sort(key=lambda r: r["rating"], reverse=True)
    return found[:5]


def tool_get_menu(
    _user: dict[str, Any],
    *,
    restaurant_id: str,
    veg_type: str | list[str] | None = None,
    jain_friendly: bool | None = None,
    max_spice: int | None = None,
    exclude_allergens: str | list[str] | None = None,
    max_price: float | None = None,
) -> list[dict[str, Any]]:
    return tools_get_menu(
        restaurant_id=restaurant_id,
        veg_type=veg_type,
        jain_friendly=jain_friendly,
        max_spice=max_spice,
        exclude_allergens=exclude_allergens,
        max_price=max_price,
    )


def tool_view_cart(user: dict[str, Any]) -> dict[str, Any]:
    cart = persistence.get_user_cart(user["user_id"])
    items = cart["items"]
    subtotal = sum(float(i["price"]) * int(i["quantity"]) for i in items)
    subtotal_out: int | float = int(subtotal) if subtotal.is_integer() else subtotal
    rest_name = None
    if cart["restaurant_id"]:
        rest = repo.get_restaurant(cart["restaurant_id"])
        rest_name = rest["name"] if rest else None
    return {
        "user_id": user["user_id"],
        "restaurant_id": cart["restaurant_id"],
        "restaurant_name": rest_name,
        "items": items,
        "subtotal": subtotal_out,
        "requires_reconfirmation": subtotal_out > RECONFIRMATION_THRESHOLD,
    }


def tool_add_to_cart(
    user: dict[str, Any],
    *,
    restaurant_id: str,
    dish_id: str,
    quantity: int = 1,
) -> dict[str, Any]:
    qty = int(quantity)
    if qty < 0:
        raise ValueError("quantity must be non-negative")

    restaurant = repo.get_restaurant(restaurant_id)
    if restaurant is None:
        raise ValueError(f"Unknown restaurant: {restaurant_id}")

    dish = repo.get_dish(dish_id)
    if dish is None or str(dish["restaurant_id"]) != str(restaurant_id):
        raise ValueError(f"Dish {dish_id} does not belong to restaurant {restaurant_id}")

    profile = user["profile"]
    cart = persistence.get_user_cart(user["user_id"])
    items: list[dict[str, Any]] = list(cart["items"])

    if qty == 0:
        items = [item for item in items if item["dish_id"] != dish_id]
        next_rid = restaurant_id if items else None
        persistence.save_user_cart(user["user_id"], next_rid, items)
        return tool_view_cart(user)

    # Enforce restaurant open status, diet, and allergen rules immediately.
    validate_diet_and_allergens(profile, [dish])
    enforce_order_invariants(
        profile,
        [dish],
        restaurant,
        user_confirmed=True,
        requested_address="",
    )

    if cart["restaurant_id"] and cart["restaurant_id"] != restaurant_id and items:
        raise ValueError(
            f"Cart already contains items from {cart['restaurant_id']}; cannot mix restaurants."
        )

    unit_price = float(dish["price"])
    unit_price_out: int | float = int(unit_price) if unit_price.is_integer() else unit_price
    updated = False
    for item in items:
        if item["dish_id"] == dish_id:
            item["quantity"] = qty
            item["line_total"] = unit_price_out * qty
            updated = True
            break
    if not updated:
        items.append(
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
                "quantity": qty,
                "line_total": unit_price_out * qty,
                "prep_minutes": int(dish.get("prep_minutes", 0)),
            }
        )

    persistence.save_user_cart(user["user_id"], restaurant_id, items)
    return tool_view_cart(user)


def tool_preview_order(
    user: dict[str, Any],
    *,
    requested_address: str | None = None,
    restaurant_id: str | None = None,
    items: list[Any] | None = None,
    travel_minutes: float | None = None,  # accepted but ignored: ETA is computed here
    user_lat: float | None = None,
    user_lng: float | None = None,
    ttl_seconds: int = 300,
) -> dict[str, Any]:
    if items:
        if not restaurant_id:
            raise ValueError("restaurant_id is required when items are given.")
        wanted: list[tuple[str, int]] = []
        for entry in items:
            if isinstance(entry, str):
                entry = {"dish_id": entry}
            if not isinstance(entry, dict):
                raise ValueError("Invalid item format")
            dish_id = str(entry.get("dish_id") or entry.get("id"))
            qty = int(entry.get("quantity", entry.get("qty", 1)))
            dish = repo.get_dish(dish_id)
            if qty < 1 or dish is None or str(dish["restaurant_id"]) != str(restaurant_id):
                raise ValueError(f"Invalid item {dish_id} for restaurant {restaurant_id}")
            # Check every dish BEFORE the cart is touched.
            validate_diet_and_allergens(user["profile"], [dish])
            wanted.append((dish_id, qty))
        previous = persistence.get_user_cart(user["user_id"])
        persistence.save_user_cart(user["user_id"], None, [])
        try:
            for dish_id, qty in wanted:
                tool_add_to_cart(user, restaurant_id=restaurant_id, dish_id=dish_id, quantity=qty)
        except ValueError:
            persistence.save_user_cart(user["user_id"], previous["restaurant_id"], previous["items"])
            raise

    cart = persistence.get_user_cart(user["user_id"])
    restaurant_id = cart["restaurant_id"]
    items = cart["items"]
    if not restaurant_id or not items:
        raise ValueError("Cart is empty; add items before previewing an order.")

    restaurant = repo.get_restaurant(restaurant_id)
    if restaurant is None:
        raise ValueError(f"Unknown restaurant: {restaurant_id}")

    raw_addr = (requested_address or "").strip()
    if not raw_addr or raw_addr.lower() in ("none", "null"):
        address = user["profile"].get("address") or "Saved profile address"
    else:
        address = raw_addr
    validate_diet_and_allergens(user["profile"], items)
    enforce_order_invariants(
        user["profile"], items, restaurant, user_confirmed=True, requested_address=address
    )

    total = sum(float(i["price"]) * int(i["quantity"]) for i in items)
    subtotal: int | float = int(total) if total.is_integer() else total
    slowest = max(items, key=lambda i: int(i["prep_minutes"]))
    distance_km, minutes = compute_distance_travel_minutes(
        restaurant, user_lat=user_lat, user_lng=user_lng
    )

    preview = persistence.save_preview(
        user_id=user["user_id"],
        restaurant_id=restaurant_id,
        items=items,
        subtotal=subtotal,
        prep_minutes=int(slowest["prep_minutes"]),
        travel_minutes=minutes,
        distance_km=distance_km,
        eta_minutes=repo.compute_eta_minutes(restaurant_id, minutes, dish_id=slowest["dish_id"]),
        requested_address=address,
        requires_reconfirmation=subtotal > RECONFIRMATION_THRESHOLD,
        ttl_seconds=max(1, min(int(ttl_seconds), 300)),
    )
    preview["restaurant_name"] = restaurant["name"]
    preview["reconfirmation_threshold"] = RECONFIRMATION_THRESHOLD
    budget = user["profile"].get("budget")
    over = budget is not None and subtotal > float(budget)
    preview["budget"] = budget
    preview["over_budget"] = over
    preview["budget_warning"] = (
        f"This order (₹{subtotal}) is above your default budget of ₹{budget:g}." if over else None
    )
    return preview


def tool_place_order(
    user: dict[str, Any],
    *,
    confirmation_id: str,
    reconfirmed: bool = False,
) -> dict[str, Any]:
    if not confirmation_id:
        raise ValueError("confirmation_id from preview_order is required.")

    preview = persistence.get_preview_for_user(confirmation_id, user["user_id"])
    if preview is None:
        raise ValueError(
            f"Confirmation {confirmation_id} not found for current user."
        )
    if preview["used"]:
        raise ValueError(f"Confirmation {confirmation_id} has already been used.")
    if time.time() > float(preview["expires_at"]):
        raise ValueError(f"Confirmation {confirmation_id} has expired; call preview_order again.")

    cart = persistence.get_user_cart(user["user_id"])
    if cart["restaurant_id"] != preview["restaurant_id"] or cart["items"] != preview["items"]:
        raise ValueError("Cart changed since preview_order; call preview_order again.")

    restaurant = repo.get_restaurant(preview["restaurant_id"])
    if restaurant is None:
        raise ValueError(f"Unknown restaurant: {preview['restaurant_id']}")

    validate_diet_and_allergens(user["profile"], preview["items"])
    enforce_order_invariants(
        user["profile"],
        preview["items"],
        restaurant,
        user_confirmed=True,
        requested_address=preview["requested_address"],
    )

    if preview["requires_reconfirmation"] and not bool(reconfirmed):
        raise ValueError(
            f"Order subtotal ({preview['subtotal']}) exceeds {RECONFIRMATION_THRESHOLD} "
            "and requires reconfirmed=True."
        )

    return persistence.create_order_record(
        user_id=user["user_id"],
        restaurant_id=restaurant["id"],
        restaurant_name=restaurant["name"],
        items=preview["items"],
        subtotal=preview["subtotal"],
        prep_minutes=preview["prep_minutes"],
        travel_minutes=preview["travel_minutes"],
        eta_minutes=preview["eta_minutes"],
        requested_address=preview["requested_address"],
        confirmation_id=confirmation_id,
    )


def tool_track_order(
    user: dict[str, Any],
    *,
    order_id: str,
    advance: bool = False,  # ignored: only the simulator moves an order
) -> dict[str, Any]:
    order = persistence.get_order_for_user(order_id, user["user_id"])
    if order is None:
        raise ValueError(f"Order {order_id} not found for current user.")

    return order


def tool_cancel_order(
    user: dict[str, Any],
    *,
    order_id: str,
) -> dict[str, Any]:
    order = persistence.get_order_for_user(order_id, user["user_id"])
    if order is None:
        raise ValueError(f"Order {order_id} not found for current user.")
    if order["status"] in ("OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED"):
        raise ValueError(
            f"Order {order_id} cannot be cancelled once in status {order['status']}."
        )
    return persistence.update_order_status(order_id, user["user_id"], "CANCELLED")


_TOOL_DISPATCH: dict[str, Any] = {
    "search_restaurants": tool_search_restaurants,
    "get_menu": tool_get_menu,
    "add_to_cart": tool_add_to_cart,
    "view_cart": tool_view_cart,
    "preview_order": tool_preview_order,
    "place_order": tool_place_order,
    "track_order": tool_track_order,
    "cancel_order": tool_cancel_order,
}


def execute_mcp_tool(
    user: dict[str, Any], tool_name: str, arguments: dict[str, Any] | None = None
) -> Any:
    """Invoke one of the 8 MCP tools in the authenticated user's isolated context."""
    handler = _TOOL_DISPATCH.get(tool_name)
    if handler is None:
        raise KeyError(f"Unknown MCP tool: {tool_name}")
    args = dict(arguments or {})
    return handler(user, **args)


def _jsonrpc_ok(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _handle_jsonrpc_message(
    msg: dict[str, Any], user: dict[str, Any]
) -> dict[str, Any] | None:
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {}

    if method == "notifications/initialized" or req_id is None:
        return None

    if method == "initialize":
        return _jsonrpc_ok(
            req_id,
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "twiggy-genie-mcp", "version": "1.0.0"},
            },
        )

    if method == "ping":
        return _jsonrpc_ok(req_id, {})

    if method == "tools/list":
        return _jsonrpc_ok(
            req_id,
            {"tools": [{**t, "inputSchema": _portable(t["inputSchema"]),
                        "outputSchema": _portable(OUTPUT_SCHEMAS[t["name"]])} for t in EXACT_MCP_TOOLS]},
        )

    if method == "tools/call":
        tool_name = params.get("name")
        arguments = params.get("arguments") or {}
        if not tool_name or tool_name not in _TOOL_DISPATCH:
            return _jsonrpc_error(req_id, -32602, f"Unknown tool: {tool_name}")
        try:
            result = execute_mcp_tool(user, tool_name, arguments)
            if isinstance(result, list):
                result = {"results": result}
            return _jsonrpc_ok(
                req_id,
                {
                    "content": [{"type": "text", "text": json.dumps(result)}],
                    "structuredContent": result,
                    "isError": False,
                },
            )
        except (ValueError, TypeError, KeyError, PermissionError) as exc:
            return _jsonrpc_ok(
                req_id,
                {
                    "content": [{"type": "text", "text": str(exc)}],
                    "isError": True,
                },
            )

    return _jsonrpc_error(req_id, -32601, f"Method not found: {method}")


@mcp_router.post("/mcp")
async def mcp_post(
    request: Request,
    authorization: str | None = Header(default=None),
    mcp_session_id: str | None = Header(default=None, alias="Mcp-Session-Id"),
) -> Response:
    """Streamable HTTP MCP endpoint supporting JSON-RPC 2.0 over JSON or SSE."""
    user = authenticate_bearer(authorization)
    session_id = mcp_session_id or f"mcp-{secrets.token_hex(8)}"

    try:
        payload = await request.json()
    except Exception:
        return JSONResponse(
            _jsonrpc_error(None, -32700, "Parse error"),
            status_code=400,
            headers={"Mcp-Session-Id": session_id},
        )

    if isinstance(payload, list):
        responses = [
            resp
            for item in payload
            if (resp := _handle_jsonrpc_message(item, user)) is not None
        ]
        if not responses:
            return Response(status_code=202, headers={"Mcp-Session-Id": session_id})
        body: Any = responses
    elif isinstance(payload, dict):
        resp = _handle_jsonrpc_message(payload, user)
        if resp is None:
            return Response(status_code=202, headers={"Mcp-Session-Id": session_id})
        body = resp
    else:
        return JSONResponse(
            _jsonrpc_error(None, -32600, "Invalid Request"),
            status_code=400,
            headers={"Mcp-Session-Id": session_id},
        )

    accept = (request.headers.get("accept") or "").lower()
    if "text/event-stream" in accept and "application/json" not in accept:
        def _sse_stream():
            yield f"event: message\ndata: {json.dumps(body)}\n\n"

        return StreamingResponse(
            _sse_stream(),
            media_type="text/event-stream",
            headers={"Mcp-Session-Id": session_id},
        )

    return JSONResponse(body, headers={"Mcp-Session-Id": session_id})


@mcp_router.get("/mcp")
async def mcp_get(authorization: str | None = Header(default=None)) -> Response:
    """No server-initiated SSE stream is offered."""
    authenticate_bearer(authorization)
    return Response(status_code=405, headers={"Allow": "POST, DELETE"})


@mcp_router.delete("/mcp")
async def mcp_delete(
    authorization: str | None = Header(default=None),
) -> Response:
    """Terminate an MCP Streamable HTTP session."""
    authenticate_bearer(authorization)
    return Response(status_code=204)
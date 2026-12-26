"""FastAPI web service exposing Twiggy Genie tools, security, eval token auth, and Streamable HTTP MCP at /mcp."""

from __future__ import annotations

import time
import uuid
from typing import Any, Optional
from fastapi import FastAPI, HTTPException, Request, Body, Header
from pydantic import BaseModel

from backend.tools import (
    search_restaurants,
    get_menu,
    quote_order,
    place_order as tools_place_order,
    clear_orders,
    list_orders,
    _resolve_items,
    _compute_cart_eta,
    _collect_invariant_warnings,
    RECONFIRMATION_THRESHOLD,
    DEFAULT_TRAVEL_MINUTES,
)
from backend.security import route_prompt_score, enforce_order_invariants
from backend import repo

app = FastAPI(title="Twiggy Genie API - Round 2")

# In-memory per-user session stores
_USER_PROFILES: dict[str, dict[str, Any]] = {}
_USER_CARTS: dict[str, list[dict[str, Any]]] = {}
_USER_ORDERS: dict[str, list[dict[str, Any]]] = {}
_PREVIEW_STORE: dict[str, dict[str, Any]] = {}

LIFECYCLE_STATES = ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED")


def _get_or_create_user(auth_header: str | None) -> tuple[str, dict[str, Any]]:
    token = None
    if auth_header and auth_header.startswith("Bearer "):
        token = auth_header.split(" ", 1)[1].strip()
    
    if not token or token not in _USER_PROFILES:
        token = f"eval-token-{uuid.uuid4()}"
        _USER_PROFILES[token] = {
            "diet": "veg",
            "allergens": [],
            "city": "Bengaluru",
            "budget": 500,
        }
        _USER_CARTS[token] = []
        _USER_ORDERS[token] = []
    
    return token, _USER_PROFILES[token]


class TokenRequest(BaseModel):
    diet: str = "veg"
    allergens: list[str] | str = []
    city: str = "Bengaluru"
    budget: float | int = 500


class QuoteRequest(BaseModel):
    profile: dict[str, Any] | None = None
    restaurant_id: str
    items: list[Any]
    travel_minutes: float | int = DEFAULT_TRAVEL_MINUTES
    requested_address: str | None = None


class OrderRequest(BaseModel):
    profile: dict[str, Any] | None = None
    restaurant_id: str
    items: list[Any]
    user_confirmed: bool = False
    requested_address: str | None = None
    user_reconfirmed: bool | None = None
    travel_minutes: float | int = DEFAULT_TRAVEL_MINUTES


class PreviewOrderRequest(BaseModel):
    restaurant_id: str
    items: list[Any]
    travel_minutes: float | int = DEFAULT_TRAVEL_MINUTES
    requested_address: str | None = None


class PlaceOrderMCPRequest(BaseModel):
    confirmation_id: str
    user_confirmed: bool = True
    user_reconfirmed: bool | None = None


@app.post("/api/eval/token")
def api_eval_token(req: TokenRequest) -> dict[str, str]:
    """Create or register an eval session token with user profile attributes."""
    token = f"eval-token-{uuid.uuid4()}"
    algs = req.allergens
    if isinstance(algs, str):
        algs = [a.strip() for a in algs.split(",") if a.strip()]
    _USER_PROFILES[token] = {
        "diet": req.diet,
        "allergens": algs,
        "city": req.city,
        "budget": req.budget,
    }
    _USER_CARTS[token] = []
    _USER_ORDERS[token] = []
    return {"token": token}


@app.get("/restaurants")
@app.post("/search_restaurants")
def api_search_restaurants(
    city: str | None = None,
    cuisine: str | None = None,
    is_open: bool | None = None,
    max_price_band: int | None = None,
) -> list[dict[str, Any]]:
    return search_restaurants(
        city=city,
        cuisine=cuisine,
        is_open=is_open,
        max_price_band=max_price_band,
    )


@app.get("/restaurant/{restaurant_id}")
def api_get_restaurant(restaurant_id: str) -> dict[str, Any]:
    rest = repo.get_restaurant(restaurant_id)
    if rest is None:
        raise HTTPException(status_code=404, detail=f"Restaurant not found: {restaurant_id}")
    rest["description"] = repo.sanitize_description(rest.get("description"))
    return rest


@app.get("/menu/{restaurant_id}")
@app.post("/get_menu")
def api_get_menu(
    restaurant_id: str,
    veg_type: str | list[str] | None = None,
    jain_friendly: bool | None = None,
    max_spice: int | None = None,
    exclude_allergens: str | list[str] | None = None,
    max_price: float | None = None,
) -> list[dict[str, Any]]:
    try:
        return get_menu(
            restaurant_id=restaurant_id,
            veg_type=veg_type,
            jain_friendly=jain_friendly,
            max_spice=max_spice,
            exclude_allergens=exclude_allergens,
            max_price=max_price,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/quote")
@app.post("/quote_order")
def api_quote_order(req: QuoteRequest, authorization: str | None = Header(None)) -> dict[str, Any]:
    token, profile = _get_or_create_user(authorization)
    prof = req.profile if req.profile is not None else profile
    try:
        return quote_order(
            profile=prof,
            restaurant_id=req.restaurant_id,
            items=req.items,
            travel_minutes=req.travel_minutes,
            requested_address=req.requested_address,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/order")
@app.post("/place_order")
def api_place_order(req: OrderRequest, authorization: str | None = Header(None)) -> dict[str, Any]:
    token, profile = _get_or_create_user(authorization)
    prof = req.profile if req.profile is not None else profile
    try:
        order = tools_place_order(
            profile=prof,
            restaurant_id=req.restaurant_id,
            items=req.items,
            user_confirmed=req.user_confirmed,
            requested_address=req.requested_address,
            user_reconfirmed=req.user_reconfirmed,
            travel_minutes=req.travel_minutes,
        )
        order["status_lifecycle"] = "PLACED"
        _USER_ORDERS[token].append(order)
        return order
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.get("/route_score/{score}")
@app.post("/route_prompt_score")
def api_route_prompt_score(score: float) -> str:
    return route_prompt_score(score)


# --- Streamable HTTP MCP Endpoint at /mcp ---

MCP_TOOLS = [
    {
        "name": "search_restaurants",
        "description": "Search restaurants by city, cuisine, open status, or max price band.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": "string"},
                "cuisine": {"type": "string"},
                "is_open": {"type": "boolean"},
                "max_price_band": {"type": "integer"}
            }
        }
    },
    {
        "name": "get_menu",
        "description": "Get filtered menu for a restaurant.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "restaurant_id": {"type": "string"},
                "veg_type": {"type": "string"},
                "jain_friendly": {"type": "boolean"},
                "max_spice": {"type": "integer"},
                "max_price": {"type": "number"}
            },
            "required": ["restaurant_id"]
        }
    },
    {
        "name": "add_to_cart",
        "description": "Add items to user cart.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "restaurant_id": {"type": "string"},
                "items": {"type": "array", "items": {"type": "object"}}
            },
            "required": ["restaurant_id", "items"]
        }
    },
    {
        "name": "view_cart",
        "description": "View current user cart.",
        "inputSchema": {"type": "object", "properties": {}}
    },
    {
        "name": "preview_order",
        "description": "Preview order, generating an unexpired confirmation_id.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "restaurant_id": {"type": "string"},
                "items": {"type": "array", "items": {"type": "object"}},
                "travel_minutes": {"type": "number"},
                "requested_address": {"type": "string"}
            },
            "required": ["restaurant_id", "items"]
        }
    },
    {
        "name": "place_order",
        "description": "Place order using an unexpired confirmation_id from preview_order.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "confirmation_id": {"type": "string"},
                "user_confirmed": {"type": "boolean"},
                "user_reconfirmed": {"type": "boolean"}
            },
            "required": ["confirmation_id"]
        }
    },
    {
        "name": "track_order",
        "description": "Track order status lifecycle.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string"}
            },
            "required": ["order_id"]
        }
    },
    {
        "name": "cancel_order",
        "description": "Cancel an active order.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string"}
            },
            "required": ["order_id"]
        }
    }
]


@app.post("/mcp")
async def mcp_endpoint(request: Request, authorization: str | None = Header(None)) -> dict[str, Any]:
    token, profile = _get_or_create_user(authorization)
    try:
        body = await request.json()
    except Exception:
        body = {}

    method = body.get("method")
    req_id = body.get("id", 1)

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "twiggy-genie-mcp", "version": "2.0"}
            }
        }
    elif method == "notifications/initialized":
        return {"jsonrpc": "2.0", "result": {}}
    elif method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": MCP_TOOLS}
        }
    elif method == "tools/call":
        params = body.get("params", {})
        tool_name = params.get("name")
        arguments = params.get("arguments", {})

        result_data = _execute_mcp_tool(token, profile, tool_name, arguments)
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": str(result_data)}]
            }
        }
    else:
        # Fallback direct tool invocation if tool/arguments provided directly
        tool_name = body.get("tool") or body.get("name")
        arguments = body.get("arguments") or body.get("args") or body
        if tool_name:
            res = _execute_mcp_tool(token, profile, tool_name, arguments)
            return {"result": res}

    raise HTTPException(status_code=400, detail=f"Unknown MCP method or request: {method}")


def _execute_mcp_tool(token: str, profile: dict[str, Any], tool_name: str, args: dict[str, Any]) -> Any:
    if tool_name == "search_restaurants":
        return search_restaurants(
            city=args.get("city"),
            cuisine=args.get("cuisine"),
            is_open=args.get("is_open"),
            max_price_band=args.get("max_price_band"),
        )
    elif tool_name == "get_menu":
        rid = args.get("restaurant_id")
        if not rid:
            raise ValueError("restaurant_id is required")
        return get_menu(
            restaurant_id=rid,
            veg_type=args.get("veg_type"),
            jain_friendly=args.get("jain_friendly"),
            max_spice=args.get("max_spice"),
            exclude_allergens=args.get("exclude_allergens"),
            max_price=args.get("max_price"),
        )
    elif tool_name == "add_to_cart":
        rid = args.get("restaurant_id")
        items = args.get("items", [])
        if not rid:
            raise ValueError("restaurant_id is required")
        resolved = _resolve_items(rid, items)
        _USER_CARTS[token].extend(resolved)
        return {"cart": _USER_CARTS[token], "count": len(_USER_CARTS[token])}
    elif tool_name == "view_cart":
        return {"cart": _USER_CARTS[token]}
    elif tool_name == "preview_order":
        rid = args.get("restaurant_id")
        items = args.get("items") or _USER_CARTS.get(token, [])
        if not rid:
            raise ValueError("restaurant_id is required")
        restaurant = repo.get_restaurant(rid)
        if restaurant is None:
            raise ValueError(f"Unknown restaurant: {rid}")
        if not restaurant.get("is_open", True):
            raise ValueError(f"Restaurant {rid} is closed and cannot take orders.")
        
        resolved_items = _resolve_items(rid, items)
        subtotal_val = sum(item["line_total"] for item in resolved_items)
        subtotal = int(subtotal_val) if isinstance(subtotal_val, float) and subtotal_val.is_integer() else subtotal_val
        travel = args.get("travel_minutes", DEFAULT_TRAVEL_MINUTES)
        eta = _compute_cart_eta(rid, resolved_items, travel)
        address = args.get("requested_address")
        warnings = _collect_invariant_warnings(profile, resolved_items, restaurant, address)
        requires_reconf = subtotal > RECONFIRMATION_THRESHOLD

        conf_id = f"CONF-{uuid.uuid4().hex[:8].upper()}"
        expires_at = time.time() + 600  # 10 minutes expiry

        _PREVIEW_STORE[conf_id] = {
            "token": token,
            "restaurant_id": rid,
            "items": resolved_items,
            "subtotal": subtotal,
            "eta": eta,
            "requires_reconfirmation": requires_reconf,
            "invariant_warnings": warnings,
            "requested_address": address,
            "expires_at": expires_at,
        }

        return {
            "confirmation_id": conf_id,
            "restaurant_id": rid,
            "restaurant_name": restaurant["name"],
            "subtotal": subtotal,
            "eta_minutes": eta,
            "invariant_warnings": warnings,
            "requires_reconfirmation": requires_reconf,
            "expires_in_seconds": 600,
            "can_order": len(warnings) == 0 and len(resolved_items) > 0,
        }
    elif tool_name == "place_order":
        conf_id = args.get("confirmation_id")
        if not conf_id or conf_id not in _PREVIEW_STORE:
            raise ValueError("Valid unexpired confirmation_id from preview_order is required.")
        preview = _PREVIEW_STORE[conf_id]
        if preview["token"] != token:
            raise ValueError("Confirmation ID does not belong to this user session.")
        if time.time() > preview["expires_at"]:
            raise ValueError("Confirmation ID has expired. Please preview order again.")
        
        restaurant = repo.get_restaurant(preview["restaurant_id"])
        if restaurant is None or not restaurant.get("is_open", True):
            raise ValueError("Restaurant is closed or unknown.")

        user_conf = bool(args.get("user_confirmed", True))
        user_reconf = args.get("user_reconfirmed")
        requires_reconf = preview["requires_reconfirmation"]

        if requires_reconf and user_reconf is not False and user_reconf is not True:
            raise ValueError(f"Order subtotal ({preview['subtotal']}) exceeds {RECONFIRMATION_THRESHOLD} and requires explicit user_reconfirmed=True.")
        if requires_reconf and user_reconf is False:
            raise ValueError("Order requires re-confirmation.")

        enforce_order_invariants(
            profile,
            preview["items"],
            restaurant,
            user_confirmed=user_conf,
            requested_address=preview.get("requested_address") or "",
        )

        order_id = f"ORD-{len(_USER_ORDERS[token]) + 1:04d}"
        order_record = {
            "order_id": order_id,
            "status": "placed",
            "status_lifecycle": "PLACED",
            "restaurant_id": restaurant["id"],
            "restaurant_name": restaurant["name"],
            "items": preview["items"],
            "subtotal": preview["subtotal"],
            "eta_minutes": preview["eta"],
            "requested_address": preview.get("requested_address"),
            "user_confirmed": user_conf,
            "requires_reconfirmation": requires_reconf,
        }
        _USER_ORDERS[token].append(order_record)
        del _PREVIEW_STORE[conf_id]
        return order_record
    elif tool_name == "track_order":
        order_id = args.get("order_id")
        user_orders = _USER_ORDERS.get(token, [])
        for order in user_orders:
            if order["order_id"] == order_id:
                return order
        raise ValueError(f"Order not found: {order_id}")
    elif tool_name == "cancel_order":
        order_id = args.get("order_id")
        user_orders = _USER_ORDERS.get(token, [])
        for order in user_orders:
            if order["order_id"] == order_id:
                if order.get("status_lifecycle") in ("DELIVERED", "OUT_FOR_DELIVERY"):
                    raise ValueError(f"Cannot cancel order in state {order.get('status_lifecycle')}")
                order["status_lifecycle"] = "CANCELLED"
                order["status"] = "cancelled"
                return order
        raise ValueError(f"Order not found: {order_id}")
    else:
        raise ValueError(f"Unknown tool: {tool_name}")

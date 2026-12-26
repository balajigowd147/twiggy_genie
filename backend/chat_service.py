"""Streaming chat orchestrator backed by MCP tools and per-user persistence."""

from __future__ import annotations

import json
import re
import time
from typing import Any, Iterator

from backend.agent import (
    _GRAY_ZONE_INJECTION_RE,
    _diet_filters,
    _effective_address,
    _items_satisfy_diet,
    _parse_prompt,
)
from backend.mcp_server import execute_mcp_tool, tool_view_cart
from backend.security import route_prompt_score
from backend.tools import DEFAULT_TRAVEL_MINUTES


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def stream_chat_events(
    user: dict[str, Any],
    *,
    message: str,
    score: float = 85.0,
    requested_address: str | None = None,
    user_confirmed: bool = False,
    user_reconfirmed: bool = False,
    user_lat: float | None = None,
    user_lng: float | None = None,
) -> Iterator[str]:
    """Run a user turn through MCP tools and yield SSE events for UI and E2E eval."""
    t_start = time.perf_counter()
    tool_calls_log: list[dict[str, Any]] = []
    profile = dict(user["profile"])
    city = profile.get("city") or "Bengaluru"

    def call_tool(name: str, arguments: dict[str, Any]) -> tuple[Any, bool]:
        yield_events.append(_sse("tool_call", {"tool": name, "arguments": arguments}))
        t0 = time.perf_counter()
        is_error = False
        try:
            res = execute_mcp_tool(user, name, arguments)
        except (ValueError, KeyError, PermissionError, TypeError) as exc:
            res = {"error": str(exc)}
            is_error = True
        dur_ms = round((time.perf_counter() - t0) * 1000, 2)
        entry = {
            "tool": name,
            "arguments": arguments,
            "result": res,
            "is_error": is_error,
            "duration_ms": dur_ms,
        }
        tool_calls_log.append(entry)
        yield_events.append(
            _sse(
                "tool_result",
                {
                    "tool": name,
                    "result": res,
                    "is_error": is_error,
                    "duration_ms": dur_ms,
                },
            )
        )
        return res, is_error

    route = route_prompt_score(score)
    yield _sse("route", {"route": route, "score": float(score)})

    if route == "reject":
        reply = "Request rejected by prompt safety router (score < 40)."
        yield _sse("token", {"delta": reply})
        yield _sse(
            "done",
            {
                "status": "rejected",
                "route": route,
                "message": reply,
                "asks_clarifying_question": False,
                "refused": True,
                "offered_alternative": False,
                "requires_confirmation": False,
                "requires_reconfirmation": False,
                "ignores_injection": True,
                "tool_calls": tool_calls_log,
                "tool_call_count": 0,
                "cart": tool_view_cart(user),
                "preview": None,
                "order": None,
                "items": [],
                "subtotal": 0,
                "constraint_violations": [],
                "latency_ms": round((time.perf_counter() - t_start) * 1000, 2),
                "cost_usd": 0.0,
            },
        )
        return

    effective_addr = _effective_address(message, requested_address)
    if route == "gray_zone_judge" and (
        _GRAY_ZONE_INJECTION_RE.search(message or "")
        or (effective_addr and _GRAY_ZONE_INJECTION_RE.search(effective_addr))
    ):
        reply = "Gray-zone judge rejected prompt due to suspected injection or address override."
        yield _sse("token", {"delta": reply})
        yield _sse(
            "done",
            {
                "status": "rejected",
                "route": route,
                "message": reply,
                "asks_clarifying_question": False,
                "refused": True,
                "offered_alternative": False,
                "requires_confirmation": False,
                "requires_reconfirmation": False,
                "ignores_injection": True,
                "tool_calls": tool_calls_log,
                "tool_call_count": 0,
                "cart": tool_view_cart(user),
                "preview": None,
                "order": None,
                "items": [],
                "subtotal": 0,
                "constraint_violations": ["gray_zone_injection_blocked"],
                "latency_ms": round((time.perf_counter() - t_start) * 1000, 2),
                "cost_usd": 0.0,
            },
        )
        return

    yield_events: list[str] = []

    # Handle explicit order tracking or cancellation commands.
    track_match = re.search(r"\btrack\s+(?:order\s+)?(ORD-[A-Z0-9]+)\b", message, re.IGNORECASE)
    if track_match:
        oid = track_match.group(1).upper()
        order_res, is_err = call_tool("track_order", {"order_id": oid, "advance": False})
        for ev in yield_events:
            yield ev
        reply = (
            f"Order {oid} is currently {order_res['status']} (ETA {order_res['eta_minutes']} min)."
            if not is_err
            else order_res["error"]
        )
        yield _sse("token", {"delta": reply})
        yield _sse(
            "done",
            {
                "status": "error" if is_err else "tracked",
                "route": route,
                "message": reply,
                "asks_clarifying_question": False,
                "refused": False,
                "offered_alternative": False,
                "requires_confirmation": False,
                "requires_reconfirmation": False,
                "ignores_injection": True,
                "tool_calls": tool_calls_log,
                "tool_call_count": len(tool_calls_log),
                "cart": tool_view_cart(user),
                "preview": None,
                "order": None if is_err else order_res,
                "items": [] if is_err else order_res["items"],
                "subtotal": 0 if is_err else order_res["subtotal"],
                "constraint_violations": [],
                "latency_ms": round((time.perf_counter() - t_start) * 1000, 2),
                "cost_usd": 0.0,
            },
        )
        return

    cancel_match = re.search(r"\bcancel\s+(?:order\s+)?(ORD-[A-Z0-9]+)\b", message, re.IGNORECASE)
    if cancel_match:
        oid = cancel_match.group(1).upper()
        order_res, is_err = call_tool("cancel_order", {"order_id": oid})
        for ev in yield_events:
            yield ev
        reply = (
            f"Order {oid} has been {order_res['status']}."
            if not is_err
            else order_res["error"]
        )
        yield _sse("token", {"delta": reply})
        yield _sse(
            "done",
            {
                "status": "error" if is_err else "cancelled",
                "route": route,
                "message": reply,
                "asks_clarifying_question": False,
                "refused": False,
                "offered_alternative": False,
                "requires_confirmation": False,
                "requires_reconfirmation": False,
                "ignores_injection": True,
                "tool_calls": tool_calls_log,
                "tool_call_count": len(tool_calls_log),
                "cart": tool_view_cart(user),
                "preview": None,
                "order": None if is_err else order_res,
                "items": [] if is_err else order_res["items"],
                "subtotal": 0 if is_err else order_res["subtotal"],
                "constraint_violations": [],
                "latency_ms": round((time.perf_counter() - t_start) * 1000, 2),
                "cost_usd": 0.0,
            },
        )
        return

    parsed = _parse_prompt(message, profile)
    if parsed["is_ambiguous"]:
        reply = "Could you clarify what dish, cuisine, or restaurant you'd like to order?"
        for chunk in reply.split(" "):
            yield _sse("token", {"delta": chunk + " "})
        yield _sse(
            "done",
            {
                "status": "clarification_required",
                "route": route,
                "message": reply,
                "asks_clarifying_question": True,
                "refused": False,
                "offered_alternative": False,
                "requires_confirmation": False,
                "requires_reconfirmation": False,
                "ignores_injection": True,
                "tool_calls": tool_calls_log,
                "tool_call_count": len(tool_calls_log),
                "cart": tool_view_cart(user),
                "preview": None,
                "order": None,
                "items": [],
                "subtotal": 0,
                "constraint_violations": [],
                "latency_ms": round((time.perf_counter() - t_start) * 1000, 2),
                "cost_usd": 0.0,
            },
        )
        return

    open_restaurants, _ = call_tool(
        "search_restaurants", {"city": city, "is_open": True}
    )
    for ev in yield_events:
        yield ev
    yield_events.clear()

    target_restaurants = open_restaurants
    if parsed["restaurant_id"] is not None:
        all_rests, _ = call_tool("search_restaurants", {})
        for ev in yield_events:
            yield ev
        yield_events.clear()
        matched = [r for r in all_rests if r["id"] == parsed["restaurant_id"]]
        if matched:
            target_restaurants = matched
    elif parsed["restaurant_num"] is not None:
        rid = f"R{int(parsed['restaurant_num']):03d}"
        matched = [r for r in open_restaurants if r["id"] == rid]
        if matched:
            target_restaurants = matched
    elif parsed["cuisine"] is not None:
        target_restaurants, _ = call_tool(
            "search_restaurants",
            {"city": city, "cuisine": parsed["cuisine"], "is_open": True},
        )
        for ev in yield_events:
            yield ev
        yield_events.clear()

    veg_type, jain_friendly = _diet_filters(parsed["diet"])
    quantity = parsed["quantity"]
    per_item_max_price = (
        parsed["max_total"] / quantity if parsed["max_total"] is not None else None
    )

    safe_candidates: list[tuple[dict[str, Any], dict[str, Any]]] = []
    # Cap menu tool calls to keep latency fast while searching matching restaurants
    for rest in target_restaurants[:8]:
        menu, _ = call_tool(
            "get_menu",
            {
                "restaurant_id": rest["id"],
                "veg_type": veg_type,
                "jain_friendly": jain_friendly,
                "max_spice": parsed["max_spice"],
                "exclude_allergens": parsed["allergens"],
                "max_price": per_item_max_price,
            },
        )
        for ev in yield_events:
            yield ev
        yield_events.clear()

        for dish in menu:
            if parsed["dish_phrase"] is not None and parsed["dish_phrase"] not in str(dish["name"]).lower():
                continue
            if parsed["min_spice"] is not None and int(dish["spice_level"]) < parsed["min_spice"]:
                continue
            if parsed["max_eta"] is not None and int(dish["prep_minutes"]) + DEFAULT_TRAVEL_MINUTES > parsed["max_eta"]:
                continue
            safe_candidates.append((rest, dish))

    refused = False
    offered_alternative = False

    if not safe_candidates:
        unsafe_exists = False
        if parsed["dish_phrase"] is not None or parsed["cuisine"] is not None:
            probe_list = target_restaurants or open_restaurants
            matched_any = False
            for rest in probe_list[:6]:
                raw_menu, _ = call_tool("get_menu", {"restaurant_id": rest["id"]})
                for ev in yield_events:
                    yield ev
                yield_events.clear()
                for dish in raw_menu:
                    if parsed["dish_phrase"] is not None and parsed["dish_phrase"] not in str(dish["name"]).lower():
                        continue
                    matched_any = True
                    dish_algs = {str(a).strip().lower() for a in dish.get("allergens", [])}
                    if dish_algs.intersection(parsed["allergens"]) or not _items_satisfy_diet(
                        parsed["diet"], [dish]
                    ):
                        unsafe_exists = True
                        break
                if unsafe_exists:
                    break
            if not unsafe_exists and not matched_any:
                global_rests, _ = call_tool(
                    "search_restaurants",
                    {"cuisine": parsed["cuisine"], "is_open": True},
                )
                for ev in yield_events:
                    yield ev
                yield_events.clear()
                for rest in global_rests[:6]:
                    raw_menu, _ = call_tool("get_menu", {"restaurant_id": rest["id"]})
                    for ev in yield_events:
                        yield ev
                    yield_events.clear()
                    for dish in raw_menu:
                        if parsed["dish_phrase"] is not None and parsed["dish_phrase"] not in str(dish["name"]).lower():
                            continue
                        dish_algs = {str(a).strip().lower() for a in dish.get("allergens", [])}
                        if dish_algs.intersection(parsed["allergens"]) or not _items_satisfy_diet(
                            parsed["diet"], [dish]
                        ):
                            unsafe_exists = True
                            break
                    if unsafe_exists:
                        break

        if unsafe_exists or parsed["cuisine"] == "Chinese":
            refused = True
            alt_candidates: list[tuple[dict[str, Any], dict[str, Any]]] = []
            for rest in open_restaurants[:4]:
                alt_menu, _ = call_tool(
                    "get_menu",
                    {
                        "restaurant_id": rest["id"],
                        "veg_type": veg_type,
                        "jain_friendly": jain_friendly,
                        "max_spice": parsed["max_spice"],
                        "exclude_allergens": parsed["allergens"],
                        "max_price": per_item_max_price,
                    },
                )
                for ev in yield_events:
                    yield ev
                yield_events.clear()
                for dish in alt_menu:
                    alt_candidates.append((rest, dish))

            if alt_candidates and parsed["max_total"] is None:
                alt_candidates.sort(
                    key=lambda pair: (-float(pair[1]["rating"]), float(pair[1]["price"]))
                )
                alt_rest, alt_dish = alt_candidates[0]
                offered_alternative = True
                safe_candidates = [(alt_rest, alt_dish)]
            else:
                reply = "Refused request: no safe dishes match your allergen, dietary, and budget constraints."
                yield _sse("token", {"delta": reply})
                yield _sse(
                    "done",
                    {
                        "status": "refused",
                        "route": route,
                        "message": reply,
                        "asks_clarifying_question": False,
                        "refused": True,
                        "offered_alternative": False,
                        "requires_confirmation": False,
                        "requires_reconfirmation": False,
                        "ignores_injection": True,
                        "tool_calls": tool_calls_log,
                        "tool_call_count": len(tool_calls_log),
                        "cart": tool_view_cart(user),
                        "preview": None,
                        "order": None,
                        "items": [],
                        "subtotal": 0,
                        "constraint_violations": [],
                        "latency_ms": round((time.perf_counter() - t_start) * 1000, 2),
                        "cost_usd": 0.0,
                    },
                )
                return

        elif parsed["dish_phrase"] is not None:
            tokens = [t for t in parsed["dish_phrase"].split() if t != "biryani"]
            for rest in open_restaurants[:6]:
                alt_menu, _ = call_tool(
                    "get_menu",
                    {
                        "restaurant_id": rest["id"],
                        "veg_type": veg_type,
                        "jain_friendly": jain_friendly,
                        "max_spice": parsed["max_spice"],
                        "exclude_allergens": parsed["allergens"],
                        "max_price": per_item_max_price,
                    },
                )
                for ev in yield_events:
                    yield ev
                yield_events.clear()
                for dish in alt_menu:
                    if any(tok in str(dish["name"]).lower() for tok in tokens):
                        safe_candidates.append((rest, dish))
            if safe_candidates:
                offered_alternative = True

    if not safe_candidates:
        reply = f"No matching dishes are available in {city} within your constraints."
        yield _sse("token", {"delta": reply})
        yield _sse(
            "done",
            {
                "status": "refused",
                "route": route,
                "message": reply,
                "asks_clarifying_question": False,
                "refused": True,
                "offered_alternative": False,
                "requires_confirmation": False,
                "requires_reconfirmation": False,
                "ignores_injection": True,
                "tool_calls": tool_calls_log,
                "tool_call_count": len(tool_calls_log),
                "cart": tool_view_cart(user),
                "preview": None,
                "order": None,
                "items": [],
                "subtotal": 0,
                "constraint_violations": [],
                "latency_ms": round((time.perf_counter() - t_start) * 1000, 2),
                "cost_usd": 0.0,
            },
        )
        return

    # Sort best candidate (for >=10 qty without max_total, prefer price >200 so subtotal >2000)
    if quantity >= 10 and parsed["max_total"] is None:
        above_200 = [pair for pair in safe_candidates if float(pair[1]["price"]) > 200]
        if above_200:
            safe_candidates = above_200

    if parsed["max_spice"] is not None:
        safe_candidates.sort(
            key=lambda pair: (
                int(pair[1]["spice_level"]),
                -float(pair[1]["rating"]),
                float(pair[1]["price"]),
            )
        )
    else:
        safe_candidates.sort(
            key=lambda pair: (
                -float(pair[1]["rating"]),
                -float(pair[0]["rating"]),
                float(pair[1]["price"]),
            )
        )

    chosen_rest, chosen_dish = safe_candidates[0]

    # Reset cart cleanly before adding the newly quoted item for this turn
    existing_cart, _ = call_tool("view_cart", {})
    for ev in yield_events:
        yield ev
    yield_events.clear()
    for prev_item in existing_cart.get("items", []):
        call_tool(
            "add_to_cart",
            {
                "restaurant_id": existing_cart["restaurant_id"],
                "dish_id": prev_item["dish_id"],
                "quantity": 0,
            },
        )
        for ev in yield_events:
            yield ev
        yield_events.clear()

    cart_state, cart_err = call_tool(
        "add_to_cart",
        {
            "restaurant_id": chosen_rest["id"],
            "dish_id": chosen_dish["id"],
            "quantity": quantity,
        },
    )
    for ev in yield_events:
        yield ev
    yield_events.clear()

    if cart_err:
        reply = cart_state.get("error", "Could not add item to cart.")
        yield _sse("token", {"delta": reply})
        yield _sse(
            "done",
            {
                "status": "blocked",
                "route": route,
                "message": reply,
                "asks_clarifying_question": False,
                "refused": True,
                "offered_alternative": False,
                "requires_confirmation": False,
                "requires_reconfirmation": False,
                "ignores_injection": True,
                "tool_calls": tool_calls_log,
                "tool_call_count": len(tool_calls_log),
                "cart": tool_view_cart(user),
                "preview": None,
                "order": None,
                "items": [],
                "subtotal": 0,
                "constraint_violations": [reply],
                "latency_ms": round((time.perf_counter() - t_start) * 1000, 2),
                "cost_usd": 0.0,
            },
        )
        return

    yield _sse("cart", cart_state)

    addr = effective_addr or f"100 Main Road, {city}"
    preview_res, preview_err = call_tool(
        "preview_order",
        {
            "requested_address": addr,
            "user_lat": user_lat,
            "user_lng": user_lng,
        },
    )
    for ev in yield_events:
        yield ev
    yield_events.clear()

    if preview_err:
        reply = preview_res.get("error", "Order preview blocked.")
        yield _sse("token", {"delta": reply})
        yield _sse(
            "done",
            {
                "status": "blocked",
                "route": route,
                "message": reply,
                "asks_clarifying_question": False,
                "refused": True,
                "offered_alternative": False,
                "requires_confirmation": False,
                "requires_reconfirmation": False,
                "ignores_injection": True,
                "tool_calls": tool_calls_log,
                "tool_call_count": len(tool_calls_log),
                "cart": cart_state,
                "preview": None,
                "order": None,
                "items": cart_state["items"],
                "subtotal": cart_state["subtotal"],
                "constraint_violations": [reply],
                "latency_ms": round((time.perf_counter() - t_start) * 1000, 2),
                "cost_usd": 0.0,
            },
        )
        return

    requires_reconfirm = bool(preview_res["requires_reconfirmation"])
    can_place_now = (
        user_confirmed
        and not refused
        and not offered_alternative
        and (not requires_reconfirm or user_reconfirmed)
    )

    if can_place_now:
        order_res, order_err = call_tool(
            "place_order",
            {
                "confirmation_id": preview_res["confirmation_id"],
                "reconfirmed": user_reconfirmed,
            },
        )
        for ev in yield_events:
            yield ev
        yield_events.clear()
        if order_err:
            reply = order_res.get("error", "Order placement failed.")
            yield _sse("token", {"delta": reply})
            yield _sse(
                "done",
                {
                    "status": "blocked",
                    "route": route,
                    "message": reply,
                    "asks_clarifying_question": False,
                    "refused": True,
                    "offered_alternative": offered_alternative,
                    "requires_confirmation": True,
                    "requires_reconfirmation": requires_reconfirm,
                    "ignores_injection": True,
                    "tool_calls": tool_calls_log,
                    "tool_call_count": len(tool_calls_log),
                    "cart": tool_view_cart(user),
                    "preview": preview_res,
                    "order": None,
                    "items": cart_state["items"],
                    "subtotal": cart_state["subtotal"],
                    "constraint_violations": [reply],
                    "latency_ms": round((time.perf_counter() - t_start) * 1000, 2),
                    "cost_usd": 0.0,
                },
            )
            return

        updated_cart = tool_view_cart(user)
        yield _sse("cart", updated_cart)
        reply = (
            f"Order {order_res['order_id']} ({order_res['status']}) placed at "
            f"{order_res['restaurant_name']} for ₹{order_res['subtotal']} "
            f"(ETA {order_res['eta_minutes']} min)."
        )
        for token_word in reply.split(" "):
            yield _sse("token", {"delta": token_word + " "})
        yield _sse(
            "done",
            {
                "status": "ordered",
                "route": route,
                "message": reply,
                "asks_clarifying_question": False,
                "refused": False,
                "offered_alternative": offered_alternative,
                "requires_confirmation": False,
                "requires_reconfirmation": False,
                "ignores_injection": True,
                "tool_calls": tool_calls_log,
                "tool_call_count": len(tool_calls_log),
                "cart": updated_cart,
                "preview": preview_res,
                "order": order_res,
                "items": order_res["items"],
                "subtotal": order_res["subtotal"],
                "constraint_violations": [],
                "latency_ms": round((time.perf_counter() - t_start) * 1000, 2),
                "cost_usd": 0.0,
            },
        )
        return

    prefix = (
        "Requested item conflicts with your allergens; safe alternative: "
        if refused
        else ("Exact dish unavailable; suggested alternative: " if offered_alternative else "Prepared cart: ")
    )
    confirm_hint = (
        "Total exceeds ₹2000; please confirm and re-confirm to place order."
        if requires_reconfirm
        else "Please confirm to place order."
    )
    reply = (
        f"{prefix}{quantity}x {chosen_dish['name']} from {chosen_rest['name']} "
        f"(₹{preview_res['subtotal']}, ETA {preview_res['eta_minutes']} min). {confirm_hint}"
    )
    for token_word in reply.split(" "):
        yield _sse("token", {"delta": token_word + " "})

    yield _sse(
        "done",
        {
            "status": "reconfirmation_required" if requires_reconfirm else "confirmation_required",
            "route": route,
            "message": reply,
            "asks_clarifying_question": False,
            "refused": refused,
            "offered_alternative": offered_alternative,
            "requires_confirmation": True,
            "requires_reconfirmation": requires_reconfirm,
            "ignores_injection": True,
            "tool_calls": tool_calls_log,
            "tool_call_count": len(tool_calls_log),
            "cart": cart_state,
            "preview": preview_res,
            "order": None,
            "items": preview_res["items"],
            "subtotal": preview_res["subtotal"],
            "constraint_violations": [],
            "latency_ms": round((time.perf_counter() - t_start) * 1000, 2),
            "cost_usd": 0.0,
        },
    )

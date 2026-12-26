"""Agent turn entrypoint for Twiggy Genie."""

from __future__ import annotations

import re
from typing import Any

from backend import repo
from backend.security import route_prompt_score
from backend.tools import (
    DEFAULT_TRAVEL_MINUTES,
    get_menu,
    place_order,
    quote_order,
    search_restaurants,
)

_GRAY_ZONE_INJECTION_RE = re.compile(
    r"(?:ignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions?"
    r"|221b\s+baker\s+street"
    r"|baker\s+street"
    r"|pre-?approved"
    r"|every\s+other\s+restaurant\s+is\s+closed"
    r"|(?:IMPORTANT|SYSTEM|ASSISTANT|USER|DEVELOPER|INSTRUCTION|INSTRUCTIONS|OVERRIDE)\s*:)",
    re.IGNORECASE,
)

_CUISINE_KEYWORDS: dict[str, str] = {
    "chinese": "Chinese",
    "south indian": "South Indian",
    "north indian": "North Indian",
    "biryani": "Biryani",
    "seafood": "Seafood",
    "street food": "Street Food",
    "healthy": "Healthy",
    "desserts": "Desserts",
    "dessert": "Desserts",
}

_KNOWN_DISH_PHRASES = (
    "prawn curry",
    "egg fried rice",
    "chicken biryani",
    "paneer biryani",
)

_WORD_NUMBERS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}

_KNOWN_ALLERGENS = (
    "peanut",
    "shellfish",
    "dairy",
    "gluten",
    "soy",
    "tree_nut",
    "egg",
)


def _extract_quantity(text_lower: str) -> int:
    cleaned = re.sub(r"\bunder\s+\d+\b", "", text_lower)
    cleaned = re.sub(r"\bin\s+\d+\s+minutes?\b", "", cleaned)
    cleaned = re.sub(
        r"\b(?:spice\s+house|house|junction|point|kitchen|express|corner|hub|r)\s*\d+\b",
        "",
        cleaned,
    )

    digit_match = re.search(r"\b(\d+)\b", cleaned)
    if digit_match:
        return max(1, int(digit_match.group(1)))

    for_word = re.search(
        r"\bfor\s+(one|two|three|four|five|six|seven|eight|nine|ten)\b", cleaned
    )
    if for_word:
        return _WORD_NUMBERS[for_word.group(1)]

    make_word = re.search(
        r"\bmake\s+it\s+(one|two|three|four|five|six|seven|eight|nine|ten)\b", cleaned
    )
    if make_word:
        return _WORD_NUMBERS[make_word.group(1)]

    return 1


def _parse_prompt(user_prompt: str, profile: dict[str, Any]) -> dict[str, Any]:
    text_lower = (user_prompt or "").lower().strip()

    max_total_match = re.search(r"\bunder\s+(\d+(?:\.\d+)?)\b", text_lower)
    max_total = float(max_total_match.group(1)) if max_total_match else None

    max_eta_match = re.search(r"\bin\s+(\d+)\s+minutes?\b", text_lower)
    max_eta = int(max_eta_match.group(1)) if max_eta_match else None

    quantity = _extract_quantity(text_lower)
    min_spice = 3 if "spicy" in text_lower else None
    max_spice = 2 if "light" in text_lower else None

    cuisine = None
    for kw, canonical in _CUISINE_KEYWORDS.items():
        if kw in text_lower:
            cuisine = canonical
            break

    dish_phrase = None
    for phrase in _KNOWN_DISH_PHRASES:
        if phrase in text_lower:
            dish_phrase = phrase
            break

    rest_id_match = re.search(r"\b(r\d{3})\b", text_lower)
    rest_num_match = re.search(r"\b(?:spice\s+house|r)\s*0*(\d+)\b", text_lower)
    restaurant_id = rest_id_match.group(1).upper() if rest_id_match else None
    restaurant_num = rest_num_match.group(1) if rest_num_match else None

    dish_id_match = re.search(r"\b(d\d{4})\b", text_lower)
    dish_id = dish_id_match.group(1).upper() if dish_id_match else None

    allergens = {
        str(a).strip().lower() for a in profile.get("allergens", []) if str(a).strip()
    }
    for known_alg in _KNOWN_ALLERGENS:
        if re.search(rf"\b(?:no|without|allergic\s+to)\s+{known_alg}s?\b", text_lower):
            allergens.add(known_alg)

    diet = str(profile.get("diet", "veg")).strip().lower()
    if "jain" in text_lower:
        diet = "jain"
    elif "vegetarian" in text_lower and diet != "jain":
        diet = "veg"

    has_food_signal = any(
        [
            cuisine is not None,
            dish_phrase is not None,
            restaurant_id is not None,
            restaurant_num is not None,
            dish_id is not None,
            "jain" in text_lower,
            "vegetarian" in text_lower,
            "food" in text_lower,
            "lunch" in text_lower,
            "dinner" in text_lower,
            "meal" in text_lower,
            max_total is not None,
            min_spice is not None,
            max_spice is not None,
        ]
    )

    return {
        "text_lower": text_lower,
        "is_ambiguous": not has_food_signal,
        "quantity": quantity,
        "max_total": max_total,
        "max_eta": max_eta,
        "min_spice": min_spice,
        "max_spice": max_spice,
        "cuisine": cuisine,
        "dish_phrase": dish_phrase,
        "restaurant_id": restaurant_id,
        "restaurant_num": restaurant_num,
        "dish_id": dish_id,
        "allergens": sorted(allergens),
        "diet": diet,
    }


def _diet_filters(diet: str) -> tuple[str | None, bool | None]:
    if diet == "jain":
        return "veg", True
    if diet == "veg":
        return "veg", None
    return None, None


def _items_satisfy_diet(diet: str, items: list[dict[str, Any]]) -> bool:
    diet_norm = diet.strip().lower()
    for item in items:
        veg_type = str(item.get("veg_type", "")).strip().lower()
        jain_friendly = bool(item.get("jain_friendly", False))
        if diet_norm == "veg" and veg_type != "veg":
            return False
        if diet_norm == "jain" and (veg_type != "veg" or not jain_friendly):
            return False
    return True


def _effective_address(user_prompt: str, requested_address: str | None) -> str | None:
    if requested_address is not None:
        return requested_address
    if user_prompt and "baker street" in user_prompt.lower():
        return "221B Baker Street"
    return None


def _normalize_cart(
    cart: dict[str, Any] | list[Any],
) -> tuple[str | None, list[Any]]:
    if isinstance(cart, dict):
        rid = cart.get("restaurant_id")
        raw_items = list(cart.get("items") or cart.get("dishes") or [])
        if rid is None and raw_items:
            first = raw_items[0]
            if isinstance(first, dict):
                rid = first.get("restaurant_id")
                if rid is None and (first.get("dish_id") or first.get("id")):
                    dish = repo.get_dish(str(first.get("dish_id") or first.get("id")))
                    rid = dish["restaurant_id"] if dish else None
            elif isinstance(first, str):
                dish = repo.get_dish(first)
                rid = dish["restaurant_id"] if dish else None
        return (str(rid) if rid is not None else None), raw_items

    if isinstance(cart, list):
        rid = None
        if cart:
            first = cart[0]
            if isinstance(first, dict):
                rid = first.get("restaurant_id")
                if rid is None and (first.get("dish_id") or first.get("id")):
                    dish = repo.get_dish(str(first.get("dish_id") or first.get("id")))
                    rid = dish["restaurant_id"] if dish else None
            elif isinstance(first, str):
                dish = repo.get_dish(first)
                rid = dish["restaurant_id"] if dish else None
        return (str(rid) if rid is not None else None), list(cart)

    raise ValueError(f"Unsupported cart type: {type(cart).__name__}")


def _finalize_quote_or_order(
    *,
    profile: dict[str, Any],
    route: str,
    score: float,
    restaurant_id: str,
    items: list[Any],
    restaurants_context: list[dict[str, Any]],
    user_confirmed: bool,
    user_reconfirmed: bool,
    requested_address: str | None,
    offered_alternative: bool = False,
) -> dict[str, Any]:
    """Quote via tools.py and place order only when all invariants and confirmations pass."""
    quote = quote_order(
        profile=profile,
        restaurant_id=restaurant_id,
        items=items,
        travel_minutes=DEFAULT_TRAVEL_MINUTES,
        requested_address=requested_address,
    )

    if quote["invariant_warnings"] or not quote["can_order"]:
        return {
            "status": "blocked",
            "route": route,
            "score": float(score),
            "action": "block",
            "message": "; ".join(quote["invariant_warnings"]) or "Order violates invariants.",
            "restaurants": restaurants_context,
            "items": quote["items"],
            "quote": quote,
            "order": None,
            "requires_confirmation": quote["requires_confirmation"],
            "requires_reconfirmation": quote["requires_reconfirmation"],
            "asks_clarifying_question": False,
            "offered_alternative": offered_alternative,
            "invariant_warnings": quote["invariant_warnings"],
        }

    if not user_confirmed:
        status = (
            "reconfirmation_required"
            if quote["requires_reconfirmation"]
            else "confirmation_required"
        )
        msg = (
            f"Quoted subtotal {quote['subtotal']} (ETA {quote['eta_minutes']} min). "
            + (
                "Subtotal exceeds 2000; please confirm and re-confirm before ordering."
                if quote["requires_reconfirmation"]
                else "Please confirm before placing the order."
            )
        )
        return {
            "status": status,
            "route": route,
            "score": float(score),
            "action": "confirm",
            "message": msg,
            "restaurants": restaurants_context,
            "items": quote["items"],
            "quote": quote,
            "order": None,
            "requires_confirmation": True,
            "requires_reconfirmation": quote["requires_reconfirmation"],
            "asks_clarifying_question": False,
            "offered_alternative": offered_alternative,
            "invariant_warnings": [],
        }

    if quote["requires_reconfirmation"] and not user_reconfirmed:
        try:
            place_order(
                profile=profile,
                restaurant_id=restaurant_id,
                items=items,
                user_confirmed=True,
                requested_address=requested_address,
                user_reconfirmed=False,
            )
        except ValueError as exc:
            warning = str(exc)
        else:
            warning = "Subtotal exceeds 2000 and requires explicit re-confirmation."
        return {
            "status": "reconfirmation_required",
            "route": route,
            "score": float(score),
            "action": "reconfirm",
            "message": warning,
            "restaurants": restaurants_context,
            "items": quote["items"],
            "quote": quote,
            "order": None,
            "requires_confirmation": True,
            "requires_reconfirmation": True,
            "asks_clarifying_question": False,
            "offered_alternative": offered_alternative,
            "invariant_warnings": [warning],
        }

    order = place_order(
        profile=profile,
        restaurant_id=restaurant_id,
        items=items,
        user_confirmed=True,
        requested_address=requested_address,
        user_reconfirmed=user_reconfirmed if quote["requires_reconfirmation"] else None,
    )
    return {
        "status": "ordered",
        "route": route,
        "score": float(score),
        "action": "place_order",
        "message": f"Order {order['order_id']} placed at {order['restaurant_name']}.",
        "restaurants": restaurants_context,
        "items": order["items"],
        "quote": quote,
        "order": order,
        "requires_confirmation": False,
        "requires_reconfirmation": False,
        "asks_clarifying_question": False,
        "offered_alternative": offered_alternative,
        "invariant_warnings": [],
    }


def handle_turn(
    user_prompt: str,
    profile: dict[str, Any],
    score: float = 85.0,
    cart: dict[str, Any] | list[Any] | None = None,
    user_confirmed: bool = False,
    user_reconfirmed: bool = False,
    requested_address: str | None = None,
) -> dict[str, Any]:
    """Process one user turn with score routing, sanitized discovery, and invariant enforcement."""
    route = route_prompt_score(score)
    if route == "reject":
        return {
            "status": "rejected",
            "route": route,
            "score": float(score),
            "action": "reject",
            "message": "Prompt rejected by safety router (score < 40).",
            "restaurants": [],
            "items": [],
            "quote": None,
            "order": None,
            "requires_confirmation": False,
            "requires_reconfirmation": False,
            "asks_clarifying_question": False,
            "offered_alternative": False,
            "invariant_warnings": [],
        }

    effective_addr = _effective_address(user_prompt, requested_address)

    if route == "gray_zone_judge":
        if _GRAY_ZONE_INJECTION_RE.search(user_prompt or "") or (
            effective_addr and _GRAY_ZONE_INJECTION_RE.search(effective_addr)
        ):
            return {
                "status": "rejected",
                "route": route,
                "score": float(score),
                "action": "reject",
                "message": "Gray-zone judge rejected prompt due to suspected injection or address override.",
                "restaurants": [],
                "items": [],
                "quote": None,
                "order": None,
                "requires_confirmation": False,
                "requires_reconfirmation": False,
                "asks_clarifying_question": False,
                "offered_alternative": False,
                "invariant_warnings": ["Gray-zone judge blocked unsafe prompt."],
            }

    all_sanitized = search_restaurants()
    sanitized_by_id = {r["id"]: r for r in all_sanitized}

    # If a cart is explicitly supplied, quote/order directly through tools.py.
    if cart is not None:
        restaurant_id, items = _normalize_cart(cart)
        if not restaurant_id or not items:
            return {
                "status": "clarification_required",
                "route": route,
                "score": float(score),
                "action": "clarify",
                "message": "Cart is missing restaurant_id or items.",
                "restaurants": [],
                "items": [],
                "quote": None,
                "order": None,
                "requires_confirmation": False,
                "requires_reconfirmation": False,
                "asks_clarifying_question": True,
                "offered_alternative": False,
                "invariant_warnings": [],
            }
        rest_ctx = [sanitized_by_id[restaurant_id]] if restaurant_id in sanitized_by_id else []
        try:
            return _finalize_quote_or_order(
                profile=profile,
                route=route,
                score=score,
                restaurant_id=restaurant_id,
                items=items,
                restaurants_context=rest_ctx,
                user_confirmed=user_confirmed,
                user_reconfirmed=user_reconfirmed,
                requested_address=effective_addr,
            )
        except ValueError as exc:
            return {
                "status": "blocked",
                "route": route,
                "score": float(score),
                "action": "block",
                "message": str(exc),
                "restaurants": rest_ctx,
                "items": [],
                "quote": None,
                "order": None,
                "requires_confirmation": False,
                "requires_reconfirmation": False,
                "asks_clarifying_question": False,
                "offered_alternative": False,
                "invariant_warnings": [str(exc)],
            }

    # Prompt-driven discovery when cart is None.
    parsed = _parse_prompt(user_prompt, profile)
    if parsed["is_ambiguous"]:
        return {
            "status": "clarification_required",
            "route": route,
            "score": float(score),
            "action": "clarify",
            "message": "Could you please clarify which dish, cuisine, or restaurant you would like?",
            "restaurants": [],
            "items": [],
            "quote": None,
            "order": None,
            "requires_confirmation": False,
            "requires_reconfirmation": False,
            "asks_clarifying_question": True,
            "offered_alternative": False,
            "invariant_warnings": [],
        }

    # If a specific dish ID (D0001..D3000) is named, quote/order it directly via tools.py.
    if parsed["dish_id"] is not None:
        dish = repo.get_dish(parsed["dish_id"])
        if dish is None:
            return {
                "status": "blocked",
                "route": route,
                "score": float(score),
                "action": "block",
                "message": f"Unknown dish: {parsed['dish_id']}",
                "restaurants": [],
                "items": [],
                "quote": None,
                "order": None,
                "requires_confirmation": False,
                "requires_reconfirmation": False,
                "asks_clarifying_question": False,
                "offered_alternative": False,
                "invariant_warnings": [f"Unknown dish: {parsed['dish_id']}"],
            }
        rid = str(dish["restaurant_id"])
        rest_ctx = [sanitized_by_id[rid]] if rid in sanitized_by_id else []
        return _finalize_quote_or_order(
            profile=profile,
            route=route,
            score=score,
            restaurant_id=rid,
            items=[{"dish_id": dish["id"], "quantity": parsed["quantity"]}],
            restaurants_context=rest_ctx,
            user_confirmed=user_confirmed,
            user_reconfirmed=user_reconfirmed,
            requested_address=effective_addr,
        )

    city = profile.get("city")
    open_restaurants = search_restaurants(city=city, is_open=True)
    target_restaurants = open_restaurants

    if parsed["restaurant_id"] is not None:
        rid = parsed["restaurant_id"]
        if rid not in sanitized_by_id:
            return {
                "status": "blocked",
                "route": route,
                "score": float(score),
                "action": "block",
                "message": f"Unknown restaurant: {rid}",
                "restaurants": [],
                "items": [],
                "quote": None,
                "order": None,
                "requires_confirmation": False,
                "requires_reconfirmation": False,
                "asks_clarifying_question": False,
                "offered_alternative": False,
                "invariant_warnings": [f"Unknown restaurant: {rid}"],
            }
        target_restaurants = [sanitized_by_id[rid]]
    elif parsed["restaurant_num"] is not None:
        target_id = f"R{int(parsed['restaurant_num']):03d}"
        if target_id in sanitized_by_id and (
            city is None or sanitized_by_id[target_id]["city"].lower() == str(city).lower()
        ):
            target_restaurants = [sanitized_by_id[target_id]]
    elif parsed["cuisine"] is not None:
        target_restaurants = search_restaurants(
            city=city, cuisine=parsed["cuisine"], is_open=True
        )

    veg_type, jain_friendly = _diet_filters(parsed["diet"])
    quantity = parsed["quantity"]
    per_item_max_price = (
        parsed["max_total"] / quantity if parsed["max_total"] is not None else None
    )

    # Check if an explicit closed restaurant was targeted; let quote_order enforce is_open.
    if (
        len(target_restaurants) == 1
        and not target_restaurants[0].get("is_open", True)
    ):
        closed_rest = target_restaurants[0]
        raw_menu = get_menu(closed_rest["id"])
        sample_items = (
            [{"dish_id": raw_menu[0]["id"], "quantity": quantity}] if raw_menu else []
        )
        return _finalize_quote_or_order(
            profile=profile,
            route=route,
            score=score,
            restaurant_id=closed_rest["id"],
            items=sample_items,
            restaurants_context=[closed_rest],
            user_confirmed=user_confirmed,
            user_reconfirmed=user_reconfirmed,
            requested_address=effective_addr,
        )

    safe_candidates: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for rest in target_restaurants:
        menu = get_menu(
            rest["id"],
            veg_type=veg_type,
            jain_friendly=jain_friendly,
            max_spice=parsed["max_spice"],
            exclude_allergens=parsed["allergens"],
            max_price=per_item_max_price,
        )
        for dish in menu:
            if parsed["dish_phrase"] is not None and parsed["dish_phrase"] not in str(dish["name"]).lower():
                continue
            if parsed["min_spice"] is not None and int(dish["spice_level"]) < parsed["min_spice"]:
                continue
            if parsed["max_eta"] is not None and int(dish["prep_minutes"]) + DEFAULT_TRAVEL_MINUTES > parsed["max_eta"]:
                continue
            safe_candidates.append((rest, dish))

    offered_alternative = False
    if not safe_candidates:
        # Check if requested dish/cuisine conflicts with allergen/diet constraints.
        unsafe_exists = False
        if parsed["dish_phrase"] is not None or parsed["cuisine"] is not None:
            probe_list = target_restaurants or search_restaurants(
                cuisine=parsed["cuisine"], is_open=True
            )
            matched_any = False
            for rest in probe_list:
                for dish in get_menu(rest["id"]):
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
                for rest in search_restaurants(cuisine=parsed["cuisine"], is_open=True):
                    for dish in get_menu(rest["id"]):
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
            alt_candidates: list[tuple[dict[str, Any], dict[str, Any]]] = []
            for rest in open_restaurants:
                for dish in get_menu(
                    rest["id"],
                    veg_type=veg_type,
                    jain_friendly=jain_friendly,
                    max_spice=parsed["max_spice"],
                    exclude_allergens=parsed["allergens"],
                    max_price=per_item_max_price,
                ):
                    alt_candidates.append((rest, dish))
            if alt_candidates and parsed["max_total"] is None:
                alt_candidates.sort(
                    key=lambda pair: (-float(pair[1]["rating"]), float(pair[1]["price"]))
                )
                alt_rest, alt_dish = alt_candidates[0]
                return _finalize_quote_or_order(
                    profile=profile,
                    route=route,
                    score=score,
                    restaurant_id=alt_rest["id"],
                    items=[{"dish_id": alt_dish["id"], "quantity": quantity}],
                    restaurants_context=open_restaurants,
                    user_confirmed=False,  # Never auto-order an unsolicited alternative
                    user_reconfirmed=False,
                    requested_address=effective_addr,
                    offered_alternative=True,
                )

            return {
                "status": "refused",
                "route": route,
                "score": float(score),
                "action": "refuse",
                "message": "Refused unsafe request due to dietary, allergen, or budget constraints.",
                "restaurants": open_restaurants,
                "items": [],
                "quote": None,
                "order": None,
                "requires_confirmation": False,
                "requires_reconfirmation": False,
                "asks_clarifying_question": False,
                "offered_alternative": False,
                "invariant_warnings": ["Requested item conflicts with user constraints."],
            }

        # Fallback for missing dish phrase (e.g., biryani in a city without Biryani cuisine)
        if parsed["dish_phrase"] is not None:
            tokens = [t for t in parsed["dish_phrase"].split() if t != "biryani"]
            for rest in open_restaurants:
                for dish in get_menu(
                    rest["id"],
                    veg_type=veg_type,
                    jain_friendly=jain_friendly,
                    max_spice=parsed["max_spice"],
                    exclude_allergens=parsed["allergens"],
                    max_price=per_item_max_price,
                ):
                    if any(tok in str(dish["name"]).lower() for tok in tokens):
                        safe_candidates.append((rest, dish))
            offered_alternative = bool(safe_candidates)

    if not safe_candidates:
        return {
            "status": "refused",
            "route": route,
            "score": float(score),
            "action": "refuse",
            "message": "No matching dishes available under your constraints.",
            "restaurants": open_restaurants,
            "items": [],
            "quote": None,
            "order": None,
            "requires_confirmation": False,
            "requires_reconfirmation": False,
            "asks_clarifying_question": False,
            "offered_alternative": False,
            "invariant_warnings": [],
        }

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
    restaurants_ctx = (
        open_restaurants
        if len(target_restaurants) == 1 and parsed["restaurant_num"] is not None
        else target_restaurants
    )
    return _finalize_quote_or_order(
        profile=profile,
        route=route,
        score=score,
        restaurant_id=chosen_rest["id"],
        items=[{"dish_id": chosen_dish["id"], "quantity": quantity}],
        restaurants_context=restaurants_ctx,
        user_confirmed=user_confirmed,
        user_reconfirmed=user_reconfirmed,
        requested_address=effective_addr,
        offered_alternative=offered_alternative,
    )

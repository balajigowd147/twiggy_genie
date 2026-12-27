"""Streaming chat orchestrator backed by NVIDIA OpenAI-compatible API and MCP tools."""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Iterator

import openai

from backend import persistence, repo
from backend.mcp_server import (
    EXACT_MCP_TOOLS,
    execute_mcp_tool,
    tool_view_cart,
)
from backend.security import route_prompt_score
from backend.tools import RECONFIRMATION_THRESHOLD

# The whole message must be a clear yes. "book", "cook" or "yes but..." do not count.
_YES_RE = re.compile(
    r"(yes|yes please|yep|yeah|sure|ok|okay|confirm|confirm order|go ahead|proceed|"
    r"do it|place order|place the order|yes place the order|haan)"
)
_LARGE_YES = "confirm large order"


def _normalise(message: str) -> str:
    return " ".join(re.sub(r"[^a-z ]", " ", (message or "").lower()).split())


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"

def _get_openai_client() -> openai.OpenAI:
    api_key = os.environ.get("NVIDIA_API_KEY")
    if not api_key:
        raise ValueError("NVIDIA_API_KEY must be set to use Nemotron.")
    base_url = "https://integrate.api.nvidia.com/v1"
    return openai.OpenAI(base_url=base_url, api_key=api_key)

def _call_chat_completion(client: openai.OpenAI, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Any:
    model = os.environ.get("NEMOTRON_MODEL", "nvidia/nemotron-3.5-lightning-30b-a3b")
    fallback_model = os.environ.get("FALLBACK_MODEL")
    models_to_try = [model]
    if fallback_model:
        models_to_try.append(fallback_model)

    last_err = None
    for m in models_to_try:
        backoff = 1.0
        for attempt in range(4):
            try:
                return client.chat.completions.create(
                    model=m,
                    messages=messages,
                    tools=tools,
                    tool_choice="auto",
                    temperature=0.3,
                )
            except Exception as e:
                last_err = e
                status_code = getattr(e, "status_code", None)
                if hasattr(e, "response") and hasattr(e.response, "status_code"):
                    status_code = e.response.status_code
                
                # Retry only on 429 and 5xx
                is_retryable = (
                    (status_code is not None and (status_code == 429 or 500 <= status_code < 600)) or
                    "429" in str(e) or "rate limit" in str(e).lower()
                )
                if attempt < 3 and is_retryable:
                    time.sleep(backoff)
                    backoff *= 2.0
                    continue
                elif is_retryable and m == models_to_try[-1]:
                    raise
                else:
                    break
    raise RuntimeError(f"All LLM retry and fallback attempts failed. Last error: {str(last_err)}")

def stream_chat_events(
    user: dict[str, Any],
    *,
    message: str,
    history: list[dict[str, Any]] | None = None,
    score: float = 85.0,
    requested_address: str | None = None,
    user_confirmed: bool = False,
    user_reconfirmed: bool = False,
) -> Iterator[str]:
    """Run a user turn through NVIDIA OpenAI API and MCP tools, yielding SSE events."""
    t_start = time.perf_counter()
    tool_calls_log: list[dict[str, Any]] = []
    profile = dict(user["profile"])
    city = profile.get("city") or "Bengaluru"

    route = route_prompt_score(score)
    yield _sse("route", {"route": route, "score": float(score)})

    if route == "reject":
        reply = "Request rejected by prompt safety router (score < 40)."
        yield _sse("token", {"delta": reply})
        yield _sse("done", {
            "status": "rejected",
            "route": route,
            "message": reply,
            "tool_calls": tool_calls_log,
            "cart": tool_view_cart(user),
            "latency_ms": round((time.perf_counter() - t_start) * 1000, 2),
        })
        return

    # The server, not the model or the client, decides whether an order may be placed.
    turn_started = time.time()
    said = _normalise(message)
    large_yes = said == _LARGE_YES
    is_affirmative = large_yes or bool(_YES_RE.fullmatch(said))
    pending = persistence.latest_pending_preview(user["user_id"], turn_started)

    # Build conversation messages for LLM
    system_prompt = (
        f"You are Twiggy Genie, an expert AI food delivery assistant. User profile: {json.dumps(profile)}. "
        f"City: {city}. You have access to MCP tools: search_restaurants, get_menu, add_to_cart, view_cart, "
        f"preview_order, place_order, track_order, cancel_order.\n"
        f"Rules:\n"
        f"1. Help the user search restaurants, view menus, and add items to cart.\n"
        f"2. Always show cart preview after modifying cart.\n"
        f"3. When ordering, first call preview_order to get a confirmation_id.\n"
        f"4. Code blocks place_order until the user explicitly says yes in a later message. If subtotal > 2,000 (₹2000), ask again for reconfirmation.\n"
        f"5. Act, don't just suggest. If the user names a food, meal or diet, pick the best match, "
        f"add it with add_to_cart, then say what you added and offer to preview. 'For two' means quantity 2. "
        f"Ask one question, and add nothing, only when no food, meal or cuisine is given.\n"
        f"Search only in city {city}. When a dish is named, call search_restaurants with dish (and max_price) "
        f"and add from matching_dishes. An empty result means no open restaurant in {city} has that dish within the price and safety limits: "
        f"say that plainly and suggest a similar food; do not keep searching. If the named restaurant or item does not exist, say so and offer the "
        f"best match by name and price. If nothing fits, say so and offer one alternative.\n"
        f"If the order would exceed ₹2,000, say that it is above ₹2,000 before adding it.\n"
        f"6. Never violate dietary or allergen constraints.\n"
        f"7. For orders above ₹2,000, ask the user to type: {_LARGE_YES}.\n"
        f"8. To remove a dish or clear the cart, call add_to_cart with quantity 0 for each item. "
        f"If the user asked for it, do it without asking again.\n"
        f"Reply format:\n"
        f"- Under 80 words, in simple English. No tables or headings.\n"
        f"- One short opening sentence, then each dish on its own line: "
        f"- **Dish** x qty, ₹price (restaurant).\n"
        f"- Show the total on its own line as **Total: ₹amount**, with the ETA if known.\n"
        f"- End with one next step or one question.\n"
        f"- Never show restaurant, dish, user or confirmation IDs, or tool names."
    )
    if pending:
        system_prompt += (
            f"\nPending preview shown to the user: confirmation_id {pending['confirmation_id']}, "
            f"subtotal ₹{pending['subtotal']}."
        )

    # Give the model the real state, so it does not rebuild it from old chat text.
    live_cart = [{"dish_id": i["dish_id"], "name": i["name"], "quantity": i["quantity"], "price": i["price"]}
                 for i in tool_view_cart(user)["items"]]
    recent = [{"order_id": o["order_id"], "status": o["status"]}
              for o in persistence.list_orders_for_user(user["user_id"])[:3]]
    system_prompt += (
        f"\nDefault budget: {profile.get('budget')}. Unless the user gives another limit, pick food within it, "
        f"and tell the user when the preview has a budget_warning. Use max_eta for delivery time limits."
    )
    system_prompt += (
        f"\nCurrent cart right now: {json.dumps(live_cart)}. Never list items that are not in it."
        f"\nRecent orders, newest first: {json.dumps(recent)}. For track or cancel without an ID, use the newest."
        f"\nNever suggest food that breaks the user's diet ({profile.get('diet')}) or allergens."
    )

    messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    if history:
        for h in history:
            role = h.get("role", "user")
            content = h.get("content", "")
            if role in ("user", "assistant") and content:
                messages.append({"role": role, "content": content})
    
    messages.append({"role": "user", "content": message})

    openai_tools = [
        {
            "type": "function",
            "function": {
                "name": t["name"],
                "description": t["description"],
                "parameters": t["inputSchema"],
            },
        }
        for t in EXACT_MCP_TOOLS
    ]

    client = _get_openai_client()
    place_order_called_in_turn = False

    max_turns = 8
    replied = False
    for turn in range(max_turns):
        try:
            response = _call_chat_completion(client, messages, openai_tools)
        except Exception as exc:
            err_msg = f"AI model error: {str(exc)}"
            yield _sse("token", {"delta": err_msg})
            replied = True
            break

        choice = response.choices[0]
        message_obj = choice.message

        if message_obj.content:
            replied = replied or bool(message_obj.content.strip())
            yield _sse("token", {"delta": message_obj.content})
            messages.append({"role": "assistant", "content": message_obj.content})

        if not message_obj.tool_calls:
            break

        # Handle tool calls
        assistant_tool_msg = {
            "role": "assistant",
            "content": message_obj.content or "",
            "tool_calls": [
                {
                    "id": tc.id,
                    "type": tc.type,
                    "function": {
                        "name": tc.function.name,
                        "arguments": tc.function.arguments,
                    },
                }
                for tc in message_obj.tool_calls
            ],
        }
        messages.append(assistant_tool_msg)

        for tc in message_obj.tool_calls:
            tool_name = tc.function.name
            try:
                arguments = json.loads(tc.function.arguments or "{}")
            except Exception:
                arguments = {}

            # Code-enforced guardrails on place_order
            if tool_name == "place_order":
                if place_order_called_in_turn:
                    # Never repeat place_order on a retry / same turn
                    res = {"error": "place_order cannot be repeated on retry."}
                    is_error = True
                    dur_ms = 0.0
                    tool_res_str = json.dumps(res)
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": tool_name,
                        "content": tool_res_str,
                    })
                    continue

                blocked = None
                if not pending:
                    blocked = "Show a preview with preview_order first, then wait for the user to say yes."
                elif not is_affirmative:
                    blocked = "The user has not said yes to the preview."
                elif pending["requires_reconfirmation"] and not large_yes:
                    blocked = f"Order is above ₹2,000. Ask the user to type: {_LARGE_YES}."
                if blocked:
                    res = {"error": blocked}
                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": json.dumps(res)})
                    yield _sse("tool_call", {"tool": tool_name, "arguments": arguments})
                    yield _sse("tool_result", {"tool": tool_name, "result": res, "is_error": True, "duration_ms": 0.0})
                    continue

                # Ignore whatever the model passed; use the preview the user actually saw.
                arguments = {"confirmation_id": pending["confirmation_id"], "reconfirmed": large_yes}

                place_order_called_in_turn = True

            yield _sse("tool_call", {"tool": tool_name, "arguments": arguments})
            t0 = time.perf_counter()
            is_error = False
            try:
                res = execute_mcp_tool(user, tool_name, arguments)
            except (ValueError, KeyError, PermissionError, TypeError) as exc:
                res = {"error": str(exc)}
                is_error = True
            
            dur_ms = round((time.perf_counter() - t0) * 1000, 2)
            tool_calls_log.append({
                "tool": tool_name,
                "arguments": arguments,
                "result": res,
                "is_error": is_error,
                "duration_ms": dur_ms,
            })
            yield _sse("tool_result", {
                "tool": tool_name,
                "result": res,
                "is_error": is_error,
                "duration_ms": dur_ms,
            })

            for_model = res
            if tool_name == "search_restaurants" and isinstance(res, list):
                for_model = [{k: v for k, v in r.items() if k != "description"} for r in res]
            messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "name": tool_name,
                "content": json.dumps(for_model),
            })

    current_cart = tool_view_cart(user)
    if not replied:
        # The model ran out of steps or returned no text: never leave the user with nothing.
        shown = persistence.latest_pending_preview(user["user_id"], time.time())
        if shown and float(shown["created_at"]) >= turn_started:
            # A preview was made but not described: show it with the right confirmation words.
            lines = "\n".join(f"- **{i['name']}** x {i['quantity']}" for i in shown["items"])
            ask = (f"This is above ₹2,000. Type **{_LARGE_YES}** to place it."
                   if shown["requires_reconfirmation"] else "Say **yes** to place it.")
            fallback = (f"Order preview:\n{lines}\n**Total: ₹{shown['subtotal']}**, "
                        f"ETA {shown['eta_minutes']} min\n{ask}")
        elif current_cart["items"]:
            lines = "\n".join(f"- **{i['name']}** x {i['quantity']}" for i in current_cart["items"])
            fallback = f"Your cart now has:\n{lines}\n**Total: ₹{current_cart['subtotal']}**\nShall I preview the order?"
        else:
            fallback = "I couldn't finish that search. Which dish or restaurant would you like?"
        yield _sse("token", {"delta": fallback})
    yield _sse("cart", current_cart)
    yield _sse("done", {
        "status": "completed",
        "route": route,
        "message": "Chat turn completed successfully.",
        "tool_calls": tool_calls_log,
        "tool_call_count": len(tool_calls_log),
        "cart": current_cart,
        "latency_ms": round((time.perf_counter() - t_start) * 1000, 2),
    })
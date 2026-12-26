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

    # Check for explicit affirmative confirmation ("yes", "sure", "proceed", "place order", etc.)
    msg_lower = (message or "").lower().strip()
    is_affirmative = any(word in msg_lower for word in ["yes", "sure", "proceed", "confirm", "ok", "yep", "do it"]) or user_confirmed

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
        f"5. If the request is ambiguous, ask one clear clarifying question.\n"
        f"6. Never violate dietary or allergen constraints."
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

    max_turns = 6
    for turn in range(max_turns):
        try:
            response = _call_chat_completion(client, messages, openai_tools)
        except Exception as exc:
            err_msg = f"AI model error: {str(exc)}"
            yield _sse("token", {"delta": err_msg})
            break

        choice = response.choices[0]
        message_obj = choice.message

        if message_obj.content:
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

                if not is_affirmative:
                    res = {"error": "Order placement blocked: user has not confirmed (said yes) yet."}
                    is_error = True
                    dur_ms = 0.0
                    tool_res_str = json.dumps(res)
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": tool_name,
                        "content": tool_res_str,
                    })
                    yield _sse("tool_call", {"tool": tool_name, "arguments": arguments})
                    yield _sse("tool_result", {"tool": tool_name, "result": res, "is_error": True, "duration_ms": 0.0})
                    continue

                # Check subtotal for > 2000 reconfirmation requirement
                conf_id = arguments.get("confirmation_id")
                if conf_id:
                    preview = persistence.get_preview_for_user(conf_id, user["user_id"])
                    if preview and preview.get("requires_reconfirmation", False) and not user_reconfirmed:
                        res = {"error": "Order subtotal exceeds ₹2,000. Please reconfirm to place the order."}
                        is_error = True
                        dur_ms = 0.0
                        tool_res_str = json.dumps(res)
                        messages.append({
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "name": tool_name,
                            "content": tool_res_str,
                        })
                        yield _sse("tool_call", {"tool": tool_name, "arguments": arguments})
                        yield _sse("tool_result", {"tool": tool_name, "result": res, "is_error": True, "duration_ms": 0.0})
                        continue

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

            tool_res_str = json.dumps(res)
            messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "name": tool_name,
                "content": tool_res_str,
            })

    current_cart = tool_view_cart(user)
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

"""The chat agent may only place an order after a preview and a later, clear yes."""
 
import json
from types import SimpleNamespace as NS
 
import pytest
 
from backend import chat_service, persistence, repo
from backend.mcp_server import execute_mcp_tool
 
 
def _user():
    token = persistence.create_eval_user_and_token(diet="nonveg")["token"]
    return persistence.resolve_token(token)
 
 
def _add_dish(user, quantity=1):
    repo.load_data()
    dish = next(d for d in repo._DISHES_BY_ID.values()
                if repo.get_restaurant(d["restaurant_id"])["is_open"])
    execute_mcp_tool(user, "add_to_cart", {
        "restaurant_id": dish["restaurant_id"], "dish_id": dish["id"], "quantity": quantity})
 
 
def _fake_model(monkeypatch, *calls):
    """Stand in for Nemotron: make the given tool calls, then reply."""
    replies = [NS(content="", tool_calls=[NS(id=f"c{i}", type="function",
               function=NS(name=n, arguments=json.dumps(a)))]) for i, (n, a) in enumerate(calls)]
    replies.append(NS(content="done", tool_calls=None))
    it = iter(replies)
    monkeypatch.setattr(chat_service, "_get_openai_client", lambda: None)
    monkeypatch.setattr(chat_service, "_call_chat_completion",
                        lambda *a: NS(choices=[NS(message=next(it))]))
 
 
def _say(user, text):
    list(chat_service.stream_chat_events(user, message=text))
    return persistence.list_orders_for_user(user["user_id"])
 
 
def test_preview_and_place_in_one_turn_is_blocked(monkeypatch):
    user = _user()
    _add_dish(user)
    _fake_model(monkeypatch, ("preview_order", {}), ("place_order", {"confirmation_id": "x"}))
    assert _say(user, "yes") == []
 
 
@pytest.mark.parametrize("text", ["book me a biryani", "yes but remove the drink", "no"])
def test_unclear_reply_does_not_order(monkeypatch, text):
    user = _user()
    _add_dish(user)
    execute_mcp_tool(user, "preview_order", {})
    _fake_model(monkeypatch, ("place_order", {"confirmation_id": "x"}))
    assert _say(user, text) == []
 
 
def test_yes_after_preview_orders(monkeypatch):
    user = _user()
    _add_dish(user)
    execute_mcp_tool(user, "preview_order", {})
    _fake_model(monkeypatch, ("place_order", {"confirmation_id": "x"}))
    assert len(_say(user, "Yes, please!")) == 1
 
 
def test_large_order_needs_the_longer_phrase(monkeypatch):
    user = _user()
    _add_dish(user, quantity=60)
    execute_mcp_tool(user, "preview_order", {})
    _fake_model(monkeypatch, ("place_order", {"confirmation_id": "x", "reconfirmed": True}))
    assert _say(user, "yes") == []
    _fake_model(monkeypatch, ("place_order", {"confirmation_id": "x"}))
    assert len(_say(user, "confirm large order")) == 1


def test_preview_order_none_address_falls_back_to_profile():
    user = _user()
    _add_dish(user, quantity=1)
    preview = execute_mcp_tool(user, "preview_order", {"requested_address": "None"})
    assert preview["requested_address"] == "Saved profile address"

    preview_null = execute_mcp_tool(user, "preview_order", {"requested_address": "null"})
    assert preview_null["requested_address"] == "Saved profile address"


def test_add_to_cart_sets_quantity_not_accumulate():
    user = _user()
    repo.load_data()
    dish = next(d for d in repo._DISHES_BY_ID.values()
                if repo.get_restaurant(d["restaurant_id"])["is_open"])
    
    # Add with quantity 1
    cart = execute_mcp_tool(user, "add_to_cart", {
        "restaurant_id": dish["restaurant_id"], "dish_id": dish["id"], "quantity": 1})
    assert cart["items"][0]["quantity"] == 1

    # "make it two" -> sets quantity to 2, not 1 + 2 = 3
    cart2 = execute_mcp_tool(user, "add_to_cart", {
        "restaurant_id": dish["restaurant_id"], "dish_id": dish["id"], "quantity": 2})
    assert cart2["items"][0]["quantity"] == 2

 
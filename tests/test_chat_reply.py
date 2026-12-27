import json
from types import SimpleNamespace as NS

from backend import chat_service, persistence


def test_empty_model_reply_still_answers_user(monkeypatch):
    token = persistence.create_eval_user_and_token(diet="veg")["token"]
    user = persistence.resolve_token(token)
    monkeypatch.setattr(chat_service, "_get_openai_client", lambda: None)
    monkeypatch.setattr(chat_service, "_call_chat_completion",
                        lambda *a: NS(choices=[NS(message=NS(content="", tool_calls=None))]))
    events = list(chat_service.stream_chat_events(user, message="dessert"))
    tokens = [json.loads(e.split("data: ", 1)[1])["delta"] for e in events if e.startswith("event: token")]
    assert tokens and "?" in tokens[0]

def test_silent_large_preview_is_shown_with_warning(monkeypatch):
    from backend import repo
    from backend.mcp_server import execute_mcp_tool

    token = persistence.create_eval_user_and_token(diet="nonveg")["token"]
    user = persistence.resolve_token(token)
    repo.load_data()
    dish = next(d for d in repo._DISHES_BY_ID.values()
                if repo.get_restaurant(d["restaurant_id"])["is_open"])
    execute_mcp_tool(user, "add_to_cart", {
        "restaurant_id": dish["restaurant_id"], "dish_id": dish["id"], "quantity": 60})
    call = NS(id="c1", type="function", function=NS(name="preview_order", arguments="{}"))
    replies = iter([NS(content="", tool_calls=[call]), NS(content="", tool_calls=None)])
    monkeypatch.setattr(chat_service, "_get_openai_client", lambda: None)
    monkeypatch.setattr(chat_service, "_call_chat_completion",
                        lambda *a: NS(choices=[NS(message=next(replies))]))
    events = list(chat_service.stream_chat_events(user, message="preview"))
    text = "".join(json.loads(e.split("data: ", 1)[1])["delta"]
                   for e in events if e.startswith("event: token"))
    assert "Order preview" in text and "confirm large order" in text

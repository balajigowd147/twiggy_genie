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
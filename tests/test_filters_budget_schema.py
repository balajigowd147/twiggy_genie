from fastapi.testclient import TestClient
from jsonschema import validate

from backend import persistence, repo
from backend.api import app
from backend.mcp_server import OUTPUT_SCHEMAS, execute_mcp_tool

client = TestClient(app)


def _user(budget=500):
    token = persistence.create_eval_user_and_token(diet="nonveg", budget=budget)["token"]
    return persistence.resolve_token(token)


def _check(user, tool, args):
    result = execute_mcp_tool(user, tool, args)
    wrapped = {"results": result} if isinstance(result, list) else result
    validate(wrapped, OUTPUT_SCHEMAS[tool])
    return result


def test_filters_on_rest_api():
    rows = client.get("/restaurants", params={"city": "Bengaluru", "min_rating": 4, "max_eta": 40, "veg": True}).json()
    assert rows
    assert all(r["rating"] >= 4 and r["eta_minutes"] <= 40 for r in rows)


def test_every_tool_matches_its_output_schema_and_budget_warns():
    user = _user(budget=100)
    repo.load_data()
    dish = next(d for d in repo._DISHES_BY_ID.values() if d["price"] > 100
                and repo.get_restaurant(d["restaurant_id"])["is_open"])
    _check(user, "search_restaurants", {"city": "Bengaluru"})
    _check(user, "search_restaurants", {"dish": "rice", "max_price": 400})
    _check(user, "get_menu", {"restaurant_id": dish["restaurant_id"]})
    _check(user, "view_cart", {})
    _check(user, "add_to_cart", {"restaurant_id": dish["restaurant_id"], "dish_id": dish["id"]})
    preview = _check(user, "preview_order", {})
    assert preview["over_budget"] and preview["budget_warning"]
    order = _check(user, "place_order", {"confirmation_id": preview["confirmation_id"]})
    _check(user, "track_order", {"order_id": order["order_id"]})
    _check(user, "cancel_order", {"order_id": order["order_id"]})


def test_dish_search_uses_budget_as_default_limit():
    rows = execute_mcp_tool(_user(budget=200), "search_restaurants", {"dish": "rice"})
    assert all(d["price"] <= 200 for r in rows for d in r["matching_dishes"])

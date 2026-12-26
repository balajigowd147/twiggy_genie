from backend import persistence
from backend.mcp_server import execute_mcp_tool


def _search(diet, **args):
    token = persistence.create_eval_user_and_token(diet=diet)["token"]
    return execute_mcp_tool(persistence.resolve_token(token), "search_restaurants", args)


def test_dish_search_accepts_common_spelling():
    results = _search("nonveg", dish="chicken biriyani", city="Hyderabad")
    assert results
    assert all("chicken" in d["name"].lower() for r in results for d in r["matching_dishes"])


def test_dish_search_respects_diet():
    assert _search("veg", dish="chicken biryani", city="Hyderabad") == []

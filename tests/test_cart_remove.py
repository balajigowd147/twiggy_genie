from backend import persistence, repo
from backend.mcp_server import EXACT_MCP_TOOLS, execute_mcp_tool


def test_quantity_zero_removes_dish():
    token = persistence.create_eval_user_and_token(diet="nonveg")["token"]
    user = persistence.resolve_token(token)
    repo.load_data()
    dish = next(d for d in repo._DISHES_BY_ID.values()
                if repo.get_restaurant(d["restaurant_id"])["is_open"])
    args = {"restaurant_id": dish["restaurant_id"], "dish_id": dish["id"]}
    execute_mcp_tool(user, "add_to_cart", {**args, "quantity": 2})
    cart = execute_mcp_tool(user, "add_to_cart", {**args, "quantity": 0})
    assert cart["items"] == []
    assert cart["restaurant_id"] is None


def test_schema_allows_zero():
    tool = next(t for t in EXACT_MCP_TOOLS if t["name"] == "add_to_cart")
    assert tool["inputSchema"]["properties"]["quantity"]["minimum"] == 0
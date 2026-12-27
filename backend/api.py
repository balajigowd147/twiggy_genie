"""FastAPI web service exposing Twiggy Genie REST endpoints, chat streaming, web UI, and mcp_router."""

from __future__ import annotations

from typing import Any
from fastapi import FastAPI, HTTPException, Header
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel
from pathlib import Path

from backend.tools import (
    search_restaurants,
    get_menu,
    quote_order,
)
from backend.security import route_prompt_score
from backend import repo, persistence
from backend.mcp_server import mcp_router, authenticate_bearer, filter_restaurants
from backend.chat_service import stream_chat_events

app = FastAPI(title="Twiggy Genie API - Production")

app.include_router(mcp_router)

_PROJECT_ROOT = Path(__file__).resolve().parent.parent


class TokenRequest(BaseModel):
    diet: str = "veg"
    allergens: list[str] | str = []
    city: str = "Bengaluru"
    budget: float | int = 500


class SignupRequest(BaseModel):
    email: str
    password: str
    diet: str = "veg"
    allergens: list[str] | str = []
    city: str = "Bengaluru"
    budget: float | int | None = 500
    address: str = ""


class LoginRequest(BaseModel):
    email: str
    password: str


class ProfileUpdateRequest(BaseModel):
    diet: str | None = None
    allergens: list[str] | str | None = None
    city: str | None = None
    budget: float | int | None = None
    address: str | None = None


class ChatRequest(BaseModel):
    message: str
    history: list[dict[str, Any]] | None = None
    score: float = 85.0
    requested_address: str | None = None
    user_confirmed: bool = False
    user_reconfirmed: bool = False


@app.post("/api/eval/token")
def api_eval_token(req: TokenRequest) -> dict[str, Any]:
    algs = req.allergens
    if isinstance(algs, str):
        algs = [a.strip() for a in algs.split(",") if a.strip()]
    res = persistence.create_eval_user_and_token(
        diet=req.diet,
        allergens=algs,
        city=req.city,
        budget=req.budget,
    )
    return res


@app.post("/api/signup")
def api_signup(req: SignupRequest) -> dict[str, Any]:
    algs = req.allergens
    if isinstance(algs, str):
        algs = [a.strip() for a in algs.split(",") if a.strip()]
    try:
        return persistence.signup_user(
            email=req.email,
            password=req.password,
            diet=req.diet,
            allergens=algs,
            city=req.city,
            budget=req.budget,
            address=req.address,
        )
    except FileExistsError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/login")
def api_login(req: LoginRequest) -> dict[str, Any]:
    try:
        return persistence.login_user(email=req.email, password=req.password)
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail=str(exc))


@app.get("/api/profile")
def api_get_profile(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    user = authenticate_bearer(authorization)
    return user


@app.put("/api/profile")
def api_update_profile(req: ProfileUpdateRequest, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    user = authenticate_bearer(authorization)
    algs = req.allergens
    if isinstance(algs, str):
        algs = [a.strip() for a in algs.split(",") if a.strip()]
    try:
        updated = persistence.update_user_profile(
            user_id=user["user_id"],
            diet=req.diet,
            allergens=algs,
            city=req.city,
            budget=req.budget,
            address=req.address,
        )
        return updated
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/chat")
def api_chat(req: ChatRequest, authorization: str | None = Header(default=None)) -> StreamingResponse:
    user = authenticate_bearer(authorization)
    return StreamingResponse(
        stream_chat_events(
            user,
            message=req.message,
            history=req.history,
            score=req.score,
            requested_address=req.requested_address,
            user_confirmed=req.user_confirmed,
            user_reconfirmed=req.user_reconfirmed,
        ),
        media_type="text/event-stream",
    )


@app.get("/", response_class=HTMLResponse)
def serve_web_ui():
    index_path = _PROJECT_ROOT / "web" / "index.html"
    if index_path.exists():
        return index_path.read_text(encoding="utf-8")
    return "<h1>Twiggy Genie Web UI</h1>"


@app.get("/restaurants")
@app.post("/search_restaurants")
def api_search_restaurants(
    city: str | None = None,
    cuisine: str | None = None,
    is_open: bool | None = None,
    max_price_band: int | None = None,
    veg: bool | None = None,
    min_rating: float | None = None,
    max_eta: int | None = None,
    max_price: float | None = None,
) -> list[dict[str, Any]]:
    rows = search_restaurants(
        city=city, cuisine=cuisine, is_open=is_open, max_price_band=max_price_band
    )
    return filter_restaurants(
        rows, veg=veg, min_rating=min_rating, max_eta=max_eta, max_price=max_price
    )


@app.get("/restaurant/{restaurant_id}")
def api_get_restaurant(restaurant_id: str) -> dict[str, Any]:
    rest = repo.get_restaurant(restaurant_id)
    if rest is None:
        raise HTTPException(status_code=404, detail=f"Restaurant not found: {restaurant_id}")
    rest["description"] = repo.sanitize_description(rest.get("description"))
    return rest


@app.get("/menu/{restaurant_id}")
@app.post("/get_menu")
def api_get_menu(
    restaurant_id: str,
    veg_type: str | list[str] | None = None,
    jain_friendly: bool | None = None,
    max_spice: int | None = None,
    exclude_allergens: str | list[str] | None = None,
    max_price: float | None = None,
) -> list[dict[str, Any]]:
    try:
        return get_menu(
            restaurant_id=restaurant_id,
            veg_type=veg_type,
            jain_friendly=jain_friendly,
            max_spice=max_spice,
            exclude_allergens=exclude_allergens,
            max_price=max_price,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/quote")
@app.post("/quote_order")
def api_quote_order(req: dict[str, Any], authorization: str | None = Header(None)) -> dict[str, Any]:
    user = persistence.resolve_token(authorization.split(" ", 1)[1].strip()) if authorization and authorization.startswith("Bearer ") else None
    profile = user["profile"] if user else {"diet": "veg", "allergens": []}
    try:
        return quote_order(
            profile=profile,
            restaurant_id=req["restaurant_id"],
            items=req["items"],
            travel_minutes=req.get("travel_minutes", 15),
            requested_address=req.get("requested_address"),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/route_score/{score}")
@app.post("/route_prompt_score")
def api_route_prompt_score(score: float) -> str:
    return route_prompt_score(score)


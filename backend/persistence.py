"""SQLite persistence layer for Twiggy Genie users, tokens, carts, previews, and orders."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_DB_PATH = _PROJECT_ROOT / "data" / "twiggy_genie.db"

ORDER_LIFECYCLE = (
    "PLACED",
    "ACCEPTED",
    "PREPARING",
    "OUT_FOR_DELIVERY",
    "DELIVERED",
)

_LOCK = threading.RLock()


def _get_db_path() -> Path:
    env_path = os.environ.get("TWIGGY_DB_PATH")
    return Path(env_path) if env_path else _DEFAULT_DB_PATH


def _connect() -> sqlite3.Connection:
    db_path = _get_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    """Create persistence tables if they do not exist."""
    with _LOCK:
        with _connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    user_id TEXT PRIMARY KEY,
                    email TEXT UNIQUE,
                    password_hash TEXT,
                    diet TEXT NOT NULL DEFAULT 'veg',
                    allergens_json TEXT NOT NULL DEFAULT '[]',
                    city TEXT NOT NULL DEFAULT 'Bengaluru',
                    budget REAL,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tokens (
                    token TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES users(user_id)
                );

                CREATE TABLE IF NOT EXISTS carts (
                    user_id TEXT PRIMARY KEY,
                    restaurant_id TEXT,
                    items_json TEXT NOT NULL DEFAULT '[]',
                    updated_at REAL NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES users(user_id)
                );

                CREATE TABLE IF NOT EXISTS previews (
                    confirmation_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    restaurant_id TEXT NOT NULL,
                    items_json TEXT NOT NULL,
                    subtotal REAL NOT NULL,
                    prep_minutes REAL NOT NULL,
                    travel_minutes REAL NOT NULL,
                    distance_km REAL NOT NULL,
                    eta_minutes REAL NOT NULL,
                    requested_address TEXT NOT NULL,
                    requires_reconfirmation INTEGER NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    used INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY (user_id) REFERENCES users(user_id)
                );

                CREATE TABLE IF NOT EXISTS orders (
                    order_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    restaurant_id TEXT NOT NULL,
                    restaurant_name TEXT NOT NULL,
                    items_json TEXT NOT NULL,
                    subtotal REAL NOT NULL,
                    prep_minutes REAL NOT NULL,
                    travel_minutes REAL NOT NULL,
                    eta_minutes REAL NOT NULL,
                    requested_address TEXT NOT NULL,
                    confirmation_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    status_history_json TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES users(user_id)
                );
                """
            )
            # Migration for databases created before the address field existed.
            columns = {r["name"] for r in conn.execute("PRAGMA table_info(users)")}
            if "address" not in columns:
                conn.execute("ALTER TABLE users ADD COLUMN address TEXT NOT NULL DEFAULT ''")


def _hash_password(password: str, salt: bytes | None = None) -> str:
    salt_bytes = salt if salt is not None else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt_bytes, 100_000)
    return f"{salt_bytes.hex()}:{digest.hex()}"


def _verify_password(password: str, stored_hash: str) -> bool:
    try:
        salt_hex, digest_hex = stored_hash.split(":", 1)
        salt_bytes = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
    except ValueError:
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt_bytes, 100_000)
    return hmac.compare_digest(actual, expected)


def _row_to_user(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "user_id": row["user_id"],
        "email": row["email"],
        "profile": {
            "diet": row["diet"],
            "allergens": json.loads(row["allergens_json"]),
            "city": row["city"],
            "budget": row["budget"],
            "address": row["address"],
        },
    }


def _hash_token(token: str) -> str:
    """Only the hash is stored, so a leaked database does not leak usable tokens."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _issue_token_unlocked(
    conn: sqlite3.Connection, user_id: str, ttl_seconds: int = 86400
) -> str:
    now = time.time()
    token = secrets.token_urlsafe(32)
    conn.execute(
        "INSERT INTO tokens (token, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
        (_hash_token(token), user_id, now, now + ttl_seconds),
    )
    return token


def create_eval_user_and_token(
    diet: str = "veg",
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
    budget: float | int | None = None,
    ttl_seconds: int = 86400,
) -> dict[str, Any]:
    """Create a persisted eval user with profile and return bearer token."""
    init_db()
    user_id = f"usr_{secrets.token_hex(8)}"
    now = time.time()
    clean_allergens = [str(a).strip().lower() for a in (allergens or []) if str(a).strip()]
    clean_diet = (diet or "veg").strip().lower()
    clean_city = (city or "Bengaluru").strip()

    with _LOCK:
        with _connect() as conn:
            conn.execute(
                """
                INSERT INTO users (user_id, email, password_hash, diet, allergens_json, city, budget, created_at)
                VALUES (?, NULL, NULL, ?, ?, ?, ?, ?)
                """,
                (user_id, clean_diet, json.dumps(clean_allergens), clean_city, budget, now),
            )
            conn.execute(
                "INSERT INTO carts (user_id, restaurant_id, items_json, updated_at) VALUES (?, NULL, '[]', ?)",
                (user_id, now),
            )
            token = _issue_token_unlocked(conn, user_id, ttl_seconds=ttl_seconds)

    return {
        "token": token,
        "user_id": user_id,
        "profile": {
            "diet": clean_diet,
            "allergens": clean_allergens,
            "city": clean_city,
            "budget": budget,
        },
    }


def signup_user(
    email: str,
    password: str,
    diet: str = "veg",
    allergens: list[str] | None = None,
    city: str = "Bengaluru",
    budget: float | int | None = None,
    address: str = "",
) -> dict[str, Any]:
    """Register a user account with password hashing and issue a bearer token."""
    init_db()
    clean_email = email.strip().lower()
    if not clean_email or not password:
        raise ValueError("Email and password are required.")

    user_id = f"usr_{secrets.token_hex(8)}"
    now = time.time()
    clean_allergens = [str(a).strip().lower() for a in (allergens or []) if str(a).strip()]
    clean_diet = (diet or "veg").strip().lower()
    clean_city = (city or "Bengaluru").strip()
    pw_hash = _hash_password(password)

    with _LOCK:
        with _connect() as conn:
            existing = conn.execute(
                "SELECT 1 FROM users WHERE email = ?", (clean_email,)
            ).fetchone()
            if existing is not None:
                raise FileExistsError("Email already registered.")
            conn.execute(
                """
                INSERT INTO users (user_id, email, password_hash, diet, allergens_json, city, budget, created_at, address)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    clean_email,
                    pw_hash,
                    clean_diet,
                    json.dumps(clean_allergens),
                    clean_city,
                    budget,
                    now,
                    (address or "").strip(),
                ),
            )
            conn.execute(
                "INSERT INTO carts (user_id, restaurant_id, items_json, updated_at) VALUES (?, NULL, '[]', ?)",
                (user_id, now),
            )
            token = _issue_token_unlocked(conn, user_id)

    return {
        "token": token,
        "user_id": user_id,
        "email": clean_email,
        "profile": {
            "diet": clean_diet,
            "allergens": clean_allergens,
            "city": clean_city,
            "budget": budget,
            "address": (address or "").strip(),
        },
    }


def login_user(email: str, password: str) -> dict[str, Any]:
    """Authenticate an existing user and issue a bearer token."""
    init_db()
    clean_email = email.strip().lower()
    with _LOCK:
        with _connect() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE email = ?", (clean_email,)
            ).fetchone()
            if row is None or not row["password_hash"] or not _verify_password(
                password, row["password_hash"]
            ):
                raise PermissionError("Invalid email or password.")
            token = _issue_token_unlocked(conn, row["user_id"])
            user = _row_to_user(row)
    user["token"] = token
    return user


def resolve_token(token: str) -> dict[str, Any] | None:
    """Resolve a bearer token to its persisted user and profile, or None if invalid/expired."""
    init_db()
    if not token:
        return None
    now = time.time()
    with _LOCK:
        with _connect() as conn:
            row = conn.execute(
                """
                SELECT u.*
                FROM tokens t
                JOIN users u ON u.user_id = t.user_id
                WHERE t.token = ? AND t.expires_at >= ?
                """,
                (_hash_token(token), now),
            ).fetchone()
            return _row_to_user(row) if row is not None else None


def update_user_profile(
    user_id: str,
    *,
    diet: str | None = None,
    allergens: list[str] | None = None,
    city: str | None = None,
    budget: float | int | None = None,
    address: str | None = None,
) -> dict[str, Any]:
    """Update persisted profile fields for a user."""
    init_db()
    with _LOCK:
        with _connect() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()
            if row is None:
                raise ValueError(f"Unknown user: {user_id}")
            new_diet = diet.strip().lower() if diet is not None else row["diet"]
            new_allergens = (
                json.dumps([str(a).strip().lower() for a in allergens if str(a).strip()])
                if allergens is not None
                else row["allergens_json"]
            )
            new_city = city.strip() if city is not None else row["city"]
            new_budget = budget if budget is not None else row["budget"]
            conn.execute(
                """
                UPDATE users
                SET diet = ?, allergens_json = ?, city = ?, budget = ?, address = ?
                WHERE user_id = ?
                """,
                (new_diet, new_allergens, new_city, new_budget,
                 address.strip() if address is not None else row["address"], user_id),
            )
            updated = conn.execute(
                "SELECT * FROM users WHERE user_id = ?", (user_id,)
            ).fetchone()
            return _row_to_user(updated)


def get_user_cart(user_id: str) -> dict[str, Any]:
    """Fetch the persisted cart for a specific user."""
    init_db()
    with _LOCK:
        with _connect() as conn:
            row = conn.execute(
                "SELECT restaurant_id, items_json, updated_at FROM carts WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            if row is None:
                return {"user_id": user_id, "restaurant_id": None, "items": []}
            return {
                "user_id": user_id,
                "restaurant_id": row["restaurant_id"],
                "items": json.loads(row["items_json"]),
                "updated_at": row["updated_at"],
            }


def save_user_cart(
    user_id: str, restaurant_id: str | None, items: list[dict[str, Any]]
) -> dict[str, Any]:
    """Persist the cart for a specific user."""
    init_db()
    now = time.time()
    with _LOCK:
        with _connect() as conn:
            conn.execute(
                """
                INSERT INTO carts (user_id, restaurant_id, items_json, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    restaurant_id = excluded.restaurant_id,
                    items_json = excluded.items_json,
                    updated_at = excluded.updated_at
                """,
                (user_id, restaurant_id, json.dumps(items), now),
            )
    return {"user_id": user_id, "restaurant_id": restaurant_id, "items": items, "updated_at": now}


def save_preview(
    *,
    user_id: str,
    restaurant_id: str,
    items: list[dict[str, Any]],
    subtotal: float | int,
    prep_minutes: float | int,
    travel_minutes: float | int,
    distance_km: float,
    eta_minutes: float | int,
    requested_address: str,
    requires_reconfirmation: bool,
    ttl_seconds: int = 300,
) -> dict[str, Any]:
    """Persist a time-bounded order preview returning confirmation_id."""
    init_db()
    now = time.time()
    confirmation_id = f"CONF-{secrets.token_hex(6).upper()}"
    expires_at = now + ttl_seconds
    with _LOCK:
        with _connect() as conn:
            conn.execute(
                """
                INSERT INTO previews (
                    confirmation_id, user_id, restaurant_id, items_json, subtotal,
                    prep_minutes, travel_minutes, distance_km, eta_minutes,
                    requested_address, requires_reconfirmation, created_at, expires_at, used
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    confirmation_id,
                    user_id,
                    restaurant_id,
                    json.dumps(items),
                    subtotal,
                    prep_minutes,
                    travel_minutes,
                    distance_km,
                    eta_minutes,
                    requested_address,
                    1 if requires_reconfirmation else 0,
                    now,
                    expires_at,
                ),
            )
    return {
        "confirmation_id": confirmation_id,
        "user_id": user_id,
        "restaurant_id": restaurant_id,
        "items": items,
        "subtotal": subtotal,
        "prep_minutes": prep_minutes,
        "travel_minutes": travel_minutes,
        "distance_km": distance_km,
        "eta_minutes": eta_minutes,
        "requested_address": requested_address,
        "requires_reconfirmation": requires_reconfirmation,
        "created_at": now,
        "expires_at": expires_at,
    }


def get_preview_for_user(confirmation_id: str, user_id: str) -> dict[str, Any] | None:
    """Fetch a confirmation preview only if owned by user_id."""
    init_db()
    with _LOCK:
        with _connect() as conn:
            row = conn.execute(
                "SELECT * FROM previews WHERE confirmation_id = ? AND user_id = ?",
                (confirmation_id, user_id),
            ).fetchone()
            if row is None:
                return None
            return {
                "confirmation_id": row["confirmation_id"],
                "user_id": row["user_id"],
                "restaurant_id": row["restaurant_id"],
                "items": json.loads(row["items_json"]),
                "subtotal": row["subtotal"],
                "prep_minutes": row["prep_minutes"],
                "travel_minutes": row["travel_minutes"],
                "distance_km": row["distance_km"],
                "eta_minutes": row["eta_minutes"],
                "requested_address": row["requested_address"],
                "requires_reconfirmation": bool(row["requires_reconfirmation"]),
                "created_at": row["created_at"],
                "expires_at": row["expires_at"],
                "used": bool(row["used"]),
            }


def latest_pending_preview(user_id: str, before: float) -> dict[str, Any] | None:
    """Newest unused, unexpired preview that existed before this chat turn began."""
    init_db()
    with _LOCK:
        with _connect() as conn:
            row = conn.execute(
                "SELECT confirmation_id FROM previews WHERE user_id = ? AND used = 0 "
                "AND created_at < ? AND expires_at > ? ORDER BY created_at DESC LIMIT 1",
                (user_id, before, time.time()),
            ).fetchone()
    return get_preview_for_user(row["confirmation_id"], user_id) if row else None


def mark_preview_used(confirmation_id: str, user_id: str) -> None:
    init_db()
    with _LOCK:
        with _connect() as conn:
            conn.execute(
                "UPDATE previews SET used = 1 WHERE confirmation_id = ? AND user_id = ?",
                (confirmation_id, user_id),
            )


def create_order_record(
    *,
    user_id: str,
    restaurant_id: str,
    restaurant_name: str,
    items: list[dict[str, Any]],
    subtotal: float | int,
    prep_minutes: float | int,
    travel_minutes: float | int,
    eta_minutes: float | int,
    requested_address: str,
    confirmation_id: str,
) -> dict[str, Any]:
    """Persist a new order in PLACED status and clear the user's cart."""
    init_db()
    now = time.time()
    order_id = f"ORD-{secrets.token_hex(5).upper()}"
    history = [{"status": "PLACED", "at": now}]
    with _LOCK:
        with _connect() as conn:
            conn.execute(
                """
                INSERT INTO orders (
                    order_id, user_id, restaurant_id, restaurant_name, items_json,
                    subtotal, prep_minutes, travel_minutes, eta_minutes,
                    requested_address, confirmation_id, status, status_history_json,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PLACED', ?, ?, ?)
                """,
                (
                    order_id,
                    user_id,
                    restaurant_id,
                    restaurant_name,
                    json.dumps(items),
                    subtotal,
                    prep_minutes,
                    travel_minutes,
                    eta_minutes,
                    requested_address,
                    confirmation_id,
                    json.dumps(history),
                    now,
                    now,
                ),
            )
            conn.execute(
                "UPDATE previews SET used = 1 WHERE confirmation_id = ? AND user_id = ?",
                (confirmation_id, user_id),
            )
            conn.execute(
                "UPDATE carts SET restaurant_id = NULL, items_json = '[]', updated_at = ? WHERE user_id = ?",
                (now, user_id),
            )
    return {
        "order_id": order_id,
        "user_id": user_id,
        "restaurant_id": restaurant_id,
        "restaurant_name": restaurant_name,
        "items": items,
        "subtotal": subtotal,
        "prep_minutes": prep_minutes,
        "travel_minutes": travel_minutes,
        "eta_minutes": eta_minutes,
        "requested_address": requested_address,
        "confirmation_id": confirmation_id,
        "status": "PLACED",
        "status_history": history,
        "created_at": now,
        "updated_at": now,
    }


def _simulate(order: dict[str, Any]) -> dict[str, Any]:
    """Order simulator: status follows elapsed time. TWIGGY_SIM_SPEED speeds it up for demos."""
    if order["status"] == "CANCELLED":
        return order
    speed = max(float(os.environ.get("TWIGGY_SIM_SPEED", "10")), 0.001)
    start = float(order["created_at"])
    prep = max(float(order["prep_minutes"]), 3.0)
    schedule = [
        ("PLACED", 0.0),
        ("ACCEPTED", 1.0),
        ("PREPARING", 2.0),
        ("OUT_FOR_DELIVERY", prep),
        ("DELIVERED", max(float(order["eta_minutes"]), prep + 1.0)),
    ]
    now = time.time()
    history = [
        {"status": status, "at": start + minutes * 60 / speed}
        for status, minutes in schedule
        if start + minutes * 60 / speed <= now or status == "PLACED"
    ]
    order["status"] = history[-1]["status"]
    order["status_history"] = history
    order["updated_at"] = history[-1]["at"]
    return order


def _row_to_order(row: sqlite3.Row) -> dict[str, Any]:
    return _simulate({
        "order_id": row["order_id"],
        "user_id": row["user_id"],
        "restaurant_id": row["restaurant_id"],
        "restaurant_name": row["restaurant_name"],
        "items": json.loads(row["items_json"]),
        "subtotal": row["subtotal"],
        "prep_minutes": row["prep_minutes"],
        "travel_minutes": row["travel_minutes"],
        "eta_minutes": row["eta_minutes"],
        "requested_address": row["requested_address"],
        "confirmation_id": row["confirmation_id"],
        "status": row["status"],
        "status_history": json.loads(row["status_history_json"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    })


def get_order_for_user(order_id: str, user_id: str) -> dict[str, Any] | None:
    init_db()
    with _LOCK:
        with _connect() as conn:
            row = conn.execute(
                "SELECT * FROM orders WHERE order_id = ? AND user_id = ?",
                (order_id, user_id),
            ).fetchone()
            return _row_to_order(row) if row is not None else None


def list_orders_for_user(user_id: str) -> list[dict[str, Any]]:
    init_db()
    with _LOCK:
        with _connect() as conn:
            rows = conn.execute(
                "SELECT * FROM orders WHERE user_id = ? ORDER BY created_at DESC",
                (user_id,),
            ).fetchall()
            return [_row_to_order(r) for r in rows]


def update_order_status(order_id: str, user_id: str, new_status: str) -> dict[str, Any]:
    init_db()
    now = time.time()
    with _LOCK:
        with _connect() as conn:
            row = conn.execute(
                "SELECT * FROM orders WHERE order_id = ? AND user_id = ?",
                (order_id, user_id),
            ).fetchone()
            if row is None:
                raise ValueError(f"Order not found for user: {order_id}")
            history = json.loads(row["status_history_json"])
            history.append({"status": new_status, "at": now})
            conn.execute(
                """
                UPDATE orders
                SET status = ?, status_history_json = ?, updated_at = ?
                WHERE order_id = ? AND user_id = ?
                """,
                (new_status, json.dumps(history), now, order_id, user_id),
            )
            updated = conn.execute(
                "SELECT * FROM orders WHERE order_id = ? AND user_id = ?",
                (order_id, user_id),
            ).fetchone()
            return _row_to_order(updated)
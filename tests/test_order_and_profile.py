from fastapi.testclient import TestClient

from backend import persistence
from backend.api import app

client = TestClient(app)


def test_status_follows_elapsed_time(monkeypatch):
    order = {"status": "PLACED", "created_at": 1000.0, "prep_minutes": 20, "eta_minutes": 40}
    monkeypatch.setenv("TWIGGY_SIM_SPEED", "1")
    for minutes, expected in [(0, "PLACED"), (1.5, "ACCEPTED"), (5, "PREPARING"),
                              (25, "OUT_FOR_DELIVERY"), (41, "DELIVERED")]:
        monkeypatch.setattr(persistence.time, "time", lambda m=minutes: 1000.0 + m * 60)
        assert persistence._simulate(dict(order))["status"] == expected
    assert persistence._simulate({**order, "status": "CANCELLED"})["status"] == "CANCELLED"


def test_address_is_saved_and_updated():
    import secrets
    body = {"email": f"{secrets.token_hex(6)}@example.com", "password": "pw-123456",
            "address": "12 MG Road"}
    made = client.post("/api/signup", json=body).json()
    headers = {"Authorization": f"Bearer {made['token']}"}
    assert client.get("/api/profile", headers=headers).json()["profile"]["address"] == "12 MG Road"
    client.put("/api/profile", json={"address": "5 Brigade Road"}, headers=headers)
    assert client.get("/api/profile", headers=headers).json()["profile"]["address"] == "5 Brigade Road"

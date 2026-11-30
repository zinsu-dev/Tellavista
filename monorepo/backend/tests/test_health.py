from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_root_handshake():
    res = client.get("/")
    assert res.status_code == 200
    assert res.json()["health"] == "/v1/health"


def test_health():
    res = client.get("/v1/health")
    assert res.status_code == 200
    assert res.json()["status"] == "ok"


def test_items_roundtrip():
    res = client.get("/v1/items")
    assert res.status_code == 200
    assert isinstance(res.json(), list)
    created = client.post("/v1/items", json={"name": "from-test"})
    assert created.status_code == 201
    assert created.json()["name"] == "from-test"

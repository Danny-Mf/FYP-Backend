from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app import database
from app.main import app

client = TestClient(app)


def test_health_when_database_works(monkeypatch):
    monkeypatch.setattr(database, "check_connection", lambda: None)
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"backend": "connected", "database": "connected"}


def test_health_when_database_is_down(monkeypatch):
    def fail():
        raise OperationalError("SELECT 1", {}, Exception("database is down"))

    monkeypatch.setattr(database, "check_connection", fail)
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"backend": "connected", "database": "disconnected"}

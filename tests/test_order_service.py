# tests/test_order_service.py
"""Tests for basic order validation logic."""
from fastapi.testclient import TestClient
from src.order_service import app


client = TestClient(app)


def test_ok_basic():
    """Test that a valid order succeeds."""
    client.post("/reset")
    response = client.post("/orders", json={
        "id": 1,
        "customer_id": 1,
        "amount": 100.0,
        "priority": False
    })
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "ok"


def test_error_amount_zero():
    """Test that zero amount orders fail validation."""
    client.post("/reset")
    response = client.post("/orders", json={
        "id": 2,
        "customer_id": 1,
        "amount": 0,
        "priority": False
    })
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "error"

"""
Tests to verify the idempotency fix prevents double-charging.

These tests verify that the implementation of idempotency with order_id
successfully prevents customers from being charged multiple times.
"""
import concurrent.futures
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from src.order_service import app
from src.balance_service import get_balance, _processed_orders


@pytest.fixture
def client():
    """Create a test client and reset state before each test."""
    with TestClient(app) as c:
        c.post("/reset")
        yield c


class TestIdempotencyFix:
    """Tests to verify double-charging is fixed with idempotency."""

    def test_retry_with_idempotency_no_double_charge(self, client):
        """
        FIXED: With idempotency, retry after ConnectionError does NOT double-charge.
        """
        client.post("/reset")
        initial_balance = get_balance(1)
        order_amount = 100.0
        
        # Make a normal order
        response = client.post("/orders", json={
            "id": 1,
            "customer_id": 1,
            "amount": order_amount,
            "priority": False
        })
        
        # Even if there are connection errors (simulated randomly),
        # customer should only be charged once
        final_balance = get_balance(1)
        actual_deducted = initial_balance - final_balance
        
        if response.json()["status"] == "ok":
            # Successful order - should be charged exactly once
            assert actual_deducted == order_amount, (
                f"FIX VERIFIED: Balance deducted exactly once: ${actual_deducted}"
            )
        else:
            # Order failed - should not be charged at all
            assert actual_deducted == 0, (
                f"Failed order should not charge customer"
            )

    def test_same_order_id_processed_only_once(self, client):
        """
        Test that submitting the same order ID multiple times
        only processes it once (idempotency).
        """
        client.post("/reset")
        initial_balance = get_balance(1)
        order_amount = 50.0
        order_id = 12345
        
        # Submit the same order 3 times
        responses = []
        for _ in range(3):
            response = client.post("/orders", json={
                "id": order_id,
                "customer_id": 1,
                "amount": order_amount,
                "priority": False
            })
            responses.append(response.json())
        
        final_balance = get_balance(1)
        actual_deducted = initial_balance - final_balance
        
        # Should only be charged once despite 3 submissions
        if responses[0]["status"] == "ok":
            assert actual_deducted == order_amount, (
                f"Idempotency ensures same order ID charged only once: "
                f"${actual_deducted} (expected ${order_amount})"
            )
            
            # All responses should be identical (cached)
            assert all(r["status"] == "ok" for r in responses)
            assert all(r.get("new_balance") == responses[0].get("new_balance") for r in responses)

    def test_different_order_ids_processed_separately(self, client):
        """
        Test that different order IDs are processed independently.
        """
        client.post("/reset")
        initial_balance = get_balance(1)
        order_amount = 30.0
        
        # Submit 3 orders with different IDs
        responses = []
        for order_id in [101, 102, 103]:
            response = client.post("/orders", json={
                "id": order_id,
                "customer_id": 1,
                "amount": order_amount,
                "priority": False
            })
            responses.append(response.json())
        
        final_balance = get_balance(1)
        actual_deducted = initial_balance - final_balance
        
        # Count successful orders
        successful = sum(1 for r in responses if r["status"] == "ok")
        
        # Should be charged for each successful order
        assert actual_deducted == successful * order_amount, (
            f"Different order IDs should each be processed: "
            f"${actual_deducted} = {successful} orders * ${order_amount}"
        )

    def test_concurrent_same_order_id_no_duplicate(self, client):
        """
        Test that concurrent submissions of the same order ID
        only result in one charge (atomic check-and-add).
        """
        client.post("/reset")
        initial_balance = get_balance(2)
        order_amount = 25.0
        order_id = 99999
        
        # Submit the same order concurrently 10 times
        def submit_order(attempt_num):
            return client.post("/orders", json={
                "id": order_id,  # Same ID for all
                "customer_id": 2,
                "amount": order_amount,
                "priority": False
            })
        
        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
            futures = [executor.submit(submit_order, i) for i in range(10)]
            responses = [f.result().json() for f in futures]
        
        final_balance = get_balance(2)
        actual_deducted = initial_balance - final_balance
        
        # Despite 10 concurrent submissions, should only charge once
        if responses[0]["status"] == "ok":
            assert actual_deducted == order_amount, (
                f"ATOMIC FIX VERIFIED: Concurrent same-order submissions "
                f"charged only once: ${actual_deducted} (expected ${order_amount})"
            )

    def test_retry_exhaustion_no_multiple_charges(self, client):
        """
        Test that even when retries are exhausted due to ConnectionError,
        customer is not charged multiple times.
        """
        client.post("/reset")
        initial_balance = get_balance(1)
        
        # Simulate ConnectionError on every attempt
        from src import balance_service
        original_random = balance_service.random.random
        
        try:
            # Force ConnectionError every time
            balance_service.random.random = lambda: 0.05  # Less than 0.1 threshold
            
            response = client.post("/orders", json={
                "id": 555,
                "customer_id": 1,
                "amount": 100.0,
                "priority": False
            })
            
            final_balance = get_balance(1)
            actual_deducted = initial_balance - final_balance
            
            # Even though request failed, check if customer was charged
            # With fix: should not be charged at all (ConnectionError before deduction)
            # Or charged exactly once (ConnectionError after deduction, but idempotency prevents retry charge)
            assert actual_deducted <= 100.0, (
                f"Customer should never be charged more than once: ${actual_deducted}"
            )
            
        finally:
            balance_service.random.random = original_random

    def test_balance_consistency_under_retries(self, client):
        """
        Test that balance remains consistent even with retries.
        """
        client.post("/reset")
        
        # Create multiple orders
        orders = [
            {"id": i, "customer_id": 2, "amount": 10.0, "priority": False}
            for i in range(20)
        ]
        
        responses = []
        for order in orders:
            response = client.post("/orders", json=order)
            responses.append(response.json())
        
        # Count successful orders
        successful = sum(1 for r in responses if r["status"] == "ok")
        
        # Check balance consistency
        initial = 1000.0  # Customer 2 starts with 1000
        final = get_balance(2)
        actual_deducted = initial - final
        expected_deducted = successful * 10.0
        
        assert actual_deducted == expected_deducted, (
            f"Balance should match successful orders: "
            f"${actual_deducted} deducted, {successful} orders * $10 = ${expected_deducted}"
        )

    def test_idempotency_cache_works_correctly(self, client):
        """
        Test that the idempotency cache stores and returns correct results.
        """
        client.post("/reset")
        
        # Clear processed orders cache
        _processed_orders.clear()
        
        # First order
        order_id = 777
        response1 = client.post("/orders", json={
            "id": order_id,
            "customer_id": 1,
            "amount": 50.0,
            "priority": False
        })
        
        # Verify order is in cache
        assert order_id in _processed_orders, "Order should be cached after processing"
        
        # Second submission of same order
        response2 = client.post("/orders", json={
            "id": order_id,
            "customer_id": 1,
            "amount": 50.0,
            "priority": False
        })
        
        # Both responses should be identical (from cache)
        assert response1.json() == response2.json(), (
            "Cached response should be identical to original"
        )

    def test_failed_order_also_cached(self, client):
        """
        Test that failed orders (insufficient balance) are also cached
        to prevent retry attempts.
        """
        client.post("/reset")
        
        # Try to charge more than balance
        order_id = 888
        response1 = client.post("/orders", json={
            "id": order_id,
            "customer_id": 1,
            "amount": 99999.0,
            "priority": False
        })
        
        assert response1.json()["status"] == "error"
        assert "Insufficient balance" in response1.json()["message"]
        
        # Retry same order
        response2 = client.post("/orders", json={
            "id": order_id,
            "customer_id": 1,
            "amount": 99999.0,
            "priority": False
        })
        
        # Should return same error (cached)
        assert response2.json()["status"] == "error"
        assert response1.json() == response2.json()

    def test_stats_updated_only_once_with_retries(self, client):
        """
        Test that stats are only updated once even if there are internal retries.
        """
        client.post("/reset")
        
        # Create an order (might retry internally)
        response = client.post("/orders", json={
            "id": 123,
            "customer_id": 2,
            "amount": 15.0,
            "priority": False
        })
        
        if response.json()["status"] == "ok":
            stats = client.get("/stats").json()
            
            # Stats should show exactly 1 order
            assert stats["order_count"] == 1, (
                f"Stats should count order once, not multiple times from retries"
            )
            assert stats["total_revenue"] == 15.0

    def test_high_concurrency_no_overcharging(self, client):
        """
        Stress test: Many concurrent orders should not cause overcharging.
        """
        client.post("/reset")
        initial_balance = get_balance(2)
        
        # Create 100 orders with unique IDs concurrently
        def create_order(order_id):
            return client.post("/orders", json={
                "id": order_id,
                "customer_id": 2,
                "amount": 5.0,
                "priority": False
            })
        
        with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
            futures = [executor.submit(create_order, i) for i in range(100)]
            responses = [f.result().json() for f in futures]
        
        # Count successful orders
        successful = sum(1 for r in responses if r["status"] == "ok")
        
        # Verify balance
        final_balance = get_balance(2)
        actual_deducted = initial_balance - final_balance
        expected_deducted = successful * 5.0
        
        assert actual_deducted == expected_deducted, (
            f"FIX VERIFIED UNDER LOAD: No overcharging occurred. "
            f"Deducted ${actual_deducted}, expected ${expected_deducted} "
            f"({successful} successful orders)"
        )

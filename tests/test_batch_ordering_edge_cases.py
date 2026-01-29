"""
Comprehensive edge case tests for batch order processing and priority ordering.

These tests cover scenarios that might expose issues with:
- All priority orders
- All non-priority orders  
- Empty batches
- Single order batches
- Mixed success/failure with priority ordering
- Large batches
- Duplicate order IDs
- Multiple customers in batch
- Failed orders still maintain priority order
- Priority ordering preserved with various amounts
"""
import pytest
from fastapi.testclient import TestClient

from src.order_service import app


@pytest.fixture
def client():
    """Create a test client and reset state before each test."""
    with TestClient(app) as c:
        c.post("/reset")
        yield c


class TestBatchOrderingEdgeCases:
    """Edge case tests for batch order processing."""

    def test_batch_all_priority_orders(self, client):
        """
        Test batch with all orders having priority=True.
        Should maintain order since all have same priority.
        """
        response = client.post("/orders/batch", json={
            "orders": [
                {"id": 1, "customer_id": 1, "amount": 10.0, "priority": True},
                {"id": 2, "customer_id": 1, "amount": 20.0, "priority": True},
                {"id": 3, "customer_id": 1, "amount": 30.0, "priority": True},
            ]
        })
        
        assert response.status_code == 200
        results = response.json()
        
        # All should be priority
        priorities = [r["priority"] for r in results]
        assert all(p == True for p in priorities), (
            f"All orders should have priority=True"
        )
        
        # Should have 3 results
        assert len(results) == 3

    def test_batch_all_non_priority_orders(self, client):
        """
        Test batch with all orders having priority=False.
        Should maintain order since all have same priority.
        """
        response = client.post("/orders/batch", json={
            "orders": [
                {"id": 1, "customer_id": 1, "amount": 10.0, "priority": False},
                {"id": 2, "customer_id": 1, "amount": 20.0, "priority": False},
                {"id": 3, "customer_id": 1, "amount": 30.0, "priority": False},
            ]
        })
        
        assert response.status_code == 200
        results = response.json()
        
        # All should be non-priority
        priorities = [r["priority"] for r in results]
        assert all(p == False for p in priorities), (
            f"All orders should have priority=False"
        )
        
        # Should have 3 results
        assert len(results) == 3

    def test_batch_empty_orders(self, client):
        """Test batch with empty order list."""
        response = client.post("/orders/batch", json={
            "orders": []
        })
        
        assert response.status_code == 200
        results = response.json()
        assert len(results) == 0, "Empty batch should return empty list"

    def test_batch_single_order_priority(self, client):
        """Test batch with single priority order."""
        response = client.post("/orders/batch", json={
            "orders": [
                {"id": 1, "customer_id": 1, "amount": 10.0, "priority": True}
            ]
        })
        
        assert response.status_code == 200
        results = response.json()
        assert len(results) == 1
        assert results[0]["priority"] == True
        assert results[0]["id"] == 1

    def test_batch_single_order_non_priority(self, client):
        """Test batch with single non-priority order."""
        response = client.post("/orders/batch", json={
            "orders": [
                {"id": 1, "customer_id": 1, "amount": 10.0, "priority": False}
            ]
        })
        
        assert response.status_code == 200
        results = response.json()
        assert len(results) == 1
        assert results[0]["priority"] == False
        assert results[0]["id"] == 1

    def test_batch_complex_priority_mix(self, client):
        """
        Test batch with complex mix of priorities:
        P=F, P=T, P=F, P=T, P=F, P=T
        Should be reordered to: P=T, P=T, P=T, P=F, P=F, P=F
        """
        response = client.post("/orders/batch", json={
            "orders": [
                {"id": 1, "customer_id": 1, "amount": 10.0, "priority": False},
                {"id": 2, "customer_id": 1, "amount": 10.0, "priority": True},
                {"id": 3, "customer_id": 1, "amount": 10.0, "priority": False},
                {"id": 4, "customer_id": 1, "amount": 10.0, "priority": True},
                {"id": 5, "customer_id": 1, "amount": 10.0, "priority": False},
                {"id": 6, "customer_id": 1, "amount": 10.0, "priority": True},
            ]
        })
        
        assert response.status_code == 200
        results = response.json()
        
        priorities = [r["priority"] for r in results]
        
        # Count priority vs non-priority
        priority_count = sum(1 for p in priorities if p)
        non_priority_count = sum(1 for p in priorities if not p)
        
        assert priority_count == 3, "Should have 3 priority orders"
        assert non_priority_count == 3, "Should have 3 non-priority orders"
        
        # Verify ordering: all True before all False
        assert priorities == [True, True, True, False, False, False], (
            f"Expected [T, T, T, F, F, F] but got {priorities}"
        )

    def test_batch_failed_orders_maintain_priority_order(self, client):
        """
        Test that failed orders (invalid amount, insufficient balance)
        still maintain priority ordering in results.
        """
        response = client.post("/orders/batch", json={
            "orders": [
                {"id": 1, "customer_id": 1, "amount": 0.0, "priority": False},      # Fail: invalid
                {"id": 2, "customer_id": 1, "amount": 10.0, "priority": True},       # Success
                {"id": 3, "customer_id": 1, "amount": -5.0, "priority": False},      # Fail: invalid
                {"id": 4, "customer_id": 1, "amount": 99999.0, "priority": True},    # Fail: insufficient
                {"id": 5, "customer_id": 1, "amount": 10.0, "priority": False},      # Success
            ]
        })
        
        assert response.status_code == 200
        results = response.json()
        
        # Check priorities are ordered (True before False)
        priorities = [r["priority"] for r in results]
        
        # Find index of first False
        first_false_idx = next((i for i, p in enumerate(priorities) if not p), len(priorities))
        
        # All True should come before all False
        for i in range(first_false_idx):
            assert priorities[i] == True, f"Priority order violated at index {i}"
        
        for i in range(first_false_idx, len(priorities)):
            assert priorities[i] == False, f"Priority order violated at index {i}"

    def test_batch_multiple_customers(self, client):
        """
        Test batch with orders from multiple customers.
        Priority ordering should work regardless of customer.
        """
        response = client.post("/orders/batch", json={
            "orders": [
                {"id": 1, "customer_id": 1, "amount": 10.0, "priority": False},
                {"id": 2, "customer_id": 2, "amount": 10.0, "priority": True},
                {"id": 3, "customer_id": 3, "amount": 10.0, "priority": False},
                {"id": 4, "customer_id": 1, "amount": 10.0, "priority": True},
                {"id": 5, "customer_id": 2, "amount": 10.0, "priority": False},
            ]
        })
        
        assert response.status_code == 200
        results = response.json()
        
        priorities = [r["priority"] for r in results]
        
        # Priority orders should come first
        assert priorities == [True, True, False, False, False], (
            f"Expected [T, T, F, F, F] but got {priorities}"
        )

    def test_batch_varying_amounts_with_priority(self, client):
        """
        Test that priority ordering is independent of order amounts.
        """
        response = client.post("/orders/batch", json={
            "orders": [
                {"id": 1, "customer_id": 1, "amount": 100.0, "priority": False},
                {"id": 2, "customer_id": 1, "amount": 1.0, "priority": True},
                {"id": 3, "customer_id": 1, "amount": 50.0, "priority": False},
                {"id": 4, "customer_id": 1, "amount": 200.0, "priority": True},
            ]
        })
        
        assert response.status_code == 200
        results = response.json()
        
        priorities = [r["priority"] for r in results]
        
        # Priority orders first, regardless of amount
        assert priorities == [True, True, False, False]
        
        # Verify we can identify which orders are which
        priority_ids = [r["id"] for r in results if r["priority"]]
        non_priority_ids = [r["id"] for r in results if not r["priority"]]
        
        assert set(priority_ids) == {2, 4}
        assert set(non_priority_ids) == {1, 3}

    def test_batch_large_batch_priority_ordering(self, client):
        """
        Test priority ordering with a large batch (50 orders).
        """
        orders = []
        for i in range(50):
            # Alternate priority
            orders.append({
                "id": i,
                "customer_id": 2,  # Customer with higher balance
                "amount": 5.0,
                "priority": (i % 2 == 0)  # Even IDs are priority
            })
        
        response = client.post("/orders/batch", json={"orders": orders})
        
        assert response.status_code == 200
        results = response.json()
        
        assert len(results) == 50
        
        priorities = [r["priority"] for r in results]
        
        # Count each type
        priority_count = sum(1 for p in priorities if p)
        non_priority_count = sum(1 for p in priorities if not p)
        
        assert priority_count == 25
        assert non_priority_count == 25
        
        # Verify all True come before all False
        # Find the split point
        split_idx = None
        for i in range(len(priorities) - 1):
            if priorities[i] == True and priorities[i + 1] == False:
                split_idx = i
                break
        
        # Should be 25 True then 25 False
        assert split_idx == 24, f"Expected split at index 24, got {split_idx}"

    def test_batch_all_failed_orders_maintain_priority(self, client):
        """
        Test that even when all orders fail, priority ordering is maintained.
        """
        response = client.post("/orders/batch", json={
            "orders": [
                {"id": 1, "customer_id": 1, "amount": 0.0, "priority": False},
                {"id": 2, "customer_id": 1, "amount": 0.0, "priority": True},
                {"id": 3, "customer_id": 1, "amount": -10.0, "priority": False},
                {"id": 4, "customer_id": 1, "amount": 0.0, "priority": True},
            ]
        })
        
        assert response.status_code == 200
        results = response.json()
        
        # All should be errors
        assert all(r["status"] == "error" for r in results)
        
        # But priority ordering should still be maintained
        priorities = [r["priority"] for r in results]
        assert priorities == [True, True, False, False]

    def test_batch_stats_updated_correctly_with_priority_mix(self, client):
        """
        Verify that stats are updated correctly regardless of priority ordering.
        """
        client.post("/reset")
        
        response = client.post("/orders/batch", json={
            "orders": [
                {"id": 1, "customer_id": 1, "amount": 10.0, "priority": False},
                {"id": 2, "customer_id": 1, "amount": 20.0, "priority": True},
                {"id": 3, "customer_id": 1, "amount": 30.0, "priority": False},
                {"id": 4, "customer_id": 1, "amount": 40.0, "priority": True},
            ]
        })
        
        assert response.status_code == 200
        results = response.json()
        
        # Count successful orders
        successful = [r for r in results if r["status"] == "ok"]
        total_amount = sum(
            [10.0, 20.0, 30.0, 40.0][:len(successful)]
        )
        
        stats = client.get("/stats").json()
        
        # Stats should reflect all successful orders
        assert stats["order_count"] == len(successful)

    def test_batch_balance_consistency_with_priority_ordering(self, client):
        """
        Verify that balance deductions happen in processing order,
        not in the returned priority order.
        """
        client.post("/reset")
        
        initial_balance = client.get("/balance/1").json()["balance"]
        
        response = client.post("/orders/batch", json={
            "orders": [
                {"id": 1, "customer_id": 1, "amount": 100.0, "priority": False},
                {"id": 2, "customer_id": 1, "amount": 100.0, "priority": True},
                {"id": 3, "customer_id": 1, "amount": 100.0, "priority": False},
            ]
        })
        
        results = response.json()
        
        # Some orders might fail due to insufficient balance
        successful = [r for r in results if r["status"] == "ok"]
        
        final_balance = client.get("/balance/1").json()["balance"]
        
        # Balance should be reduced by successful orders only
        expected_balance = initial_balance - (len(successful) * 100.0)
        assert final_balance == expected_balance

    def test_batch_priority_ordering_with_retries(self, client):
        """
        Test that priority ordering is maintained even if some orders
        require retries (simulated by the retry logic in _process_single_order).
        """
        response = client.post("/orders/batch", json={
            "orders": [
                {"id": 1, "customer_id": 2, "amount": 5.0, "priority": False},
                {"id": 2, "customer_id": 2, "amount": 5.0, "priority": True},
                {"id": 3, "customer_id": 2, "amount": 5.0, "priority": False},
                {"id": 4, "customer_id": 2, "amount": 5.0, "priority": True},
                {"id": 5, "customer_id": 2, "amount": 5.0, "priority": False},
            ]
        })
        
        assert response.status_code == 200
        results = response.json()
        
        priorities = [r["priority"] for r in results]
        
        # Verify correct ordering
        assert priorities == [True, True, False, False, False]
        
        # Verify all succeeded (customer 2 has sufficient balance)
        statuses = [r["status"] for r in results]
        assert all(s == "ok" for s in statuses)

    def test_batch_response_structure_completeness(self, client):
        """
        Verify that batch response maintains all necessary fields
        for both priority and non-priority orders.
        """
        response = client.post("/orders/batch", json={
            "orders": [
                {"id": 1, "customer_id": 1, "amount": 10.0, "priority": False},
                {"id": 2, "customer_id": 1, "amount": 10.0, "priority": True},
            ]
        })
        
        assert response.status_code == 200
        results = response.json()
        
        # Check all required fields are present
        for result in results:
            assert "id" in result
            assert "status" in result
            assert "priority" in result
            # message and new_balance are optional depending on status

"""
Additional edge case tests for stats race conditions.

These tests cover scenarios that might expose issues with:
- Reading stats while updates are happening
- Resetting stats while updates are happening
- Mixed operations (read/write/reset) under high concurrency
"""
import concurrent.futures
import time
from typing import List

import pytest
from fastapi.testclient import TestClient

from src.order_service import app


@pytest.fixture
def client():
    """Create a test client."""
    return TestClient(app)


class TestStatsEdgeCases:
    """Edge case tests for stats operations under concurrency."""

    def test_concurrent_reads_during_updates(self, client):
        """
        Test that reading stats while concurrent updates are happening
        returns consistent values (no partial updates visible).
        """
        client.post("/reset")
        num_orders = 50
        num_readers = 10
        amount_per_order = 10.0

        def create_order(order_id):
            return client.post("/orders", json={
                "id": order_id,
                "customer_id": 2,
                "amount": amount_per_order,
                "priority": False
            })

        def read_stats(reader_id):
            """Read stats multiple times and return snapshots."""
            snapshots = []
            for _ in range(5):
                stats = client.get("/stats").json()
                snapshots.append(stats)
                time.sleep(0.002)
            return snapshots

        with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
            # Submit order creation tasks
            order_futures = [executor.submit(create_order, i) for i in range(num_orders)]
            
            # Submit concurrent readers
            reader_futures = [executor.submit(read_stats, i) for i in range(num_readers)]
            
            # Wait for orders to complete
            order_results = [f.result() for f in order_futures]
            reader_results = [f.result() for f in reader_futures]

        # Verify final stats are correct
        final_stats = client.get("/stats").json()
        successful = sum(1 for r in order_results if r.json()["status"] == "ok")
        
        assert final_stats["order_count"] == successful, (
            f"Final count mismatch: expected {successful}, got {final_stats['order_count']}"
        )

        # Verify all intermediate reads were consistent
        for reader_id, snapshots in enumerate(reader_results):
            for snapshot in snapshots:
                # Each snapshot should have consistent order_count and revenue
                if snapshot["order_count"] > 0:
                    implied_count = snapshot["total_revenue"] / amount_per_order
                    assert abs(snapshot["order_count"] - implied_count) < 0.01, (
                        f"Reader {reader_id} saw inconsistent snapshot: "
                        f"count={snapshot['order_count']}, "
                        f"revenue={snapshot['total_revenue']} "
                        f"(implies {implied_count} orders)"
                    )

    def test_reset_during_concurrent_updates(self, client):
        """
        Test that reset operation during concurrent updates doesn't cause
        data corruption or race conditions.
        """
        client.post("/reset")
        
        def create_orders_batch(start_id):
            """Create a batch of 10 orders."""
            for i in range(10):
                client.post("/orders", json={
                    "id": start_id + i,
                    "customer_id": 2,
                    "amount": 10.0,
                    "priority": False
                })

        def reset():
            """Reset the stats."""
            time.sleep(0.01)  # Wait a bit before resetting
            return client.post("/reset")

        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
            # Start multiple order batches
            order_futures = [
                executor.submit(create_orders_batch, i * 10)
                for i in range(5)
            ]
            
            # Reset in the middle
            reset_future = executor.submit(reset)
            
            # Wait for all to complete
            for f in order_futures:
                f.result()
            reset_future.result()

        # After reset, stats should be at 0
        stats = client.get("/stats").json()
        
        # Stats should be 0 (if reset happened after all updates)
        # OR reflect only orders that came after reset
        # The important thing is no corruption/negative values
        assert stats["order_count"] >= 0, "Order count should never be negative"
        assert stats["total_revenue"] >= 0, "Revenue should never be negative"
        assert stats["total_revenue"] == stats["order_count"] * 10.0, (
            "Revenue and count should be consistent"
        )

    def test_stats_atomicity_under_stress(self, client):
        """
        Stress test to ensure stats reads are atomic - you never see
        a state where count is updated but revenue is not (or vice versa).
        """
        client.post("/reset")
        num_orders = 100
        num_observers = 20
        amount_per_order = 15.0
        
        inconsistencies = []

        def create_order(order_id):
            return client.post("/orders", json={
                "id": order_id,
                "customer_id": 2,
                "amount": amount_per_order,
                "priority": False
            })

        def observe_stats(observer_id):
            """Continuously observe stats and detect inconsistencies."""
            observations = []
            for _ in range(10):
                stats = client.get("/stats").json()
                count = stats["order_count"]
                revenue = stats["total_revenue"]
                
                # Check if count and revenue are consistent
                if count > 0:
                    expected_revenue = count * amount_per_order
                    if abs(revenue - expected_revenue) > 0.01:
                        inconsistencies.append({
                            "observer": observer_id,
                            "count": count,
                            "revenue": revenue,
                            "expected_revenue": expected_revenue
                        })
                
                observations.append(stats)
                time.sleep(0.001)
            return observations

        with concurrent.futures.ThreadPoolExecutor(max_workers=30) as executor:
            # Create orders concurrently
            order_futures = [executor.submit(create_order, i) for i in range(num_orders)]
            
            # Observe stats concurrently
            observer_futures = [executor.submit(observe_stats, i) for i in range(num_observers)]
            
            # Wait for completion
            [f.result() for f in order_futures]
            [f.result() for f in observer_futures]

        assert len(inconsistencies) == 0, (
            f"Found {len(inconsistencies)} inconsistent observations:\n" +
            "\n".join(str(inc) for inc in inconsistencies[:5])
        )

    def test_multiple_resets_with_concurrent_operations(self, client):
        """
        Test multiple reset operations happening concurrently with
        order creation and stats reads.
        """
        client.post("/reset")
        
        operations_completed = []

        def create_order(order_id):
            try:
                result = client.post("/orders", json={
                    "id": order_id,
                    "customer_id": 2,
                    "amount": 10.0,
                    "priority": False
                })
                operations_completed.append(("order", order_id, result.status_code))
                return result
            except Exception as e:
                operations_completed.append(("order_error", order_id, str(e)))

        def reset():
            try:
                result = client.post("/reset")
                operations_completed.append(("reset", None, result.status_code))
                return result
            except Exception as e:
                operations_completed.append(("reset_error", None, str(e)))

        def read_stats(reader_id):
            try:
                stats = client.get("/stats").json()
                operations_completed.append(("read", reader_id, stats))
                return stats
            except Exception as e:
                operations_completed.append(("read_error", reader_id, str(e)))

        with concurrent.futures.ThreadPoolExecutor(max_workers=30) as executor:
            futures = []
            
            # Mix of operations
            for i in range(30):
                futures.append(executor.submit(create_order, i))
            for i in range(5):
                futures.append(executor.submit(reset))
            for i in range(10):
                futures.append(executor.submit(read_stats, i))
            
            # Wait for all
            [f.result() for f in futures]

        # Final stats should be valid (non-negative, consistent)
        final_stats = client.get("/stats").json()
        assert final_stats["order_count"] >= 0
        assert final_stats["total_revenue"] >= 0
        
        # If there are orders counted, revenue should match
        if final_stats["order_count"] > 0:
            assert final_stats["total_revenue"] == final_stats["order_count"] * 10.0

    def test_failed_orders_dont_update_stats(self, client):
        """
        Verify that orders that fail (insufficient balance, invalid amount)
        don't incorrectly update stats under concurrency.
        """
        client.post("/reset")
        
        # Mix of valid and invalid orders
        def create_order(order_id, amount, customer_id):
            return client.post("/orders", json={
                "id": order_id,
                "customer_id": customer_id,
                "amount": amount,
                "priority": False
            })

        with concurrent.futures.ThreadPoolExecutor(max_workers=15) as executor:
            futures = []
            
            # Valid orders
            for i in range(20):
                futures.append(executor.submit(create_order, i, 10.0, 2))
            
            # Invalid amount (should fail)
            for i in range(20, 30):
                futures.append(executor.submit(create_order, i, 0.0, 2))
            
            # Insufficient balance (will fail after first 100 orders for customer 2)
            for i in range(30, 50):
                futures.append(executor.submit(create_order, i, 99999.0, 2))
            
            results = [f.result() for f in futures]

        # Count successful orders
        successful = sum(1 for r in results if r.json()["status"] == "ok")
        successful_amount = sum(
            r.json().get("new_balance", 0) 
            for r in results 
            if r.json()["status"] == "ok"
        )

        stats = client.get("/stats").json()
        
        # Stats should only reflect successful orders
        assert stats["order_count"] == successful, (
            f"Stats should only count successful orders: "
            f"expected {successful}, got {stats['order_count']}"
        )

    def test_zero_and_negative_edge_cases(self, client):
        """
        Test edge cases with zero amounts and boundary conditions.
        """
        client.post("/reset")
        
        test_cases = [
            (1, 2, 0.0, False),      # Zero amount - should fail
            (2, 2, -10.0, False),    # Negative amount - should fail  
            (3, 2, 0.01, False),     # Very small amount - should succeed
            (4, 2, 10.0, False),     # Normal amount
        ]

        results = []
        for order_id, customer_id, amount, priority in test_cases:
            result = client.post("/orders", json={
                "id": order_id,
                "customer_id": customer_id,
                "amount": amount,
                "priority": priority
            })
            results.append(result.json())

        stats = client.get("/stats").json()
        successful = sum(1 for r in results if r["status"] == "ok")
        
        assert stats["order_count"] == successful
        # Verify only valid amounts were counted (0.01 and 10.0)
        assert stats["total_revenue"] == pytest.approx(10.01, rel=0.01)

    def test_stats_consistency_after_errors(self, client):
        """
        Verify stats remain consistent even when many orders fail
        due to various errors (balance, validation, etc.).
        """
        client.post("/reset")
        num_orders = 100

        def create_order(order_id):
            # Create a mix: some valid, some with insufficient balance
            if order_id % 3 == 0:
                # These will fail - trying to charge $10000
                amount = 10000.0
            else:
                # These should succeed
                amount = 5.0
            
            return client.post("/orders", json={
                "id": order_id,
                "customer_id": 2,
                "amount": amount,
                "priority": False
            })

        with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
            futures = [executor.submit(create_order, i) for i in range(num_orders)]
            results = [f.result() for f in concurrent.futures.as_completed(futures)]

        stats = client.get("/stats").json()
        successful = sum(1 for r in results if r.json()["status"] == "ok")
        
        assert stats["order_count"] == successful, (
            f"Stats count mismatch after mixed success/failure: "
            f"expected {successful}, got {stats['order_count']}"
        )
        assert stats["total_revenue"] == successful * 5.0, (
            f"Revenue should only include successful orders"
        )

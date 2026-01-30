"""
Test suite to diagnose race conditions in stats update logic.

These tests help identify the root cause of concurrent stats update failures.
The issue is in the _update_daily_stats function which has a read-modify-write
race condition without proper synchronization.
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


class TestStatsRaceCondition:
    """Tests to diagnose the stats update race condition."""

    def test_sequential_stats_update(self, client):
        """
        Baseline test: Sequential order processing should work correctly.
        This verifies the logic works when there's no concurrency.
        """
        client.post("/reset")
        num_orders = 20
        amount_per_order = 10.0

        for i in range(num_orders):
            response = client.post("/orders", json={
                "id": i,
                "customer_id": 2,
                "amount": amount_per_order,
                "priority": False
            })
            assert response.status_code == 200

        stats = client.get("/stats").json()
        
        assert stats["order_count"] == num_orders, (
            f"Sequential: Expected {num_orders} orders but got {stats['order_count']}"
        )
        assert stats["total_revenue"] == num_orders * amount_per_order, (
            f"Sequential: Expected revenue {num_orders * amount_per_order} but got {stats['total_revenue']}"
        )

    def test_concurrent_stats_small_batch(self, client):
        """
        Test with a small number of concurrent orders (10).
        This helps isolate whether the issue occurs with low concurrency.
        """
        client.post("/reset")
        num_orders = 10
        amount_per_order = 10.0

        def create_order(order_id):
            return client.post("/orders", json={
                "id": order_id,
                "customer_id": 2,
                "amount": amount_per_order,
                "priority": False
            })

        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as executor:
            futures = [executor.submit(create_order, i) for i in range(num_orders)]
            results = [f.result() for f in concurrent.futures.as_completed(futures)]

        stats = client.get("/stats").json()
        successful = sum(1 for r in results if r.json()["status"] == "ok")

        assert stats["order_count"] == successful, (
            f"Small batch: Stats show {stats['order_count']} orders but {successful} succeeded"
        )
        assert stats["total_revenue"] == successful * amount_per_order, (
            f"Small batch: Expected revenue {successful * amount_per_order} but got {stats['total_revenue']}"
        )

    def test_concurrent_stats_revenue_accuracy(self, client):
        """
        Test that both order_count AND total_revenue are updated correctly.
        This checks if both fields suffer from the race condition.
        """
        client.post("/reset")
        num_orders = 50
        amount_per_order = 15.0

        def create_order(order_id):
            return client.post("/orders", json={
                "id": order_id,
                "customer_id": 2,
                "amount": amount_per_order,
                "priority": False
            })

        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
            futures = [executor.submit(create_order, i) for i in range(num_orders)]
            results = [f.result() for f in concurrent.futures.as_completed(futures)]

        stats = client.get("/stats").json()
        successful = sum(1 for r in results if r.json()["status"] == "ok")
        expected_revenue = successful * amount_per_order

        count_matches = stats["order_count"] == successful
        revenue_matches = stats["total_revenue"] == expected_revenue

        assert count_matches and revenue_matches, (
            f"Concurrent updates failed:\n"
            f"  order_count: expected {successful}, got {stats['order_count']} ({'OK' if count_matches else 'FAIL'})\n"
            f"  total_revenue: expected {expected_revenue}, got {stats['total_revenue']} ({'OK' if revenue_matches else 'FAIL'})"
        )

    def test_multiple_customers_concurrent(self, client):
        """
        Test concurrent orders from different customers.
        This verifies if the race condition affects stats regardless of customer.
        """
        client.post("/reset")
        orders_per_customer = 25
        num_customers = 4
        total_orders = orders_per_customer * num_customers

        def create_order(order_id, customer_id):
            return client.post("/orders", json={
                "id": order_id,
                "customer_id": customer_id,
                "amount": 10.0,
                "priority": False
            })

        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
            futures = []
            order_id = 0
            for customer_id in range(1, num_customers + 1):
                for _ in range(orders_per_customer):
                    futures.append(executor.submit(create_order, order_id, customer_id))
                    order_id += 1
            
            results = [f.result() for f in concurrent.futures.as_completed(futures)]

        stats = client.get("/stats").json()
        successful = sum(1 for r in results if r.json()["status"] == "ok")

        assert stats["order_count"] == successful, (
            f"Multi-customer: Stats show {stats['order_count']} orders but {successful} succeeded"
        )

    def test_high_concurrency_stress(self, client):
        """
        Stress test with high concurrency (20 workers, 100 orders).
        This maximizes the likelihood of exposing the race condition.
        """
        client.post("/reset")
        num_orders = 100
        amount_per_order = 10.0

        def create_order(order_id):
            return client.post("/orders", json={
                "id": order_id,
                "customer_id": 2,
                "amount": amount_per_order,
                "priority": False
            })

        with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
            futures = [executor.submit(create_order, i) for i in range(num_orders)]
            results = [f.result() for f in concurrent.futures.as_completed(futures)]

        stats = client.get("/stats").json()
        successful = sum(1 for r in results if r.json()["status"] == "ok")

        # Calculate the data loss percentage
        loss_percentage = ((successful - stats["order_count"]) / successful * 100) if successful > 0 else 0

        assert stats["order_count"] == successful, (
            f"High concurrency stress test:\n"
            f"  Expected: {successful} orders\n"
            f"  Got: {stats['order_count']} orders\n"
            f"  Lost: {successful - stats['order_count']} orders ({loss_percentage:.1f}% data loss)\n"
            f"  This demonstrates the race condition in _update_daily_stats()"
        )

    def test_stats_incremental_accuracy(self, client):
        """
        Test that stats are accurate at multiple checkpoints during concurrent execution.
        This helps identify if the race condition compounds over time.
        """
        client.post("/reset")
        batches = 5
        orders_per_batch = 20
        
        total_successful = 0
        
        for batch_num in range(batches):
            def create_order(order_id):
                return client.post("/orders", json={
                    "id": order_id,
                    "customer_id": 2,
                    "amount": 10.0,
                    "priority": False
                })

            batch_start_id = batch_num * orders_per_batch
            with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
                futures = [
                    executor.submit(create_order, batch_start_id + i)
                    for i in range(orders_per_batch)
                ]
                results = [f.result() for f in concurrent.futures.as_completed(futures)]
            
            batch_successful = sum(1 for r in results if r.json()["status"] == "ok")
            total_successful += batch_successful
            
            stats = client.get("/stats").json()
            
            # Check after each batch
            if stats["order_count"] != total_successful:
                pytest.fail(
                    f"After batch {batch_num + 1}:\n"
                    f"  Total successful orders: {total_successful}\n"
                    f"  Stats order_count: {stats['order_count']}\n"
                    f"  Discrepancy: {total_successful - stats['order_count']} orders missing\n"
                    f"  Race condition is accumulating errors across batches"
                )

    def test_order_count_vs_revenue_consistency(self, client):
        """
        Test if order_count and total_revenue stay consistent with each other.
        If they both have race conditions, they might lose data at different rates.
        """
        client.post("/reset")
        num_orders = 80
        amount_per_order = 12.5

        def create_order(order_id):
            return client.post("/orders", json={
                "id": order_id,
                "customer_id": 2,
                "amount": amount_per_order,
                "priority": False
            })

        with concurrent.futures.ThreadPoolExecutor(max_workers=15) as executor:
            futures = [executor.submit(create_order, i) for i in range(num_orders)]
            results = [f.result() for f in concurrent.futures.as_completed(futures)]

        stats = client.get("/stats").json()
        successful = sum(1 for r in results if r.json()["status"] == "ok")
        
        # Check if revenue matches order_count * amount
        implied_count_from_revenue = stats["total_revenue"] / amount_per_order
        
        assert stats["order_count"] == implied_count_from_revenue, (
            f"Order count and revenue are inconsistent:\n"
            f"  order_count: {stats['order_count']}\n"
            f"  total_revenue: {stats['total_revenue']}\n"
            f"  Implied count from revenue: {implied_count_from_revenue}\n"
            f"  Both fields suffer from race conditions but lose different amounts of data"
        )

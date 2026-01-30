"""
Critical test to verify that get_stats and reset operations are thread-safe.

IMPORTANT: This test verifies that reading and resetting stats use proper
synchronization with the _stats_lock to prevent torn reads and inconsistent states.
"""
import concurrent.futures
import pytest
from fastapi.testclient import TestClient

from src.order_service import app


@pytest.fixture
def client():
    """Create a test client."""
    return TestClient(app)


class TestStatsReadResetSafety:
    """Tests to ensure get_stats and reset operations are thread-safe."""

    def test_no_torn_reads_during_updates(self, client):
        """
        Critical test: Ensure that reading stats never returns a partially
        updated state (e.g., old count with new revenue or vice versa).
        
        This would fail if get_stats() doesn't use the lock properly.
        """
        client.post("/reset")
        num_orders = 200
        num_readers = 50
        amount_per_order = 10.0
        
        torn_reads = []

        def create_order(order_id):
            return client.post("/orders", json={
                "id": order_id,
                "customer_id": 2,
                "amount": amount_per_order,
                "priority": False
            })

        def aggressive_reader(reader_id):
            """Aggressively read stats many times."""
            for iteration in range(20):
                stats = client.get("/stats").json()
                count = stats["order_count"]
                revenue = stats["total_revenue"]
                
                # Check atomicity: count and revenue must match
                if count > 0:
                    expected_revenue = count * amount_per_order
                    # Allow small floating point tolerance
                    if abs(revenue - expected_revenue) > 0.001:
                        torn_reads.append({
                            "reader_id": reader_id,
                            "iteration": iteration,
                            "count": count,
                            "revenue": revenue,
                            "expected": expected_revenue,
                            "diff": revenue - expected_revenue
                        })

        with concurrent.futures.ThreadPoolExecutor(max_workers=60) as executor:
            # Submit order creators
            order_futures = [executor.submit(create_order, i) for i in range(num_orders)]
            
            # Submit aggressive readers
            reader_futures = [executor.submit(aggressive_reader, i) for i in range(num_readers)]
            
            # Wait for all
            [f.result() for f in order_futures]
            [f.result() for f in reader_futures]

        if torn_reads:
            pytest.fail(
                f"CRITICAL: Detected {len(torn_reads)} torn reads! "
                f"get_stats() is not using the lock properly.\n"
                f"First torn read: {torn_reads[0]}\n"
                f"This means readers can see count updated but not revenue (or vice versa)."
            )

    def test_reset_atomicity_with_concurrent_updates(self, client):
        """
        Test that reset operation is atomic - it either sees state before
        all concurrent updates or after, but never a partial state.
        """
        client.post("/reset")
        
        reset_stats_seen = []

        def create_batch(batch_id):
            """Create 10 orders rapidly."""
            for i in range(10):
                client.post("/orders", json={
                    "id": batch_id * 10 + i,
                    "customer_id": 2,
                    "amount": 10.0,
                    "priority": False
                })

        def reset_and_capture():
            """Reset and capture the stats right before reset."""
            stats_before = client.get("/stats").json()
            client.post("/reset")
            stats_after = client.get("/stats").json()
            reset_stats_seen.append({
                "before": stats_before,
                "after": stats_after
            })

        with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
            # Create multiple batches concurrently
            batch_futures = [executor.submit(create_batch, i) for i in range(10)]
            
            # Reset while updates are happening
            reset_future = executor.submit(reset_and_capture)
            
            # Wait for completion
            [f.result() for f in batch_futures]
            reset_future.result()

        # After reset, verify consistency
        final_stats = client.get("/stats").json()
        
        # Stats should be consistent
        if final_stats["order_count"] > 0:
            expected_revenue = final_stats["order_count"] * 10.0
            assert abs(final_stats["total_revenue"] - expected_revenue) < 0.01, (
                f"After reset with concurrent updates, stats are inconsistent: "
                f"count={final_stats['order_count']}, revenue={final_stats['total_revenue']}"
            )

    def test_reset_doesnt_cause_negative_values(self, client):
        """
        Ensure that reset with concurrent updates never causes negative
        or otherwise invalid stat values.
        """
        client.post("/reset")
        
        all_observed_stats = []

        def create_order(order_id):
            result = client.post("/orders", json={
                "id": order_id,
                "customer_id": 2,
                "amount": 10.0,
                "priority": False
            })
            # Observe stats after each order
            stats = client.get("/stats").json()
            all_observed_stats.append(stats)
            return result

        def reset():
            client.post("/reset")
            stats = client.get("/stats").json()
            all_observed_stats.append(stats)

        with concurrent.futures.ThreadPoolExecutor(max_workers=25) as executor:
            futures = []
            
            # Mix orders and resets
            for i in range(50):
                futures.append(executor.submit(create_order, i))
                if i % 10 == 0:
                    futures.append(executor.submit(reset))
            
            [f.result() for f in futures]

        # Check all observed stats for invalid values
        invalid_stats = [
            s for s in all_observed_stats
            if s["order_count"] < 0 or s["total_revenue"] < 0
        ]

        assert len(invalid_stats) == 0, (
            f"Found {len(invalid_stats)} observations with negative values: "
            f"{invalid_stats[:3]}"
        )

        # Also check for NaN or None
        invalid_types = [
            s for s in all_observed_stats
            if s["order_count"] is None or s["total_revenue"] is None
        ]

        assert len(invalid_types) == 0, (
            f"Found stats with None values: {invalid_types}"
        )

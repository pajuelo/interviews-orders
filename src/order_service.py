# src/order_service.py
import threading
import time
from typing import List, Optional

from fastapi import FastAPI
from pydantic import BaseModel

from .balance_service import deduct_balance, get_balance, reset_balances

app = FastAPI(title="Order Processing Service")

# Configuration constants
DEFAULT_MAX_RETRIES = 3
STATS_UPDATE_DELAY_SECONDS = 0.001  # Small delay to expose race conditions in tests


_daily_stats = {
    "total_revenue": 0.0,
    "order_count": 0,
}

_stats_lock = threading.Lock()


class OrderRequest(BaseModel):
    id: int
    customer_id: int
    amount: float
    priority: bool = False


class OrderResponse(BaseModel):
    id: int
    status: str
    priority: bool = False
    message: Optional[str] = None
    new_balance: Optional[float] = None


class BatchOrderRequest(BaseModel):
    orders: List[OrderRequest]


class StatsResponse(BaseModel):
    total_revenue: float
    order_count: int


def _update_daily_stats(amount: float) -> None:
    """Update daily statistics with the order amount."""
    with _stats_lock:
        current_revenue = _daily_stats["total_revenue"]
        current_count = _daily_stats["order_count"]

        time.sleep(STATS_UPDATE_DELAY_SECONDS)

        _daily_stats["total_revenue"] = current_revenue + amount
        _daily_stats["order_count"] = current_count + 1


def _process_single_order(order: OrderRequest, max_retries: int = DEFAULT_MAX_RETRIES) -> OrderResponse:
    """Process a single order: validate, deduct balance, update stats.
    
    Now with idempotency: Passing order.id to deduct_balance prevents
    double-charging on retries after ConnectionError.
    """
    if order.amount <= 0:
        return OrderResponse(
            id=order.id,
            status="error",
            priority=order.priority,
            message="Invalid order amount"
        )

    current_balance = get_balance(order.customer_id)
    if current_balance < order.amount:
        return OrderResponse(
            id=order.id,
            status="error",
            priority=order.priority,
            message=f"Insufficient balance: {current_balance} < {order.amount}"
        )

    last_error = None
    stats_updated = False
    
    for attempt in range(max_retries):
        try:
            # CRITICAL FIX: Pass order.id for idempotency
            # If this is a retry and balance was already deducted,
            # the balance service will return cached result
            result = deduct_balance(order.customer_id, order.amount, order_id=order.id)
            
            if result.success:
                # Only update stats once (idempotent)
                if not stats_updated:
                    _update_daily_stats(order.amount)
                    stats_updated = True

                return OrderResponse(
                    id=order.id,
                    status="ok",
                    priority=order.priority,
                    new_balance=result.new_balance
                )
            else:
                # Failed for business reason (insufficient balance, etc.)
                # Don't retry these
                return OrderResponse(
                    id=order.id,
                    status="error",
                    priority=order.priority,
                    message=result.error
                )
        except ConnectionError as e:
            # Network issue - safe to retry now that we have idempotency
            last_error = str(e)
            continue

    # All retries exhausted
    return OrderResponse(
        id=order.id,
        status="error",
        priority=order.priority,
        message=f"Balance service unavailable after {max_retries} retries: {last_error}"
    )


@app.post("/orders", response_model=OrderResponse)
def create_order(order: OrderRequest) -> OrderResponse:
    """Process a single order."""
    return _process_single_order(order)


@app.post("/orders/batch", response_model=List[OrderResponse])
def create_orders_batch(request: BatchOrderRequest) -> List[OrderResponse]:
    """
    Process a batch of orders.
    Orders are sorted by priority (priority orders first).
    """
    results = []
    for order in request.orders:
        result = _process_single_order(order)
        results.append(result)

    results = sorted(results, key=lambda x: x.priority, reverse=True)
    return results


@app.get("/stats", response_model=StatsResponse)
def get_stats() -> StatsResponse:
    """Get daily order statistics."""
    with _stats_lock:
        return StatsResponse(
            total_revenue=_daily_stats["total_revenue"],
            order_count=_daily_stats["order_count"]
        )


@app.post("/reset")
def reset_state():
    """Reset all state (for testing)."""
    global _daily_stats
    with _stats_lock:
        _daily_stats = {
            "total_revenue": 0.0,
            "order_count": 0,
        }
    reset_balances()
    return {"status": "reset complete"}


@app.get("/balance/{customer_id}")
def check_balance(customer_id: int) -> dict:
    """Check a customer's current balance."""
    balance = get_balance(customer_id)
    return {"customer_id": customer_id, "balance": balance}

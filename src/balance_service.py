# src/balance_service.py
"""
External customer balance service stub.

This simulates an external microservice that manages customer account balances.
Orders should deduct from customer balances when processed.

NOW WITH IDEMPOTENCY: Each order can only be processed once using its order_id.
"""
import time
import random
import threading
from dataclasses import dataclass
from typing import Dict, Optional

# Configuration constants
NETWORK_FAILURE_RATE = 0.1  # 10% chance of ConnectionError
MIN_LATENCY_SECONDS = 0.01
MAX_LATENCY_SECONDS = 0.05

# Initial customer balances
INITIAL_BALANCES = {
    1: 500.00,
    2: 1000.00,
    3: 250.00,
    4: 750.00,
    5: 100.00,
}


@dataclass
class BalanceResponse:
    success: bool
    customer_id: int
    new_balance: float
    error: Optional[str] = None


_customer_balances: Dict[int, float] = dict(INITIAL_BALANCES)

# Idempotency: Track processed orders to prevent double-charging
_processed_orders: Dict[int, BalanceResponse] = {}
_balance_lock = threading.Lock()


def get_balance(customer_id: int) -> float:
    """Get current balance for a customer."""
    return _customer_balances.get(customer_id, 0.0)


def deduct_balance(customer_id: int, amount: float, order_id: Optional[int] = None) -> BalanceResponse:
    """Deduct amount from customer balance with idempotency.
    
    Args:
        customer_id: The customer whose balance to deduct from
        amount: The amount to deduct
        order_id: Unique order identifier for idempotency (prevents duplicate charges)
    
    Returns:
        BalanceResponse with success status and new balance
    
    Note:
        If order_id is provided and was already processed, returns the cached result
        without deducting again. This prevents double-charging on retries.
    """
    # Simulate network latency
    time.sleep(random.uniform(MIN_LATENCY_SECONDS, MAX_LATENCY_SECONDS))

    # Atomic check-and-add pattern for idempotency
    with _balance_lock:
        # Check if this order was already processed (idempotency check)
        if order_id is not None and order_id in _processed_orders:
            # Return cached result - prevents double-charging
            return _processed_orders[order_id]
        
        # Simulate random connection failures BEFORE processing
        # This is safe because we haven't modified state yet
        if random.random() < NETWORK_FAILURE_RATE:
            raise ConnectionError("Balance service temporarily unavailable")
        
        # Check balance
        current_balance = _customer_balances.get(customer_id, 0.0)
        
        if current_balance < amount:
            result = BalanceResponse(
                success=False,
                customer_id=customer_id,
                new_balance=current_balance,
                error="Insufficient balance"
            )
        else:
            # Deduct balance
            new_balance = current_balance - amount
            _customer_balances[customer_id] = new_balance
            
            result = BalanceResponse(
                success=True,
                customer_id=customer_id,
                new_balance=new_balance
            )
        
        # Cache result for idempotency (only if order_id provided)
        if order_id is not None:
            _processed_orders[order_id] = result
        
        return result


def reset_balances() -> None:
    """Reset balances to initial state (for testing)."""
    global _customer_balances, _processed_orders
    with _balance_lock:
        _customer_balances = dict(INITIAL_BALANCES)
        _processed_orders.clear()

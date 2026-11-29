"""Transactional stock operations used by the HTTP API."""
from datetime import datetime, timedelta, timezone
from sqlalchemy import text, update
from sqlalchemy.orm import Session
from .models import CustomerOrder, InventoryBalance, InventoryAlert, Product, StockMovement

def reserve_order(db: Session, product_id: int, quantity: int, key: str, location_id: int | None = None):
    """Reserve available units in one conditional write, safe under concurrent requests."""
    # SQLite's default transaction is deferred. Acquire its single writer slot before
    # reading availability so concurrent reservations serialize instead of racing.
    db.commit()
    db.execute(text("BEGIN IMMEDIATE"))
    prior = db.query(CustomerOrder).filter_by(idempotency_key=key).first()
    if prior:
        if prior.product_id != product_id or prior.quantity != quantity:
            db.rollback()
            raise ValueError("Idempotency key was already used for a different order")
        db.commit()
        return prior
    candidates = db.query(InventoryBalance).filter_by(product_id=product_id)
    balances = candidates.order_by(InventoryBalance.location_id).all()
    if location_id is not None:
        balances.sort(key=lambda b: (b.location_id != location_id, b.location_id))
    order = CustomerOrder(idempotency_key=key, product_id=product_id, quantity=quantity, status="Rejected")
    for balance in balances:
        result = db.execute(update(InventoryBalance).where(
            InventoryBalance.id == balance.id,
            InventoryBalance.physical_stock - InventoryBalance.reserved_stock >= quantity,
        ).values(reserved_stock=InventoryBalance.reserved_stock + quantity))
        if result.rowcount == 1:
            order.location_id = balance.location_id
            order.status = "Reserved"
            order.expires_at = datetime.now(timezone.utc) + timedelta(minutes=15)
            db.add(order); db.flush()
            db.add(StockMovement(product_id=product_id, location_id=balance.location_id, movement_type="Reserve", quantity=quantity, reference=f"Order {order.id}"))
            db.commit(); db.refresh(order)
            return order
    db.add(order)
    db.add(InventoryAlert(product_id=product_id, location_id=location_id, kind="ReservationRejected", message=f"Order for {quantity} units rejected: insufficient available stock."))
    db.commit(); db.refresh(order)
    return order

def release_order(db: Session, order: CustomerOrder, status: str):
    if order.status not in {"Reserved", "Confirmed"}:
        return
    if status == "Confirmed":
        # Confirmation keeps the stock promise; it only stops the 15-minute
        # reservation expiry from releasing a buyer-confirmed order.
        order.status = status
        order.expires_at = None
        db.commit()
        return
    balance = db.query(InventoryBalance).filter_by(product_id=order.product_id, location_id=order.location_id).with_for_update().one()
    if status == "Fulfilled":
        balance.physical_stock -= order.quantity
        balance.reserved_stock -= order.quantity
        product = db.get(Product, order.product_id)
        product.stock -= order.quantity
        movement = "GoodsIssue"
    else:
        balance.reserved_stock -= order.quantity
        movement = "Release"
    db.add(StockMovement(product_id=order.product_id, location_id=order.location_id, movement_type=movement, quantity=order.quantity, reference=f"Order {order.id}"))
    order.status = status
    order.expires_at = None
    db.commit()

def expire_reservations(db: Session):
    now = datetime.now(timezone.utc)
    rows = db.query(CustomerOrder).filter(CustomerOrder.status == "Reserved", CustomerOrder.expires_at <= now).all()
    for order in rows:
        release_order(db, order, "Expired")
    return len(rows)

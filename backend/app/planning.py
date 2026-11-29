"""Explainable reorder math, kept separate for easy classroom review."""

def calculate_plan(average_daily_demand: float, lead_time_days: int, stock: int, max_stock: int) -> dict:
    """Return lead-time demand, three-day safety stock, reorder point and buy qty."""
    avg = max(0.0, float(average_daily_demand))
    lead_demand = avg * lead_time_days
    safety = max(1, round(avg * 3))
    reorder_point = round(lead_demand + safety)
    # Replenish to the reorder point: lead-time coverage plus the safety buffer.
    suggested = max(0, min(max_stock, reorder_point - stock))
    return {"average_daily_demand": round(avg, 2), "lead_time_demand": round(lead_demand, 1),
            "safety_stock": safety, "reorder_point": reorder_point, "suggested_quantity": suggested}

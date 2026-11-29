import unittest
from app.planning import calculate_plan

class PlanningFormulaTests(unittest.TestCase):
    def test_lead_time_safety_reorder_and_purchase_quantity(self):
        result = calculate_plan(4, 8, 11, 80)
        self.assertEqual(result, {
            "average_daily_demand": 4, "lead_time_demand": 32.0,
            "safety_stock": 12, "reorder_point": 44,
            "suggested_quantity": 33,
        })

    def test_no_suggestion_when_target_is_already_met(self):
        result = calculate_plan(1, 5, 60, 100)
        self.assertEqual(result["suggested_quantity"], 0)

    def test_suggested_quantity_is_capped_at_maximum(self):
        result = calculate_plan(4, 8, 0, 20)
        self.assertEqual(result["suggested_quantity"], 20)

    def test_zero_demand_still_has_minimum_safety_buffer(self):
        result = calculate_plan(0, 7, 0, 25)
        self.assertEqual(result["safety_stock"], 1)
        self.assertEqual(result["reorder_point"], 1)
        self.assertEqual(result["suggested_quantity"], 1)

if __name__ == "__main__":
    unittest.main()

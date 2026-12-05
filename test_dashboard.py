import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import app


class FirstOfMonth(datetime):
    @classmethod
    def now(cls, tz=None):
        value = cls(2026, 12, 1, 12)
        return value.replace(tzinfo=tz) if tz else value


def fee_row(student_id, name, status, payment_method, fee, collected):
    return {
        "id": str(student_id),
        "student_name": name,
        "parent_guardian": f"{name} Parent",
        "subjects": "Math",
        "status": status,
        "enrol_date": "2026-12-01",
        "payment_method": payment_method,
        "std_monthly_fee": fee,
        "months": {"Dec-26": collected},
    }


class DashboardOutstandingTests(unittest.TestCase):
    def dashboard_with_rows(self, rows, month="Dec-26"):
        with (
            patch("app.datetime", FirstOfMonth),
            patch("app.fee_tracker", return_value=rows),
            patch("app.current_branch_id", return_value="test-branch"),
            patch("app.centre_timezone", return_value=timezone.utc),
            patch("app.get_status_changes", return_value=[]),
            patch("app.recent_months", return_value=[month]),
        ):
            return app.dashboard(object(), month)

    def test_any_positive_payment_marks_month_paid_from_the_first(self):
        rows = [
            fee_row(1, "Tiny PAD", "C", "PAD", 100, 0.1),
            fee_row(2, "Unpaid Card", "C", "Credit Card", 80, 0),
            fee_row(3, "Paid Cash", "C", "Cash", 50, 50),
            fee_row(4, "Overpaid Cash", "C", "Cash", 50, 75),
            fee_row(5, "Inactive", "D", "PAD", 90, 0),
        ]

        result = self.dashboard_with_rows(rows)

        self.assertEqual(result["outstanding_balance"], 80)
        self.assertEqual(
            {row["student_name"]: row["balance"] for row in result["unpaid"]},
            {"Unpaid Card": 80},
        )
        self.assertEqual(result["by_payment_method"]["PAD"]["outstanding_balance"], 0)
        self.assertEqual(result["by_payment_method"]["Credit Card"]["outstanding_balance"], 80)
        self.assertEqual(result["by_payment_method"]["Cash"]["outstanding_balance"], 0)

    def test_future_selected_month_has_no_outstanding_before_it_starts(self):
        rows = [fee_row(1, "January Student", "C", "PAD", 100, 0)]

        result = self.dashboard_with_rows(rows, "Jan-27")

        self.assertEqual(result["outstanding_balance"], 0)
        self.assertEqual(result["unpaid"], [])

    def test_fee_tracker_treats_any_positive_current_month_payment_as_paid(self):
        students = [
            {"id": "1", "student_name": "Tiny Payment Student", "status": "C", "std_monthly_fee": 100, "subjects": "Math"},
            {"id": "2", "student_name": "Unpaid Student", "status": "C", "std_monthly_fee": 80, "subjects": "English"},
            {"id": "3", "student_name": "Paid Student", "status": "C", "std_monthly_fee": 60, "subjects": "Math"},
            {"id": "4", "student_name": "Inactive Student", "status": "D", "std_monthly_fee": 70, "subjects": "Math"},
        ]
        payments = {"1": {"Dec-26": 0.1}, "2": {"Dec-26": 0}, "3": {"Dec-26": 60}, "4": {"Dec-26": 0}}

        with (
            patch("app.get_payments", return_value=payments),
            patch("app.get_settings", return_value={"current_month": "Dec-26"}),
            patch("app.get_students", return_value=students),
        ):
            rows = app.fee_tracker(object())

        self.assertEqual([row["balance"] for row in rows], [0, 80, 0, 0])
        self.assertEqual([row["current_month_balance"] for row in rows], [0, 80, 0, 0])


if __name__ == "__main__":
    unittest.main()

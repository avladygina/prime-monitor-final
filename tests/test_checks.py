import unittest
from datetime import date, timedelta

import pandas as pd

from prime.checks import run_quality_checks


class TestChecks(unittest.TestCase):

    def setUp(self):
        self.target = date(2026, 6, 9)

        # Искусственные данные за 28 предыдущих дней
        # и анализируемый день.
        self.activity = pd.DataFrame([
            {
                "day": self.target - timedelta(days=i),
                "source": source,
                "row_count": 1000,
                "observed_hours": 24,
            }
            for i in range(29)
            for source in (
                "payments",
                "transactions",
                "service_usage",
                "support_tickets",
            )
        ])

        self.quality = pd.DataFrame([
            {
                "day": self.target,
                "check_name": "nonpositive_payments",
                "issue_count": 0,
            },
            {
                "day": self.target,
                "check_name": "duplicate_success_payments",
                "issue_count": 3,
            },
            {
                "day": self.target,
                "check_name": "reversed_sessions",
                "issue_count": 2,
            },
        ])

        self.subscriptions = pd.DataFrame([
            {
                "day": self.target,
                "cancelled_subscriptions": 100,
            }
        ])

        self.cancellations = pd.DataFrame([
            {
                "day": self.target,
                "acquisition_channel": "organic",
                "cancelled_subscriptions": 60,
            },
            {
                "day": self.target,
                "acquisition_channel": "social",
                "cancelled_subscriptions": 40,
            },
        ])

    def run_checks(self):
        return run_quality_checks(
            self.activity,
            self.quality,
            self.subscriptions,
            self.cancellations,
            self.target,
        )

    def get_result(self, source, check_name):
        return next(
            result for result in self.run_checks()
            if result.source == source
            and result.check_name == check_name
        )

    def test_normal_data(self):
        results = self.run_checks()

        self.assertEqual(len(results), 17)
        self.assertTrue(
            all(result.status == "ok" for result in results)
        )

    def test_missing_data(self):
        self.activity = self.activity[
            ~(
                (self.activity["day"] == self.target)
                & (self.activity["source"] == "payments")
            )
        ]

        result = self.get_result("payments", "data_presence")
        self.assertEqual(result.status, "warning")

    def test_low_volume(self):
        self.activity.loc[
            (self.activity["day"] == self.target)
            & (self.activity["source"] == "payments"),
            "row_count",
        ] = 400

        result = self.get_result("payments", "data_volume")
        self.assertEqual(result.status, "warning")
        self.assertEqual(result.actual, 40.0)

    def test_incomplete_hours(self):
        self.activity.loc[
            (self.activity["day"] == self.target)
            & (self.activity["source"] == "payments"),
            "observed_hours",
        ] = 12

        result = self.get_result("payments", "hour_coverage")
        self.assertEqual(result.status, "warning")

    def test_insufficient_history(self):
        self.activity = self.activity[
            self.activity["day"] == self.target
        ]

        result = self.get_result("payments", "data_volume")
        self.assertEqual(result.status, "not_checked")

    def test_nonpositive_payments(self):
        self.quality.loc[
            self.quality["check_name"] == "nonpositive_payments",
            "issue_count",
        ] = 5

        result = self.get_result(
            "payments", "nonpositive_payments"
        )
        self.assertEqual(result.status, "warning")

    def test_duplicate_payments(self):
        self.quality.loc[
            self.quality["check_name"] == "duplicate_success_payments",
            "issue_count",
        ] = 20

        result = self.get_result(
            "payments", "duplicate_success_payments"
        )
        self.assertEqual(result.status, "warning")

    def test_reversed_sessions(self):
        self.quality.loc[
            self.quality["check_name"] == "reversed_sessions",
            "issue_count",
        ] = 10

        result = self.get_result(
            "service_usage", "reversed_sessions"
        )
        self.assertEqual(result.status, "warning")

    def test_cancellation_reconciliation(self):
        self.cancellations.loc[0, "cancelled_subscriptions"] = 65

        result = self.get_result(
            "subscriptions", "cancellation_reconciliation"
        )
        self.assertEqual(result.status, "warning")
        self.assertEqual(result.actual, 5)

    def test_no_future_data(self):
        self.activity = self.activity[
            self.activity["day"]
            >= self.target - timedelta(days=6)
        ]

        future = pd.DataFrame([
            {
                "day": self.target + timedelta(days=1),
                "source": "payments",
                "row_count": 100000,
                "observed_hours": 24,
            }
        ])

        self.activity = pd.concat(
            [self.activity, future],
            ignore_index=True,
        )

        result = self.get_result("payments", "data_volume")
        self.assertEqual(result.status, "not_checked")

    def test_missing_subscriptions(self):
        self.subscriptions = self.subscriptions.iloc[:0]

        result = self.get_result(
            "subscriptions", "data_presence"
        )

        self.assertEqual(result.status, "warning")

    def test_zero_subscriptions(self):
        self.subscriptions["active_subscriptions"] = 0
        self.subscriptions["new_subscriptions"] = 0
        self.subscriptions["cancelled_subscriptions"] = 0

        self.cancellations = self.cancellations.iloc[:0]

        result = self.get_result(
            "subscriptions", "data_presence"
        )

        self.assertEqual(result.status, "ok")
        
if __name__ == "__main__":
    unittest.main()
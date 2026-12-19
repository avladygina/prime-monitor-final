"""Тесты расчётного модуля, без подключения к PostgreSQL/SQLite."""

import unittest
from datetime import date, timedelta

import pandas as pd

from prime.metrics import calculate_daily_metrics, calculate_weekly_metrics


START = date(2026, 6, 3)


def fixtures(days=7):
    payments = pd.DataFrame([
        {"day": START + timedelta(days=i), "payment_attempts": 10 + i,
         "successful_payments": 8 + i, "failed_payments": 2,
         "refunded_payments": 1, "revenue": 800 + 100 * i} for i in range(days)
    ])
    subscriptions = pd.DataFrame([
        {"day": START + timedelta(days=i), "active_subscriptions": 100 + i,
         "new_subscriptions": 3, "cancelled_subscriptions": 1}
        for i in range(days)
    ])
    quality = pd.DataFrame([
        {"day": START + timedelta(days=i), "source": source,
         "check_name": check, "status": "ok"}
        for i in range(days) for source, check in (
            ("payments", "data_presence"), ("subscriptions", "data_presence"),
            ("payments", "data_volume"), ("payments", "hour_coverage"),
            ("payments", "nonpositive_payments"), ("payments", "duplicate_success_payments"),
            ("cancellations", "cancellation_reconciliation"),
        )
    ])
    return payments, subscriptions, quality


class MetricsTests(unittest.TestCase):
    def test_daily_formulas_and_grain(self):
        payments, subscriptions, quality = fixtures(1)
        result = calculate_daily_metrics(payments, subscriptions, quality, START, START + timedelta(days=1)).iloc[0]
        self.assertEqual(result["revenue"], 800)
        self.assertEqual(result["avg_payment"], 100)
        self.assertAlmostEqual(result["failed_payment_rate"], 0.2)
        self.assertEqual(result["active_subscriptions"], 100)
        self.assertEqual(result["revenue_status"], "ok")

    def test_weekly_weighted_ratios_and_period_active(self):
        payments, subscriptions, quality = fixtures()
        result = calculate_weekly_metrics(
            payments, subscriptions, quality, 187339, START, START + timedelta(days=7)
        ).iloc[0]
        self.assertEqual(result["revenue"], 7700)
        self.assertEqual(result["successful_payments"], 77)
        self.assertEqual(result["avg_payment"], 100)
        self.assertAlmostEqual(result["failed_payment_rate"], 14 / 91)
        self.assertEqual(result["active_subscriptions"], 187339)
        self.assertEqual(result["new_subscriptions"], 21)
        self.assertEqual(result["cancelled_subscriptions"], 7)
        self.assertTrue(all(result[f"{name}_status"] == "ok" for name in (
            "revenue", "successful_payments", "avg_payment", "failed_payment_rate",
            "active_subscriptions", "new_subscriptions", "cancelled_subscriptions"
        )))

    def test_missing_payment_day_does_not_block_subscriptions(self):
        payments, subscriptions, quality = fixtures()
        payments = payments[payments["day"] != START]
        result = calculate_daily_metrics(payments, subscriptions, quality, START, START + timedelta(days=1))
        day = result[result["day"] == START].iloc[0]
        self.assertTrue(pd.isna(day["revenue"]))
        self.assertEqual(day["revenue_status"], "unavailable")
        self.assertEqual(day["active_subscriptions_status"], "ok")
        week = calculate_weekly_metrics(
            payments, subscriptions, quality, 120, START, START + timedelta(days=7)
        ).iloc[0]
        self.assertEqual(week["revenue_status"], "partial")
        self.assertEqual(week["new_subscriptions_status"], "ok")

    def test_zero_denominators_are_unavailable_not_zero(self):
        payments, subscriptions, quality = fixtures(1)
        payments.loc[0, ["payment_attempts", "successful_payments", "failed_payments", "revenue"]] = 0
        day = calculate_daily_metrics(payments, subscriptions, quality, START, START + timedelta(days=1)).iloc[0]
        self.assertEqual(day["revenue"], 0)
        self.assertEqual(day["revenue_status"], "ok")
        for metric in ("avg_payment", "failed_payment_rate"):
            self.assertTrue(pd.isna(day[metric]))
            self.assertEqual(day[f"{metric}_status"], "unavailable")

    def test_quality_warning_and_not_checked(self):
        payments, subscriptions, quality = fixtures(1)
        quality.loc[2, "status"] = "warning"
        quality.loc[1, "status"] = "not_checked"
        result = calculate_daily_metrics(payments, subscriptions, quality, START, START + timedelta(days=1)).iloc[0]
        self.assertEqual(result["revenue_status"], "partial")
        self.assertEqual(result["new_subscriptions_status"], "partial")

    def test_presence_warning_blocks_only_affected_source(self):
        payments, subscriptions, quality = fixtures(1)
        quality.loc[0, "status"] = "warning"
        result = calculate_daily_metrics(payments, subscriptions, quality, START, START + timedelta(days=1)).iloc[0]
        self.assertEqual(result["revenue_status"], "unavailable")
        self.assertTrue(pd.isna(result["revenue"]))
        self.assertEqual(result["new_subscriptions_status"], "ok")

    def test_nonpositive_payment_warning_does_not_block_count(self):
        payments, subscriptions, quality = fixtures(1)
        quality.loc[4, "status"] = "warning"
        result = calculate_daily_metrics(payments, subscriptions, quality, START, START + timedelta(days=1)).iloc[0]
        self.assertEqual(result["revenue_status"], "partial")
        self.assertEqual(result["successful_payments_status"], "ok")

    def test_period_active_dataframe_and_missing_period(self):
        payments, subscriptions, quality = fixtures()
        period = pd.DataFrame([{"period_start": START, "period_end": START + timedelta(days=7),
                                "active_subscriptions": 500}])
        result = calculate_weekly_metrics(payments, subscriptions, quality, period,
                                          START, START + timedelta(days=7)).iloc[0]
        self.assertEqual(result["active_subscriptions"], 500)
        missing = calculate_weekly_metrics(payments, subscriptions, quality, None,
                                           START, START + timedelta(days=7)).iloc[0]
        self.assertEqual(missing["active_subscriptions_status"], "unavailable")

    def test_missing_quality_is_not_ok(self):
        payments, subscriptions, quality = fixtures(1)
        result = calculate_daily_metrics(payments, subscriptions, quality.iloc[:0], START, START + timedelta(days=1)).iloc[0]
        self.assertEqual(result["revenue_status"], "partial")

    def test_no_future_days_in_week(self):
        payments, subscriptions, quality = fixtures(8)
        result = calculate_weekly_metrics(payments, subscriptions, quality, 500,
                                          START, START + timedelta(days=7)).iloc[0]
        self.assertEqual(result["revenue"], 7700)

    def test_duplicate_warning_and_missing_check(self):
        payments, subscriptions, quality = fixtures(1)
        for status in ("warning", "not_checked", None):
            q = quality.copy()
            if status is None:
                q = q[q["check_name"] != "duplicate_success_payments"]
            else:
                q.loc[q["check_name"] == "duplicate_success_payments", "status"] = status
            day = calculate_daily_metrics(payments, subscriptions, q, START, START + timedelta(days=1)).iloc[0]
            for metric in ("revenue", "successful_payments", "avg_payment", "failed_payment_rate"):
                self.assertEqual(day[f"{metric}_status"], "partial")
            self.assertEqual(day["refunded_payments_status"], "ok")
            self.assertEqual(day["new_subscriptions_status"], "ok")

    def test_complete_calendar_and_outside_dates(self):
        payments, subscriptions, quality = fixtures(4)
        payments = payments[payments.day != START + timedelta(days=1)]
        subscriptions = subscriptions[subscriptions.day != START + timedelta(days=1)]
        result = calculate_daily_metrics(payments, subscriptions, quality, START, START + timedelta(days=3))
        self.assertEqual(len(result), 3)
        self.assertTrue(all(result.iloc[1][c] == "unavailable" for c in result if c.endswith("_status")))
        self.assertEqual(result.iloc[-1].day, START + timedelta(days=2))

    def test_unknown_revenue_and_no_success(self):
        payments, subscriptions, quality = fixtures(1)
        payments.loc[0, "revenue"] = None
        day = calculate_daily_metrics(payments, subscriptions, quality, START, START + timedelta(days=1)).iloc[0]
        self.assertEqual(day["revenue_status"], "unavailable")
        self.assertEqual(day["successful_payments_status"], "ok")
        payments.loc[0, ["revenue", "successful_payments", "failed_payments"]] = [0, 0, 10]
        day = calculate_daily_metrics(payments, subscriptions, quality, START, START + timedelta(days=1)).iloc[0]
        self.assertEqual(day["revenue"], 0)
        self.assertEqual(day["avg_payment_status"], "unavailable")
        self.assertEqual(day["failed_payment_rate"], 1)

    def test_weekly_refunds_and_missing_check(self):
        payments, subscriptions, quality = fixtures()
        quality = quality[~((quality.day == START) & (quality.check_name == "duplicate_success_payments"))]
        week = calculate_weekly_metrics(payments, subscriptions, quality, 500, START, START + timedelta(days=7)).iloc[0]
        self.assertEqual(week["refunded_payments"], 7)
        self.assertEqual(week["refunded_payments_status"], "ok")
        self.assertEqual(week["failed_payment_rate_status"], "partial")

    def test_invalid_period_and_duplicate_day(self):
        payments, subscriptions, quality = fixtures()
        with self.assertRaises(ValueError):
            calculate_weekly_metrics(payments, subscriptions, quality, 100, START,
                                     START + timedelta(days=6))
        with self.assertRaises(ValueError):
            calculate_daily_metrics(pd.concat([payments, payments.iloc[:1]]),
                                    subscriptions, quality, START, START + timedelta(days=1))


if __name__ == "__main__":
    unittest.main()
"""Проверки бизнес-аномалий и жизненного цикла инцидентов."""

import unittest
from dataclasses import replace
from datetime import date, timedelta

import pandas as pd

from prime.alerts import AlertResult, Incident, detect_anomalies, update_incidents


class TestAlerts(unittest.TestCase):
    def setUp(self):
        self.day = date(2026, 8, 22)
        self.metrics = pd.DataFrame([
            dict(day=self.day - timedelta(days=i), revenue=1000,
                 revenue_status="ok", failed_payment_rate=0.05,
                 failed_payment_rate_status="ok", cancelled_subscriptions=10,
                 cancelled_subscriptions_status="ok")
            for i in range(29)
        ])
        self.channels = pd.DataFrame([
            dict(day=d, acquisition_channel=c, cancelled_subscriptions=5)
            for d in self.metrics.day for c in ("a", "b")
        ])

    def detect(self, **kwargs):
        return {(r.rule_id, r.channel): r for r in detect_anomalies(
            self.day, self.metrics, self.channels, **kwargs)}

    def test_normal_and_boundary(self):
        self.assertTrue(all(r.status == "normal" for r in self.detect().values()))

    def test_revenue_drop(self):
        self.metrics.loc[0, "revenue"] = 100
        self.assertEqual(self.detect()["revenue_drop", None].status, "anomaly")

    def test_failed_rate_rise(self):
        self.metrics.loc[0, "failed_payment_rate"] = 0.5
        self.assertEqual(self.detect()["failed_payment_rate_rise", None].status, "anomaly")

    def test_cancellations_and_independent_channels(self):
        self.metrics.loc[0, "cancelled_subscriptions"] = 105
        self.channels.loc[0, "cancelled_subscriptions"] = 100
        r = self.detect()
        self.assertEqual(r["cancellations_rise", None].status, "anomaly")
        self.assertEqual(r["channel_cancellations_rise", "a"].status, "anomaly")
        self.assertEqual(r["channel_cancellations_rise", "b"].status, "normal")

    def test_history_window(self):
        for offset in (-29, 1):
            row = self.metrics.iloc[0].copy()
            row["day"] = self.day + timedelta(days=offset)
            row["revenue"] = 999999
            self.metrics = pd.concat([self.metrics, row.to_frame().T], ignore_index=True)
        self.metrics.loc[0, "revenue"] = 100
        r = self.detect()["revenue_drop", None]
        self.assertEqual((r.history_count, r.median, r.mad), (28, 1000, 0))

    def test_unreliable_history(self):
        self.metrics.loc[1:2, "revenue_status"] = ["partial", "unavailable"]
        self.assertEqual(self.detect()["revenue_drop", None].history_count, 26)

    def test_insufficient_history(self):
        self.metrics.loc[1:20, "revenue_status"] = "partial"
        r = self.detect()["revenue_drop", None]
        self.assertEqual((r.status, r.reason), ("not_evaluated", "insufficient_history"))

    def test_unreliable_current_independent_sources(self):
        for status in ("partial", "unavailable", pd.NA):
            with self.subTest(status=status):
                self.metrics.loc[0, "revenue_status"] = status
                self.metrics.loc[0, "revenue"] = 0
                r = self.detect()
                self.assertEqual(r["revenue_drop", None].status, "not_evaluated")
                self.assertEqual(r["cancellations_rise", None].status, "normal")

    def test_missing_historical_status(self):
        self.metrics.loc[1, "revenue_status"] = pd.NA
        self.assertEqual(self.detect()["revenue_drop", None].history_count, 27)

    def test_no_zero_from_incomplete_channel_data(self):
        self.channels = self.channels[self.channels["day"] != self.day]
        self.assertEqual(
            self.detect()["channel_cancellations_rise", "a"].status,
            "not_evaluated",
        )

    def test_zero_mad_is_preliminary_median_threshold(self):
        self.metrics.loc[0, "cancelled_subscriptions"] = 11
        self.channels.loc[0, "cancelled_subscriptions"] = 6
        result = self.detect()["cancellations_rise", None]
        self.assertEqual(result.mad, 0)
        self.assertEqual(result.threshold, 10)
        self.assertEqual(result.status, "anomaly")

    def test_missing_current(self):
        self.metrics = self.metrics.iloc[1:]
        self.assertTrue(all(r.status == "not_evaluated" for r in self.detect().values()))

    def test_channel_reconciliation(self):
        self.channels.loc[0, "cancelled_subscriptions"] = 100
        r = self.detect()
        self.assertEqual(r["channel_cancellations_rise", "a"].status, "not_evaluated")
        self.assertEqual(r["revenue_drop", None].status, "normal")

    def test_missing_channel_is_zero_when_reconciled(self):
        self.channels = self.channels.drop(index=0)
        self.metrics.loc[0, "cancelled_subscriptions"] = 5
        self.assertEqual(self.detect()["channel_cancellations_rise", "a"].value, 0)

    def test_tracked_channel(self):
        r = self.detect(tracked_channels=("old",))
        self.assertEqual(r["channel_cancellations_rise", "old"].value, 0)

    def test_normalized_mad(self):
        self.metrics.loc[1:14, "revenue"] = 900
        self.metrics.loc[15:28, "revenue"] = 1100
        r = self.detect()["revenue_drop", None]
        self.assertAlmostEqual(r.threshold, 1000 - 5 * 1.4826 * 100)

    def test_invalid_settings(self):
        with self.assertRaises(ValueError):
            self.detect(min_history=29)


class TestIncidents(unittest.TestCase):
    def setUp(self):
        self.day = date(2026, 8, 22)
        self.result = AlertResult(self.day, "channel_cancellations_rise", "a",
                                  100, 5, 0, 5, 28, "anomaly")

    def test_lifecycle(self):
        changes, new = update_incidents([self.result], [])
        self.assertEqual(changes, new)
        self.assertEqual(len(new), 1)
        self.assertEqual(update_incidents([self.result], changes), ([], []))
        later = replace(self.result, day=self.day + timedelta(days=1))
        changes, new = update_incidents([later], changes)
        self.assertEqual(new, [])
        self.assertEqual(changes[0].last_anomaly_at, later.day)
        unknown = replace(later, day=self.day + timedelta(days=2), status="not_evaluated")
        self.assertEqual(update_incidents([unknown], changes), ([], []))
        normal = replace(unknown, day=self.day + timedelta(days=3), status="normal")
        closed, new = update_incidents([normal], changes)
        self.assertEqual((closed[0].status, closed[0].closed_at, new), ("closed", normal.day, []))
        again = replace(self.result, day=self.day + timedelta(days=4))
        _, new = update_incidents([again], [])
        self.assertEqual(new[0].opened_at, again.day)

    def test_independent_incidents(self):
        other = replace(self.result, channel="b")
        _, new = update_incidents([self.result, other], [])
        self.assertEqual({i.channel for i in new}, {"a", "b"})

    def test_normal_without_incident(self):
        self.assertEqual(update_incidents([replace(self.result, status="normal")], []), ([], []))

    def test_unknown_without_incident(self):
        self.assertEqual(update_incidents([replace(self.result, status="not_evaluated")], []), ([], []))


if __name__ == "__main__":
    unittest.main()
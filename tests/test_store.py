
"""Тесты локального хранилища SQLite."""

import sqlite3
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

import pandas as pd

from prime.checks import QualityCheck

from prime.store import (
    init_storage,
    to_kopecks,
    save_daily_data,
    read_daily_data,
    save_quality_results,
    read_quality_results,
)


class TestStore(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

        self.db_path = Path(self.temp_dir.name) / "test.sqlite3"
        self.start = date(2026, 6, 9)
        self.end = date(2026, 6, 10)

        init_storage(self.db_path)

        self.payments = pd.DataFrame([{
            "day": self.start,
            "payment_attempts": 100,
            "successful_payments": 90,
            "failed_payments": 8,
            "refunded_payments": 2,
            "revenue": Decimal("12345.67"),
        }])

        self.subscriptions = pd.DataFrame([{
            "day": self.start,
            "active_subscriptions": 1000,
            "new_subscriptions": 20,
            "cancelled_subscriptions": 5,
        }])

        self.cancellations = pd.DataFrame([{
            "day": self.start,
            "acquisition_channel": "organic",
            "cancelled_subscriptions": 5,
        }])

        self.activity = pd.DataFrame([{
            "day": self.start,
            "source": "payments",
            "row_count": 100,
            "observed_hours": 24,
            "first_event": pd.Timestamp(
                "2026-06-09 00:01:00", tz="UTC"
            ),
            "last_event": pd.Timestamp(
                "2026-06-09 23:59:00", tz="UTC"
            ),
        }])

        self.quality = pd.DataFrame([{
            "day": self.start,
            "check_name": "nonpositive_payments",
            "issue_count": 0,
        }])

    def save(self):
        save_daily_data(
            self.db_path,
            self.start,
            self.end,
            self.payments,
            self.subscriptions,
            self.cancellations,
            self.activity,
            self.quality,
        )

    def read(self, table):
        return read_daily_data(
            self.db_path,
            table,
            self.start,
            self.end,
        )

    def test_money_conversion(self):
        self.assertEqual(
            to_kopecks(Decimal("12345.67")),
            1234567,
        )
        self.assertIsNone(to_kopecks(None))

    def test_save_and_read(self):
        self.save()

        result = self.read("daily_payments")

        self.assertEqual(len(result), 1)
        self.assertEqual(
            result.iloc[0]["revenue"],
            Decimal("12345.67"),
        )
        self.assertEqual(
            result.iloc[0]["successful_payments"], 90
        )

    def test_no_duplicates(self):
        self.save()
        self.save()

        for table in (
            "daily_payments",
            "daily_subscriptions",
            "daily_cancellations_by_channel",
            "daily_source_activity",
            "daily_quality_stats",
        ):
            with self.subTest(table=table):
                self.assertEqual(len(self.read(table)), 1)

    def test_rollback(self):
        self.save()

        self.payments["revenue"] = Decimal("0.00")

        self.quality = pd.concat(
            [self.quality, self.quality],
            ignore_index=True,
        )

        with self.assertRaises(sqlite3.IntegrityError):
            self.save()

        result = self.read("daily_payments")

        self.assertEqual(
            result.iloc[0]["revenue"],
            Decimal("12345.67"),
        )

    def test_missing_data(self):
        self.save()

        self.payments = self.payments.iloc[0:0]
        self.quality = self.quality.iloc[0:0]

        self.save()

        self.assertTrue(
            self.read("daily_payments").empty
        )
        self.assertTrue(
            self.read("daily_quality_stats").empty
        )
        self.assertEqual(
            len(self.read("daily_subscriptions")), 1
        )


    def test_quality_results_no_duplicates(self):
        results = [
            QualityCheck(
                self.start, "payments", "data_presence",
                "ok", 100, 1, "Данные присутствуют"
            ),
            QualityCheck(
                self.start, "payments", "nonpositive_payments",
                "ok", 0, 0, "Количество нарушений: 0"
            ),
        ]

        save_quality_results(
            self.db_path, self.start, results
        )
        save_quality_results(
            self.db_path, self.start, results
        )

        saved = read_quality_results(
            self.db_path, self.start, self.end
        )

        self.assertEqual(len(saved), 2)

        updated = [
            QualityCheck(
                self.start, "payments", "data_presence",
                "warning", 0, 1, "Данные отсутствуют"
            ),
        ]

        save_quality_results(
            self.db_path, self.start, updated
        )

        saved = read_quality_results(
            self.db_path, self.start, self.end
        )

        self.assertEqual(len(saved), 1)
        self.assertEqual(saved.iloc[0]["status"], "warning")
        self.assertEqual(saved.iloc[0]["actual"], 0)


if __name__ == "__main__":
    unittest.main()

import tempfile
import unittest
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path



import pandas as pd
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch, call

from prime.replay import run_replay, get_next_replay_date
from prime.store import read_last_replay_date

from prime.pipeline import ReportData, get_report_periods
from prime.store import save_report_results, read_report_data


class TestReportStore(unittest.TestCase):

    def setUp(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)

        self.db_path = Path(temp_dir.name) / "test.sqlite3"
        self.periods = get_report_periods(date(2026, 6, 10))

        metrics = {
            "revenue": Decimal("30000.50"),
            "successful_payments": 100,
            "avg_payment": Decimal("300.005"),
            "failed_payment_rate": 0.05,
            "active_subscriptions": 1000,
            "new_subscriptions": 20,
            "cancelled_subscriptions": 10,
            "refunded_payments": 2,
        }

        statuses = {
            f"{name}_status": "ok" for name in metrics
        }

        values = {**metrics, **statuses}

        self.result = ReportData(
            periods=self.periods,
            daily_metrics=pd.DataFrame([{
                "day": self.periods.target,
                **values,
            }]),
            previous_week=pd.DataFrame([{
                "period_start": self.periods.previous_start,
                "period_end": self.periods.current_start,
                **values,
            }]),
            current_week=pd.DataFrame([{
                "period_start": self.periods.current_start,
                "period_end": self.periods.report_date,
                **values,
            }]),
            factors=pd.DataFrame([{
                "period_start": self.periods.current_start,
                "period_end": self.periods.report_date,
                "revenue_previous": Decimal("30000.50"),
                "revenue_current": Decimal("30000.50"),
                "revenue_delta": Decimal("0"),
                "active_subscriptions_effect": Decimal("0"),
                "payments_per_subscription_effect": Decimal("0"),
                "avg_payment_effect": Decimal("0"),
                "status": "ok",
                "reason": None,
            }]),
            quality_results=pd.DataFrame([{
                "day": self.periods.target,
                "source": "payments",
                "check_name": "data_presence",
                "status": "ok",
                "actual": 100,
                "threshold": 1,
                "message": "Данные присутствуют",
            }]),
            cancellations=pd.DataFrame(),
            usd_rate=Decimal("73.2644"),
            usd_rate_date=self.periods.target,
            revenue_usd=Decimal("409.48"),
            external_message=None,
        )

    def read(self, table):
        return read_report_data(
            self.db_path,
            table,
            date(2026, 5, 27),
            date(2026, 6, 11),
        )

    def test_save_and_read(self):
        save_report_results(self.db_path, self.result)

        expected = {
            "daily_metrics": 1,
            "weekly_metrics": 2,
            "factor_results": 1,
            "quality_results": 1,
            "external_metrics": 1,
        }

        for table, count in expected.items():
            with self.subTest(table=table):
                self.assertEqual(len(self.read(table)), count)

        daily = self.read("daily_metrics").iloc[0]

        self.assertEqual(
            daily["revenue"], Decimal("30000.50")
        )
        self.assertEqual(
            daily["avg_payment"], Decimal("300.005")
        )

    def test_no_duplicates(self):
        save_report_results(self.db_path, self.result)
        save_report_results(self.db_path, self.result)

        self.assertEqual(len(self.read("daily_metrics")), 1)
        self.assertEqual(len(self.read("weekly_metrics")), 2)
        self.assertEqual(len(self.read("factor_results")), 1)
        self.assertEqual(len(self.read("quality_results")), 1)
        self.assertEqual(len(self.read("external_metrics")), 1)

    def test_rollback(self):
        save_report_results(self.db_path, self.result)

        daily = self.result.daily_metrics.copy()
        daily["revenue"] = Decimal("0")

        quality = pd.concat(
            [self.result.quality_results,
             self.result.quality_results],
            ignore_index=True,
        )

        incorrect = replace(
            self.result,
            daily_metrics=daily,
            quality_results=quality,
        )

        with self.assertRaises(ValueError):
            save_report_results(self.db_path, incorrect)

        self.assertEqual(
            self.read("daily_metrics").iloc[0]["revenue"],
            Decimal("30000.50"),
        )

    def test_replay_after_failure(self):
        target = self.periods.report_date

        settings = SimpleNamespace(
            sqlite_path=self.db_path,
            start_date=target,
            end_date=target,
        )

        engine = object()

        quality = pd.concat(
            [self.result.quality_results,
             self.result.quality_results],
            ignore_index=True,
        )

        incorrect = replace(
            self.result,
            quality_results=quality,
        )

        with patch(
            "prime.pipeline.prepare_report",
            side_effect=[incorrect, self.result],
        ) as prepare:

            with self.assertRaises(ValueError):
                run_replay(engine, settings)

            self.assertIsNone(
                read_last_replay_date(self.db_path)
            )

            self.assertTrue(
                self.read("daily_metrics").empty
            )

            run_replay(engine, settings)

            self.assertEqual(
                prepare.call_args_list,
                [
                    call(engine, settings, target),
                    call(engine, settings, target),
                ],
            )

        self.assertEqual(
            read_last_replay_date(self.db_path),
            target,
        )

        self.assertIsNone(
            get_next_replay_date(settings)
        )

    def test_replay_next_date(self):
        target = self.periods.report_date

        settings = SimpleNamespace(
            sqlite_path=self.db_path,
            start_date=target,
            end_date=target + timedelta(days=10),
        )

        save_report_results(self.db_path, self.result)

        # Обычный отчёт не меняет состояние replay.
        self.assertEqual(
            get_next_replay_date(settings), target
        )

        save_report_results(
            self.db_path,
            self.result,
            advance_replay=True,
        )

        # После успешного запуска переходим ровно на один день.
        self.assertEqual(
            get_next_replay_date(settings),
            target + timedelta(days=1),
        )

if __name__ == "__main__":
    unittest.main()
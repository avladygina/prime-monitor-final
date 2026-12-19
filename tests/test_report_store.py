import sqlite3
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

from prime.cli import command_lock, main
from prime.replay import run_replay, get_next_replay_date
from prime.store import read_last_replay_date

from prime.pipeline import (
    ReportData,
    get_report_periods,
    run_report,
    prepare_notifications,
)
from prime.alerts import AlertResult, Incident
from prime.store import (
    read_open_incidents,
    Notification,
    read_pending_notifications,
    mark_notification_sent,
)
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
            cancellations=pd.DataFrame([{
                "day": self.periods.target,
                "acquisition_channel": "organic",
                "cancelled_subscriptions": 10,
            }]),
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
            history_days=28,
            alert_mad_multiplier=5,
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



    def test_alert_incident_lifecycle(self):
        first_date = self.periods.report_date
        first_target = self.periods.target

        settings = SimpleNamespace(
            sqlite_path=self.db_path,
            start_date=first_date,
            end_date=first_date + timedelta(days=3),
            history_days=28,
            alert_mad_multiplier=5,
        )

        def prepare(engine, settings, report_date):
            periods = get_report_periods(report_date)
            values = self.result.daily_metrics.iloc[0].to_dict()
            days = [
                periods.history_start + timedelta(days=i)
                for i in range(29)
            ]

            daily = pd.DataFrame([
                {
                    **values,
                    "day": day,
                    "revenue": Decimal("10000")
                    if day in (
                        first_target,
                        first_target + timedelta(days=1),
                        first_target + timedelta(days=3),
                    )
                    else Decimal("30000.50"),
                }
                for day in days
            ])

            cancellations = pd.DataFrame([
                {
                    "day": day,
                    "acquisition_channel": "organic",
                    "cancelled_subscriptions": 10,
                }
                for day in days
            ])

            return replace(
                self.result,
                periods=periods,
                daily_metrics=daily,
                cancellations=cancellations,
                quality_results=self.result.quality_results.assign(
                    day=periods.target
                ),
            )

        engine = object()

        with patch("prime.pipeline.prepare_report", side_effect=prepare):
            # Повторный ручной отчёт не создаёт дубликаты.
            manual = run_report(engine, settings, first_date)
            run_report(engine, settings, first_date)

            self.assertEqual(
                len(self.read("alert_results")),
                len(manual.alert_results),
            )
            self.assertEqual(read_open_incidents(self.db_path), [])
            self.assertIsNone(read_last_replay_date(self.db_path))

            # Первый день аномалии открывает инцидент.
            first = run_replay(engine, settings, queue_notifications=True)
            self.assertEqual(len(first.new_incidents), 1)
            self.assertEqual(
                first.new_incidents[0].rule_id, "revenue_drop"
            )

            # Продолжение аномалии не открывает новый инцидент.
            second = run_replay(engine, settings, queue_notifications=True)
            self.assertEqual(second.new_incidents, [])

            active = read_open_incidents(self.db_path)
            self.assertEqual(len(active), 1)
            self.assertEqual(
                active[0].last_anomaly_at,
                first_target + timedelta(days=1),
            )

            # Исторический пересчёт не меняет открытый инцидент.
            run_report(engine, settings, first_date)
            self.assertEqual(
                read_open_incidents(self.db_path), active
            )

            # Возвращение к норме закрывает инцидент.
            third = run_replay(engine, settings, queue_notifications=True)
            self.assertEqual(third.new_incidents, [])
            self.assertEqual(read_open_incidents(self.db_path), [])

            # Новая аномалия после закрытия открывает новый инцидент.
            fourth = run_replay(engine, settings, queue_notifications=True)
            self.assertEqual(len(fourth.new_incidents), 1)
            self.assertEqual(
                fourth.new_incidents[0].opened_at,
                first_target + timedelta(days=3),
            )

        incidents = read_report_data(
            self.db_path,
            "alert_incidents",
            first_target,
            first_target + timedelta(days=4),
        )

        self.assertEqual(len(incidents), 2)
        self.assertEqual(incidents.iloc[0]["status"], "closed")
        self.assertEqual(incidents.iloc[1]["status"], "open")

        pending = read_pending_notifications(self.db_path)

        self.assertEqual(
            len([n for n in pending if n.key.startswith("report:")]),
            4,
        )
        self.assertEqual(
            len([n for n in pending if n.key.startswith("alert:")]),
            2,
        )



    def test_alert_state_rollback(self):
        day = self.periods.target

        alert = AlertResult(
            day, "revenue_drop", None,
            10000, 30000, 0, 30000, 28, "anomaly"
        )

        incident = Incident("revenue_drop", None, day, day)

        with self.assertRaises(ValueError):
            save_report_results(
                self.db_path,
                self.result,
                advance_replay=True,
                alert_results=[alert],
                incident_changes=[incident, incident],
            )

        self.assertTrue(self.read("daily_metrics").empty)
        self.assertTrue(self.read("alert_results").empty)
        self.assertTrue(self.read("alert_incidents").empty)
        self.assertIsNone(read_last_replay_date(self.db_path))

    def test_long_report_notification(self):
        long_report = "А" * 5000

        with patch(
            "prime.pipeline.format_report",
            return_value=long_report,
        ):
            notifications = prepare_notifications(
                self.result,
                advance_replay=False,
            )

        self.assertLessEqual(
            len(notifications[0].text),
            4096,
        )
        self.assertIn(
            "сокращена",
            notifications[0].text,
        )

    def test_notification_delivery_state(self):
        day = self.periods.report_date

        report = Notification(
            f"report:{day}", day, "Дневной отчёт"
        )
        alert = Notification(
            f"alert:revenue_drop:{day}", day, "Снижение выручки"
        )

        self.assertEqual(read_pending_notifications(self.db_path), [])

        save_report_results(
            self.db_path,
            self.result,
            notifications=[report, alert],
        )

        self.assertEqual(
            read_pending_notifications(self.db_path),
            [report, alert],
        )

        mark_notification_sent(self.db_path, report.key)

        # Повторный запуск не добавляет отправленный отчёт.
        save_report_results(
            self.db_path,
            self.result,
            notifications=[report, alert],
        )

        self.assertEqual(
            read_pending_notifications(self.db_path),
            [alert],
        )

        mark_notification_sent(self.db_path, alert.key)

        self.assertEqual(read_pending_notifications(self.db_path), [])


    def test_notification_rollback(self):
        day = self.periods.report_date

        valid = Notification("report:test", day, "Отчёт")
        invalid = Notification("alert:test", day, None)

        with self.assertRaises(sqlite3.IntegrityError):
            save_report_results(
                self.db_path,
                self.result,
                advance_replay=True,
                notifications=[valid, invalid],
            )

        self.assertTrue(self.read("daily_metrics").empty)
        self.assertEqual(read_pending_notifications(self.db_path), [])
        self.assertIsNone(read_last_replay_date(self.db_path))



    def test_command_lock(self):
        with self.assertRaises(RuntimeError):
            with command_lock(self.db_path) as first:
                self.assertTrue(first)

                with command_lock(self.db_path) as second:
                    self.assertFalse(second)

                raise RuntimeError("Тестовая ошибка")

        # После ошибки следующий запуск получает блокировку.
        with command_lock(self.db_path) as acquired:
            self.assertTrue(acquired)


    def test_replay_skips_when_locked(self):
        settings = SimpleNamespace(
            sqlite_path=self.db_path,
            log_path=self.db_path.parent / "test.log",
        )

        with command_lock(self.db_path) as acquired:
            self.assertTrue(acquired)

            with (
                patch("sys.argv", ["prime", "replay"]),
                patch("prime.cli.load_settings", return_value=settings),
                patch("prime.cli.setup_logging"),
                patch("prime.cli.get_engine") as connect,
            ):
                self.assertEqual(main(), 0)
                connect.assert_not_called()

        self.assertIsNone(read_last_replay_date(self.db_path))


    def test_delivery_retry(self):
        from prime.telegram import TelegramError

        target = self.periods.report_date

        settings = SimpleNamespace(
            sqlite_path=self.db_path,
            log_path=self.db_path.parent / "test.log",
            start_date=target,
            end_date=target,
            history_days=28,
            alert_mad_multiplier=5,
            telegram_token="test",
            telegram_chat_id="test",
        )

        alert = AlertResult(
            self.periods.target, "revenue_drop", None,
            10000, 30000, 0, 30000, 28, "anomaly"
        )

        with (
            patch("sys.argv", ["prime", "replay"]),
            patch("prime.cli.load_settings", return_value=settings),
            patch("prime.cli.setup_logging"),
            patch("prime.cli.get_engine"),
            patch("prime.pipeline.prepare_report", return_value=self.result),
            patch("prime.pipeline.detect_anomalies", return_value=[alert]),
            patch("builtins.print"),
            patch(
                "prime.cli.send_message",
                side_effect=[TelegramError("Тестовая ошибка"), 101, 102],
            ) as sender,
        ):
            self.assertEqual(main(), 0)
            self.assertEqual(read_last_replay_date(self.db_path), target)
            self.assertEqual(len(read_pending_notifications(self.db_path)), 2)

            # Следующий запуск отправляет оставшиеся уведомления.
            self.assertEqual(main(), 0)
            self.assertEqual(read_pending_notifications(self.db_path), [])

            # Подтверждённые сообщения повторно не отправляются.
            self.assertEqual(main(), 0)
            self.assertEqual(sender.call_count, 3)


    def test_console_and_backfill_without_delivery(self):
        target = self.periods.report_date

        settings = SimpleNamespace(
            sqlite_path=self.db_path,
            log_path=self.db_path.parent / "test.log",
            start_date=target,
            end_date=target,
            history_days=28,
            alert_mad_multiplier=5,
        )

        pending = Notification("test:pending", target, "Тест")

        save_report_results(
            self.db_path,
            self.result,
            notifications=[pending],
        )

        with (
            patch("prime.cli.load_settings", return_value=settings),
            patch("prime.cli.setup_logging"),
            patch("prime.cli.get_engine"),
            patch("prime.pipeline.prepare_report", return_value=self.result),
            patch("prime.pipeline.detect_anomalies", return_value=[]),
            patch("prime.cli.send_message") as sender,
            patch("builtins.print") as output,
        ):
            with patch("sys.argv", [
                "prime", "report", "--date", str(target), "--console"
            ]):
                self.assertEqual(main(), 0)
                output.assert_called()

            with patch("sys.argv", [
                "prime", "backfill",
                "--start", str(target),
                "--end", str(target),
            ]):
                self.assertEqual(main(), 0)

            sender.assert_not_called()

        self.assertEqual(
            read_pending_notifications(self.db_path),
            [pending],
        )
        self.assertIsNone(read_last_replay_date(self.db_path))


if __name__ == "__main__":
    unittest.main()

def test_long_report_notification(self):
    long_report = "А" * 5000

    with patch(
        "prime.pipeline.format_report",
        return_value=long_report,
    ):
        notifications = prepare_notifications(
            self.result,
            advance_replay=False,
        )

    self.assertLessEqual(
        len(notifications[0].text),
        4096,
    )
    self.assertIn(
        "сокращена",
        notifications[0].text,
    )

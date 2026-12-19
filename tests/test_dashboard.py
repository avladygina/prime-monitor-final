from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import unittest

from prime.dashboard import load_report, metric_text, metric_value
from prime.store import create_report_tables


class DashboardTests(unittest.TestCase):
    def test_metric_statuses(self):
        row = {'revenue': 1200, 'revenue_status': 'partial'}
        self.assertEqual(metric_text(row, 'revenue'), '1 200,00 *')

        row['revenue_status'] = 'unavailable'
        self.assertIsNone(metric_value(row, 'revenue'))
        self.assertEqual(metric_text(row, 'revenue'), 'Нет данных')

        row = {
            'failed_payment_rate': 0.125,
            'failed_payment_rate_status': 'ok',
        }
        self.assertEqual(metric_value(row, 'failed_payment_rate'), 12.5)

        row['failed_payment_rate'] = 0
        self.assertEqual(metric_value(row, 'failed_payment_rate'), 0)

    def test_missing_database(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'monitor.sqlite3'
            self.assertIsNone(load_report(path, date(2026, 8, 24), 28))
            self.assertFalse(path.exists())

    def test_history_is_not_report(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'monitor.sqlite3'

            conn = sqlite3.connect(path)
            try:
                create_report_tables(conn)
                conn.execute(
                    "INSERT INTO daily_metrics (day) VALUES ('2026-08-23')"
                )
                conn.commit()
            finally:
                conn.close()

            self.assertIsNone(load_report(path, date(2026, 8, 24), 28))

    def test_saved_report_and_exact_weeks(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'monitor.sqlite3'

            conn = sqlite3.connect(path)
            try:
                create_report_tables(conn)

                conn.execute("""
                    CREATE TABLE daily_cancellations_by_channel (
                        day TEXT,
                        acquisition_channel TEXT,
                        cancelled_subscriptions INTEGER
                    )
                """)

                conn.execute("""
                    INSERT INTO external_metrics (day, external_message)
                    VALUES ('2026-08-23', 'Курс недоступен')
                """)

                conn.execute("""
                    INSERT INTO daily_metrics (day)
                    VALUES ('2026-08-23')
                """)

                conn.executemany(
                    """
                    INSERT INTO weekly_metrics (period_start, period_end)
                    VALUES (?, ?)
                    """,
                    [
                        ('2026-08-10', '2026-08-17'),
                        ('2026-08-17', '2026-08-24'),
                        ('2026-08-16', '2026-08-23'),
                    ],
                )

                conn.commit()
            finally:
                conn.close()

            result = load_report(path, date(2026, 8, 24), 28)

            self.assertEqual(len(result['previous']), 1)
            self.assertEqual(len(result['current']), 1)
            self.assertEqual(
                result['daily'].iloc[0].day,
                date(2026, 8, 23),
            )
            self.assertEqual(
                result['external'].iloc[0].external_message,
                'Курс недоступен',
            )


if __name__ == '__main__':
    unittest.main()

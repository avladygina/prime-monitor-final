import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, call

import pandas as pd

from prime.pipeline import ensure_daily_data
from prime.store import save_daily_data, read_loaded_days


class TestDataCache(unittest.TestCase):

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)

        self.db_path = Path(directory.name) / "test.sqlite3"
        self.settings = SimpleNamespace(sqlite_path=self.db_path)
        self.engine = object()

    def load(self, engine, settings, start, end):
        empty = pd.DataFrame(columns=["day"])

        save_daily_data(
            settings.sqlite_path,
            start, end,
            empty, empty, empty, empty, empty,
        )

    def test_repeated_loading(self):
        start = date(2026, 6, 1)
        end = date(2026, 6, 3)
        next_end = date(2026, 6, 4)

        with patch(
            "prime.pipeline.load_and_save_data",
            side_effect=self.load,
        ) as loader:

            ensure_daily_data(
                self.engine, self.settings, start, end
            )

            ensure_daily_data(
                self.engine, self.settings, start, end
            )

            ensure_daily_data(
                self.engine, self.settings, start, next_end
            )

            self.assertEqual(
                loader.call_args_list,
                [
                    call(self.engine, self.settings, start, end),
                    call(self.engine, self.settings, end, next_end),
                ],
            )

        self.assertEqual(
            len(read_loaded_days(self.db_path, start, next_end)),
            3,
        )

    def test_missing_day(self):
        start = date(2026, 6, 1)
        end = date(2026, 6, 4)

        self.load(
            self.engine, self.settings,
            start, date(2026, 6, 2),
        )

        self.load(
            self.engine, self.settings,
            date(2026, 6, 3), end,
        )

        with patch(
            "prime.pipeline.load_and_save_data",
            side_effect=self.load,
        ) as loader:

            ensure_daily_data(
                self.engine, self.settings, start, end
            )

            loader.assert_called_once_with(
                self.engine, self.settings,
                date(2026, 6, 2), date(2026, 6, 3),
            )

    def test_failed_loading(self):
        start = date(2026, 6, 1)
        end = date(2026, 6, 2)

        empty = pd.DataFrame(columns=["day"])

        quality = pd.DataFrame([
            {
                "day": start,
                "check_name": "nonpositive_payments",
                "issue_count": 0,
            }
        ] * 2)

        with self.assertRaises(sqlite3.IntegrityError):
            save_daily_data(
                self.db_path,
                start, end,
                empty, empty, empty, empty, quality,
            )

        self.assertEqual(
            read_loaded_days(self.db_path, start, end),
            set(),
        )


if __name__ == "__main__":
    unittest.main()
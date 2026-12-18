
"""Тесты получения и обработки курсов Банка России."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from prime.external import (
    CbrRate,
    parse_cbr_rate,
    fetch_cbr_rate,
    init_cbr_cache,
    get_cbr_rate,
    convert_revenue_to_usd,
)


XML = b"""
<ValCurs Date="06.06.2026">
    <Valute>
        <CharCode>USD</CharCode>
        <Nominal>1</Nominal>
        <Value>73,4689</Value>
        <VunitRate>73,4689</VunitRate>
    </Valute>
</ValCurs>
"""


class TestExternal(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)

        self.db_path = Path(self.temp_dir.name) / "test.sqlite3"
        self.day = date(2026, 6, 7)

        self.rate = CbrRate(
            request_date=self.day,
            rate_date=date(2026, 6, 6),
            rate=Decimal("73.4689"),
        )

    def test_parse_xml(self):
        result = parse_cbr_rate(XML, self.day)
        self.assertEqual(result, self.rate)

    def test_nominal_conversion(self):
        xml = XML.replace(
            b"<VunitRate>73,4689</VunitRate>", b""
        ).replace(
            b"<Nominal>1</Nominal>",
            b"<Nominal>10</Nominal>",
        ).replace(
            b"<Value>73,4689</Value>",
            b"<Value>734,689</Value>",
        )

        result = parse_cbr_rate(xml, self.day)
        self.assertEqual(result.rate, Decimal("73.4689"))

    def test_future_rate(self):
        with self.assertRaises(ValueError):
            parse_cbr_rate(XML, date(2026, 6, 5))

    def test_invalid_rate(self):
        for value in (b"0", b"-10", b"NaN"):
            with self.subTest(value=value):
                xml = XML.replace(b"73,4689", value)

                with self.assertRaises(ValueError):
                    parse_cbr_rate(xml, self.day)

    def test_retry_success(self):
        response = Mock()
        response.content = XML

        with patch("prime.external.time.sleep"):
            with patch(
                "prime.external.requests.get",
                side_effect=[
                    requests.Timeout("Тестовый тайм-аут"),
                    response,
                ],
            ) as mock_get:

                result = fetch_cbr_rate(self.day)

                self.assertEqual(result, self.rate)
                self.assertEqual(mock_get.call_count, 2)

    def test_api_unavailable(self):
        with patch("prime.external.time.sleep"):
            with patch(
                "prime.external.requests.get",
                side_effect=requests.Timeout(
                    "Тестовый тайм-аут"
                ),
            ) as mock_get:

                result = fetch_cbr_rate(self.day)

                self.assertIsNone(result)
                self.assertEqual(mock_get.call_count, 3)

    def test_http_errors(self):
        for status, attempts in (
            (403, 1),
            (404, 1),
            (429, 3),
            (500, 3),
        ):
            with self.subTest(status=status):
                response = requests.Response()
                response.status_code = status

                with patch("prime.external.time.sleep"):
                    with patch(
                        "prime.external.requests.get",
                        return_value=response,
                    ) as mock_get:

                        self.assertIsNone(
                            fetch_cbr_rate(self.day)
                        )
                        self.assertEqual(
                            mock_get.call_count, attempts
                        )

    def test_invalid_response(self):
        for content in (
            b"Invalid XML",
            XML.replace(b"USD", b"EUR"),
        ):
            with self.subTest(content=content):
                response = Mock()
                response.content = content

                with patch(
                    "prime.external.requests.get",
                    return_value=response,
                ):
                    self.assertIsNone(
                        fetch_cbr_rate(self.day)
                    )

    def test_cache(self):
        with patch(
            "prime.external.fetch_cbr_rate",
            return_value=self.rate,
        ) as mock_fetch:

            first = get_cbr_rate(self.db_path, self.day)
            second = get_cbr_rate(self.db_path, self.day)

            self.assertEqual(first, second)
            self.assertEqual(first, self.rate)
            mock_fetch.assert_called_once_with(self.day)

        with closing(sqlite3.connect(self.db_path)) as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM cbr_rates"
            ).fetchone()[0]

        self.assertEqual(count, 1)

    def test_failed_request_not_cached(self):
        with patch(
            "prime.external.fetch_cbr_rate",
            return_value=None,
        ):
            self.assertIsNone(
                get_cbr_rate(self.db_path, self.day)
            )

        with closing(sqlite3.connect(self.db_path)) as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM cbr_rates"
            ).fetchone()[0]

        self.assertEqual(count, 0)

    def test_invalid_cached_rate(self):
        init_cbr_cache(self.db_path)

        with closing(sqlite3.connect(self.db_path)) as conn:
            with conn:
                conn.execute(
                    "INSERT INTO cbr_rates VALUES (?, ?, ?)",
                    (
                        self.day.isoformat(),
                        self.day.isoformat(),
                        "0",
                    ),
                )

        with patch(
            "prime.external.fetch_cbr_rate",
            return_value=self.rate,
        ) as mock_fetch:

            result = get_cbr_rate(self.db_path, self.day)

            self.assertEqual(result, self.rate)
            mock_fetch.assert_called_once_with(self.day)

        with closing(sqlite3.connect(self.db_path)) as conn:
            saved = conn.execute(
                "SELECT rate FROM cbr_rates"
            ).fetchone()[0]

        self.assertEqual(saved, "73.4689")

    def test_cache_unavailable(self):
        with patch(
            "prime.external.sqlite3.connect",
            side_effect=sqlite3.OperationalError(
                "Тестовая ошибка"
            ),
        ):
            with patch(
                "prime.external.fetch_cbr_rate",
                return_value=self.rate,
            ):
                result = get_cbr_rate(self.db_path, self.day)

                self.assertEqual(result, self.rate)

    def test_revenue_conversion(self):
        self.assertEqual(
            convert_revenue_to_usd(
                Decimal("7346.89"), self.rate
            ),
            Decimal("100.00"),
        )

        self.assertEqual(
            convert_revenue_to_usd(
                Decimal("0"), self.rate
            ),
            Decimal("0.00"),
        )

        self.assertIsNone(
            convert_revenue_to_usd(None, self.rate)
        )

        self.assertIsNone(
            convert_revenue_to_usd(Decimal("1000"), None)
        )

    def test_conversion_invalid_rate(self):
        for value in ("0", "-10", "NaN"):
            with self.subTest(value=value):
                rate = CbrRate(
                    request_date=self.day,
                    rate_date=self.day,
                    rate=Decimal(value),
                )

                self.assertIsNone(
                    convert_revenue_to_usd(
                        Decimal("1000"), rate
                    )
                )


if __name__ == "__main__":
    unittest.main()

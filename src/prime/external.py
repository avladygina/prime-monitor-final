
"""Получение внешних данных для мониторинга ПРАЙМ."""

import logging
import sqlite3
from contextlib import closing
from pathlib import Path
import xml.etree.ElementTree as ET
import time
import requests
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from dataclasses import dataclass



log = logging.getLogger(__name__)

CBR_URL = "https://www.cbr.ru/scripts/XML_daily.asp"


@dataclass(frozen=True)
class CbrRate:
    request_date: date
    rate_date: date
    rate: Decimal


def parse_cbr_rate(
    content: bytes,
    request_date: date,
) -> CbrRate:
    """Извлечь курс доллара из XML-ответа Банка России."""

    root = ET.fromstring(content)

    rate_date = datetime.strptime(
        root.attrib["Date"], "%d.%m.%Y"
    ).date()

    if rate_date > request_date:
        raise ValueError("Получен курс из будущего")

    for node in root.findall("Valute"):
        if node.findtext("CharCode") != "USD":
            continue

        unit_rate = node.findtext("VunitRate")

        if unit_rate:
            rate = Decimal(unit_rate.replace(",", "."))
        else:
            value = Decimal(
                node.findtext("Value", "").replace(",", ".")
            )
            nominal = Decimal(
                node.findtext("Nominal", "")
            )

            if nominal <= 0:
                raise ValueError("Некорректный номинал валюты")

            rate = value / nominal

        if not rate.is_finite() or rate <= 0:
            raise ValueError("Некорректный курс валюты")

        return CbrRate(
            request_date=request_date,
            rate_date=rate_date,
            rate=rate,
        )

    raise ValueError("Курс USD отсутствует в ответе ЦБ")


def fetch_cbr_rate(request_date: date) -> CbrRate | None:
    """Получить исторический курс USD с повторными попытками."""

    params = {
        "date_req": request_date.strftime("%d/%m/%Y")
    }

    for attempt in range(1, 4):
        try:
            response = requests.get(
                CBR_URL,
                params=params,
                timeout=(3, 10),
            )

            response.raise_for_status()

            result = parse_cbr_rate(
                response.content,
                request_date,
            )

            log.info(
                "Получен курс USD на %s: %s",
                request_date,
                result.rate,
            )

            return result

        except requests.HTTPError as error:
            status = error.response.status_code

            log.warning("Ошибка HTTP %s", status)

            if status != 429 and status < 500:
                return None

        except requests.RequestException as error:
            log.warning(
                "Ошибка запроса к ЦБ: %s", error
            )

        except (
            ET.ParseError,
            ValueError,
            KeyError,
            InvalidOperation,
        ) as error:
            log.error(
                "Ошибка обработки ответа ЦБ: %s", error
            )
            return None

        if attempt < 3:
            log.warning(
                "Повторная попытка запроса: %s из 3",
                attempt + 1,
            )
            time.sleep(attempt)

    log.error(
        "Не удалось получить курс USD на %s",
        request_date,
    )

    return None


def init_cbr_cache(db_path: Path) -> None:
    """Создать таблицу для хранения курсов USD."""

    db_path.parent.mkdir(parents=True, exist_ok=True)

    with closing(sqlite3.connect(db_path)) as conn:
        with conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS cbr_rates (
                    request_date TEXT PRIMARY KEY,
                    rate_date TEXT NOT NULL,
                    rate TEXT NOT NULL
                )
            """)

def get_cbr_rate(
    db_path: Path,
    request_date: date,
) -> CbrRate | None:
    """Получить курс из SQLite или через API Банка России."""

    saved = None

    try:
        init_cbr_cache(db_path)

        with closing(sqlite3.connect(db_path)) as conn:
            saved = conn.execute(
                """
                SELECT rate_date, rate
                FROM cbr_rates
                WHERE request_date = ?
                """,
                (request_date.isoformat(),),
            ).fetchone()

    except (sqlite3.Error, OSError) as error:
        log.warning("Не удалось прочитать кеш ЦБ: %s", error)

    if saved is not None:
        try:
            rate_date = date.fromisoformat(saved[0])
            rate = Decimal(saved[1])

            if rate_date > request_date:
                raise ValueError("Курс из будущего")

            if not rate.is_finite() or rate <= 0:
                raise ValueError("Некорректный курс")

            log.info(
                "Использован сохранённый курс USD на %s",
                request_date,
            )

            return CbrRate(
                request_date=request_date,
                rate_date=rate_date,
                rate=rate,
            )

        except (ValueError, InvalidOperation, TypeError) as error:
            log.warning(
                "Некорректный курс в кеше на %s: %s",
                request_date,
                error,
            )

    result = fetch_cbr_rate(request_date)

    if result is None:
        return None

    try:
        with closing(sqlite3.connect(db_path)) as conn:
            with conn:
                conn.execute(
                    """
                    INSERT INTO cbr_rates
                        (request_date, rate_date, rate)
                    VALUES (?, ?, ?)
                    ON CONFLICT(request_date) DO UPDATE SET
                        rate_date = excluded.rate_date,
                        rate = excluded.rate
                    """,
                    (
                        result.request_date.isoformat(),
                        result.rate_date.isoformat(),
                        str(result.rate),
                    ),
                )

        log.info(
            "Курс USD на %s сохранён в SQLite",
            request_date,
        )

    except (sqlite3.Error, OSError) as error:
        log.warning(
            "Не удалось сохранить курс в кеш: %s",
            error,
        )

    return result


def convert_revenue_to_usd(
    revenue: Decimal | None,
    cbr_rate: CbrRate | None,
) -> Decimal | None:
    """Рассчитать валютный эквивалент выручки."""

    if revenue is None or cbr_rate is None:
        return None

    if not cbr_rate.rate.is_finite() or cbr_rate.rate <= 0:
        log.warning("Некорректный курс для пересчёта выручки")
        return None

    return (revenue / cbr_rate.rate).quantize(
        Decimal("0.01")
    )


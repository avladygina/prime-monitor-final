
"""Получение внешних данных для мониторинга ПРАЙМ."""

import logging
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

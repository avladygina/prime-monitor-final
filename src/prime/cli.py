
"""Интерфейс командной строки системы мониторинга ПРАЙМ."""

import argparse
import logging
from datetime import date

from prime.config import load_settings
from prime.log import setup_logging


log = logging.getLogger(__name__)


def main() -> int:
    """Обработать аргументы командной строки."""

    parser = argparse.ArgumentParser(
        prog="prime",
        description="Система мониторинга подписки ПРАЙМ",
    )

    commands = parser.add_subparsers(
        dest="command",
        required=True,
    )

    # Отчёт за конкретную дату
    report_cmd = commands.add_parser(
        "report",
        help="Сформировать отчёт за указанную дату",
    )
    report_cmd.add_argument(
        "--date",
        type=date.fromisoformat,
        required=True,
        help="Дата отчёта в формате ГГГГ-ММ-ДД",
    )

    # Обработка следующего исторического дня
    commands.add_parser(
        "replay",
        help="Обработать следующий день из истории",
    )

    # Пересчёт исторического периода
    backfill_cmd = commands.add_parser(
        "backfill",
        help="Пересчитать период без отправки в Telegram",
    )
    backfill_cmd.add_argument(
        "--start",
        type=date.fromisoformat,
        required=True,
        help="Начальная дата",
    )
    backfill_cmd.add_argument(
        "--end",
        type=date.fromisoformat,
        required=True,
        help="Конечная дата",
    )

    args = parser.parse_args()

    if args.command == "backfill" and args.start > args.end:
        parser.error("Начальная дата не может быть позже конечной")

    settings = load_settings()
    setup_logging(settings.log_path)

    log.info("Запуск команды: %s", args.command)

    if args.command == "report":
        log.info("Дата отчёта: %s", args.date)

    elif args.command == "replay":
        log.info("Запрошен исторический запуск")

    elif args.command == "backfill":
        log.info("Период: %s — %s", args.start, args.end)

    # Рабочая логика будет подключена после разработки модулей.
    log.warning("Команда пока находится в разработке")

    return 1


if __name__ == "__main__":
    raise SystemExit(main())

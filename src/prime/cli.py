
"""Интерфейс командной строки системы мониторинга ПРАЙМ."""

import argparse
import logging
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from datetime import date, timedelta

from prime.config import load_settings, get_engine
from prime.log import setup_logging
from prime.pipeline import run_report, prepare_notifications
from prime.store import read_pending_notifications, mark_notification_sent
from prime.telegram import send_message, TelegramError
from prime.replay import run_replay

log = logging.getLogger(__name__)


@contextmanager
def command_lock(db_path: Path):
    """Не допустить одновременную обработку отчётов."""

    lock_path = db_path.with_name(db_path.name + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)

    with closing(sqlite3.connect(lock_path, timeout=0)) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")

        except sqlite3.OperationalError as error:
            if error.sqlite_errorcode not in (
                sqlite3.SQLITE_BUSY,
                sqlite3.SQLITE_LOCKED,
            ):
                raise

            yield False
            return

        try:
            yield True
        finally:
            conn.rollback()


def deliver_pending_notifications(settings, report_date=None) -> bool:
    """Отправить сохранённые уведомления и отметить успешную доставку."""

    for notification in read_pending_notifications(settings.sqlite_path):
        if report_date is not None and notification.report_date != report_date:
            continue

        try:
            send_message(
                settings.telegram_token,
                settings.telegram_chat_id,
                notification.text,
            )
        except TelegramError as error:
            log.warning("Уведомление не отправлено: %s", error)
            return False

        mark_notification_sent(
            settings.sqlite_path, notification.key
        )
        log.info("Уведомление отправлено: %s", notification.key)

    return True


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

    report_cmd.add_argument(
        "--console",
        action="store_true",
        help="Вывести отчёт в консоль без отправки сообщений",
    )

    # Обработка следующего исторического дня
    replay_cmd = commands.add_parser(
        "replay",
        help="Обработать следующий день из истории",
    )

    replay_cmd.add_argument(
        "--console",
        action="store_true",
        help="Вывести отчёт в консоль без отправки сообщений",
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

    if args.command == "backfill" and args.end > settings.end_date:
        parser.error("Конечная дата выходит за пределы истории")

    engine = None

    try:
        with command_lock(settings.sqlite_path) as acquired:
            if not acquired:
                log.warning("Другой запуск уже выполняется")
                return 0 if args.command == "replay" else 1

            engine = get_engine(settings)

            if args.command == "report":
                log.info("Дата отчёта: %s", args.date)
                result = run_report(
                    engine, settings, args.date,
                    queue_notifications=not args.console,
                )

            elif args.command == "replay":
                result = run_replay(
                    engine, settings,
                    queue_notifications=not args.console,
                )

            else:
                day = args.start

                while day <= args.end:
                    log.info("Пересчёт отчёта за %s", day)
                    run_report(engine, settings, day)
                    day += timedelta(days=1)

                log.info("Пересчёт периода завершён")
                return 0

            if result is not None:
                log.info(
                    "Отчёт за %s сформирован",
                    result.periods.report_date,
                )

                if result.external_message:
                    log.warning("%s", result.external_message)

            delivered = True

            if not args.console:
                delivered = deliver_pending_notifications(
                    settings,
                    report_date=args.date if args.command == "report" else None,
                )

            if result is not None and (args.console or not delivered):
                for notification in prepare_notifications(
                    result, args.command == "replay"
                ):
                    print(notification.text)
                    print()

            return 0

    except Exception as error:
        log.error(
            "Ошибка выполнения команды %s: %s",
            args.command,
            type(error).__name__,
        )
        return 1

    finally:
        if engine is not None:
            engine.dispose()

if __name__ == "__main__":
    raise SystemExit(main())

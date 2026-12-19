"""Последовательная обработка исторических дат."""

import logging
from datetime import date, timedelta

from sqlalchemy import Engine

from prime.config import Settings
from prime.store import read_last_replay_date
from prime.pipeline import run_report, ReportData


log = logging.getLogger(__name__)


def get_next_replay_date(settings: Settings) -> date | None:
    """Определить следующую дату отчёта."""

    last_date = read_last_replay_date(settings.sqlite_path)

    if last_date is None:
        next_date = settings.start_date
    else:
        next_date = last_date + timedelta(days=1)

    if next_date > settings.end_date:
        return None

    return next_date


def run_replay(
    engine: Engine,
    settings: Settings,
    *,
    queue_notifications: bool = False,
) -> ReportData | None:
    """Обработать следующий день из истории."""

    report_date = get_next_replay_date(settings)

    if report_date is None:
        log.info("Все исторические даты обработаны")
        return None

    log.info("Replay: дата отчёта %s", report_date)

    return run_report(
        engine,
        settings,
        report_date,
        advance_replay=True,
        queue_notifications=queue_notifications,
    )
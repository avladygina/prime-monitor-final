"""Общая последовательность работы системы мониторинга ПРАЙМ."""

from dataclasses import asdict, dataclass
from datetime import date, timedelta

import pandas as pd
from sqlalchemy import Engine

from prime.config import Settings
from prime.data import (
    load_and_save_data,
    load_period_active_subscriptions,
)
from prime.store import read_daily_data
from prime.checks import run_quality_checks
from prime.metrics import (
    calculate_daily_metrics,
    calculate_weekly_metrics,
)
from prime.factors import calculate_factors


@dataclass(frozen=True)
class ReportPeriods:
    report_date: date
    target: date
    previous_start: date
    current_start: date
    history_start: date


def get_report_periods(
    report_date: date,
    history_days: int = 28,
) -> ReportPeriods:
    """Определить периоды расчёта без использования будущих данных."""

    if history_days < 1:
        raise ValueError("Глубина истории должна быть положительной")

    target = report_date - timedelta(days=1)

    return ReportPeriods(
        report_date=report_date,
        target=target,
        previous_start=report_date - timedelta(days=14),
        current_start=report_date - timedelta(days=7),
        history_start=target - timedelta(days=history_days),
    )


@dataclass
class ReportData:
    """Подготовленные результаты для формирования отчёта."""

    periods: ReportPeriods
    daily_metrics: pd.DataFrame
    previous_week: pd.DataFrame
    current_week: pd.DataFrame
    factors: pd.DataFrame
    quality_results: pd.DataFrame
    cancellations: pd.DataFrame


def prepare_report(
    engine: Engine,
    settings: Settings,
    report_date: date,
) -> ReportData:
    """Подготовить метрики и факторный анализ за историческую дату."""

    periods = get_report_periods(
        report_date, settings.history_days
    )

    data_start = date(2025, 1, 6)

    if not data_start < report_date <= settings.end_date:
        raise ValueError("Дата отчёта вне доступной истории")

    analysis_start = max(
        data_start,
        min(periods.previous_start, periods.history_start),
    )

    # Дополнительная история для проверок качества.
    load_start = max(
        data_start,
        analysis_start - timedelta(days=settings.history_days),
    )

    load_and_save_data(
        engine, settings, load_start, report_date
    )

    def read(table, start=analysis_start):
        return read_daily_data(
            settings.sqlite_path, table, start, report_date
        )

    payments = read("daily_payments")
    subscriptions = read("daily_subscriptions")
    cancellations = read("daily_cancellations_by_channel")
    activity = read("daily_source_activity", load_start)
    quality_stats = read("daily_quality_stats")

    # Проверяем каждый день, участвующий в расчётах.
    checks = []

    for offset in range((report_date - analysis_start).days):
        day = analysis_start + timedelta(days=offset)

        checks.extend(
            run_quality_checks(
                activity,
                quality_stats,
                subscriptions,
                cancellations,
                day,
                history_days=settings.history_days,
            )
        )

    quality_results = pd.DataFrame(
        [asdict(check) for check in checks]
    )

    daily_metrics = calculate_daily_metrics(
        payments,
        subscriptions,
        quality_results,
        analysis_start,
        report_date,
    )

    def weekly_metrics(start, end):
        active = load_period_active_subscriptions(
            engine, settings, start, end
        )

        return calculate_weekly_metrics(
            payments,
            subscriptions,
            quality_results,
            active,
            start,
            end,
        )

    previous_week = weekly_metrics(
        periods.previous_start,
        periods.current_start,
    )

    current_week = weekly_metrics(
        periods.current_start,
        report_date,
    )

    factors = calculate_factors(
        previous_week, current_week
    )

    return ReportData(
        periods=periods,
        daily_metrics=daily_metrics,
        previous_week=previous_week,
        current_week=current_week,
        factors=factors,
        quality_results=quality_results,
        cancellations=cancellations,
    )
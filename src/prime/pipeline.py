"""Общая последовательность работы системы мониторинга ПРАЙМ."""

from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from prime.store import save_report_results, read_open_incidents, Notification
from prime.report import format_report, format_alert
from prime.alerts import (
    AlertResult,
    Incident,
    detect_anomalies,
    update_incidents,
)

import pandas as pd
from sqlalchemy import Engine

from prime.config import Settings
from prime.data import (
    load_and_save_data,
    load_period_active_subscriptions,
)
from prime.store import read_daily_data, read_loaded_days
from prime.checks import run_quality_checks
from prime.metrics import (
    calculate_daily_metrics,
    calculate_weekly_metrics,
)
from prime.factors import calculate_factors
from prime.external import (
    get_cbr_rate,
    convert_revenue_to_usd,
)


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
    usd_rate: Decimal | None
    usd_rate_date: date | None
    revenue_usd: Decimal | None
    external_message: str | None
    alert_results: list[AlertResult] = field(default_factory=list)
    new_incidents: list[Incident] = field(default_factory=list)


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

    ensure_daily_data(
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

    external = prepare_external_data(
        settings, periods.target, daily_metrics
    )

    return ReportData(
        periods=periods,
        daily_metrics=daily_metrics,
        previous_week=previous_week,
        current_week=current_week,
        factors=factors,
        quality_results=quality_results,
        cancellations=cancellations,
        **external,
    )

def prepare_external_data(
    settings: Settings,
    target: date,
    daily_metrics: pd.DataFrame,
) -> dict:
    """Подготовить исторический курс и дневную выручку в USD."""

    rate = get_cbr_rate(settings.sqlite_path, target)

    result = {
        "usd_rate": None,
        "usd_rate_date": None,
        "revenue_usd": None,
        "external_message": None,
    }

    if rate is None:
        result["external_message"] = (
            f"Не удалось получить курс Банка России на {target}"
        )
        return result

    result["usd_rate"] = rate.rate
    result["usd_rate_date"] = rate.rate_date

    row = daily_metrics.loc[
        daily_metrics["day"] == target
    ].iloc[0]

    if row["revenue_status"] != "ok":
        result["external_message"] = (
            "Пересчёт в USD невозможен: "
            "выручка недоступна или неполна"
        )
        return result

    result["revenue_usd"] = convert_revenue_to_usd(
        row["revenue"], rate
    )

    return result

def prepare_notifications(
    result: ReportData,
    advance_replay: bool,
) -> list[Notification]:
    """Подготовить дневной отчёт и отдельные предупреждения."""

    report_date = result.periods.report_date

    report_text = format_report(result)

    if len(report_text) > 4096:
        separator = "\n\n... Часть отчёта сокращена ...\n\n"
        available = 4096 - len(separator)
        half = available // 2

        report_text = (
            report_text[:half]
            + separator
            + report_text[-(available - half):]
        )

    notifications = [
        Notification(
            key=f"report:{report_date}",
            report_date=report_date,
            text=report_text,
        )
    ]

    new_keys = {
        (incident.rule_id, incident.channel)
        for incident in result.new_incidents
    }

    for alert in result.alert_results:
        if alert.status != "anomaly":
            continue

        if advance_replay and (
            alert.rule_id, alert.channel
        ) not in new_keys:
            continue

        notifications.append(
            Notification(
                key=f"alert:{alert.day}:{alert.rule_id}:{alert.channel or ''}",
                report_date=report_date,
                text=format_alert(alert),
            )
        )

    return notifications


def run_report(
    engine: Engine,
    settings: Settings,
    report_date: date,
    *,
    advance_replay: bool = False,
    queue_notifications: bool = False,
) -> ReportData:
    """Рассчитать и сохранить результаты отчёта."""

    result = prepare_report(engine, settings, report_date)

    open_incidents = (
        read_open_incidents(settings.sqlite_path)
        if advance_replay else []
    )

    tracked_channels = tuple(sorted({
        incident.channel
        for incident in open_incidents
        if incident.channel is not None
    }))

    result.alert_results = detect_anomalies(
        day=result.periods.target,
        daily_metrics=result.daily_metrics,
        daily_cancellations_by_channel=result.cancellations,
        history_days=settings.history_days,
        mad_multiplier=settings.alert_mad_multiplier,
        tracked_channels=tracked_channels,
    )

    incident_changes = []

    if advance_replay:
        incident_changes, result.new_incidents = update_incidents(
            result.alert_results,
            open_incidents,
        )

    save_report_results(
        settings.sqlite_path,
        result,
        advance_replay=advance_replay,
        alert_results=result.alert_results,
        incident_changes=incident_changes,
        notifications=prepare_notifications(result, advance_replay)
        if queue_notifications else None,
    )

    return result


def ensure_daily_data(
    engine: Engine,
    settings: Settings,
    start: date,
    end: date,
) -> None:
    """Загрузить только отсутствующие в SQLite дни."""

    loaded = read_loaded_days(
        settings.sqlite_path, start, end
    )

    day = start

    while day < end:
        if day in loaded:
            day += timedelta(days=1)
            continue

        missing_start = day

        while day < end and day not in loaded:
            day += timedelta(days=1)

        load_and_save_data(
            engine, settings, missing_start, day
        )

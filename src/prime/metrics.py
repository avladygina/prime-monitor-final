"""Дневные и недельные бизнес-метрики подписки ПРАЙМ.

Вход: агрегаты data.py / store.py и уже выполненные проверки checks.py.
Выручка — сумма успешных платежей в рублях, без вычета возвратов.
Статусы метрик: ok, partial, unavailable.
"""

from datetime import date, timedelta

import pandas as pd


METRICS = (
    "revenue",
    "successful_payments",
    "avg_payment",
    "failed_payment_rate",
    "active_subscriptions",
    "new_subscriptions",
    "cancelled_subscriptions",
    "refunded_payments",
)
PAYMENT_COLUMNS = (
    "payment_attempts", "successful_payments", "failed_payments", "revenue", "refunded_payments"
)
SUBSCRIPTION_COLUMNS = (
    "active_subscriptions", "new_subscriptions", "cancelled_subscriptions"
)


def _by_day(frame: pd.DataFrame, columns: tuple[str, ...]) -> pd.DataFrame:
    """Проверить схему и использовать дату как уникальный индекс."""
    required = {"day", *columns}
    missing = required - set(frame.columns)
    if missing:
        raise ValueError(f"Отсутствуют столбцы: {sorted(missing)}")
    result = frame.copy()
    result["day"] = pd.to_datetime(result["day"]).dt.date
    if result["day"].isna().any() or result["day"].duplicated().any():
        raise ValueError("Даты должны быть определены и уникальны")
    return result.set_index("day").sort_index()


def _quality_by_day(quality_results: pd.DataFrame) -> pd.DataFrame:
    required = {"day", "source", "check_name", "status"}
    if not required.issubset(quality_results.columns):
        raise ValueError(f"В результатах проверок нужны столбцы: {sorted(required)}")
    result = quality_results.copy()
    result["day"] = pd.to_datetime(result["day"]).dt.date
    if result["day"].isna().any():
        raise ValueError("У проверки качества отсутствует дата")
    if not result["status"].isin(("ok", "warning", "not_checked")).all():
        raise ValueError("Неизвестный статус проверки качества")
    if result.duplicated(["day", "source", "check_name"]).any():
        raise ValueError("Повторная проверка одного источника и дня")
    return result


PAYMENT_CHECKS = ("data_presence", "data_volume", "hour_coverage")
REQUIRED_CHECKS = {
    "revenue": (*PAYMENT_CHECKS, "nonpositive_payments", "duplicate_success_payments"),
    "successful_payments": (*PAYMENT_CHECKS, "duplicate_success_payments"),
    "avg_payment": (*PAYMENT_CHECKS, "nonpositive_payments", "duplicate_success_payments"),
    "failed_payment_rate": (*PAYMENT_CHECKS, "duplicate_success_payments"),
    "refunded_payments": PAYMENT_CHECKS,
    "active_subscriptions": ("data_presence",),
    "new_subscriptions": ("data_presence",),
    "cancelled_subscriptions": ("data_presence", "cancellation_reconciliation"),
}


def _status(day: date, metric: str, quality: pd.DataFrame) -> str:
    """Оценить только необходимые для метрики проверки (политика предварительная)."""
    source = "subscriptions" if metric in SUBSCRIPTION_COLUMNS else "payments"
    checks = quality[quality["day"] == day]
    presence = checks[(checks["source"] == source) & (checks["check_name"] == "data_presence")]
    if (presence["status"] == "warning").any():
        return "unavailable"
    for name in REQUIRED_CHECKS[metric]:
        sources = (source, "cancellations") if name == "cancellation_reconciliation" else (source,)
        statuses = checks.loc[
            checks["source"].isin(sources) & (checks["check_name"] == name), "status"
        ]
        if statuses.empty or not (statuses == "ok").all():
            return "partial"
    return "ok"


def _value(value: object, status: str) -> tuple[object, str]:
    if status == "unavailable" or pd.isna(value):
        return None, "unavailable"
    return value, status


def calculate_daily_metrics(
    daily_payments: pd.DataFrame,
    daily_subscriptions: pd.DataFrame,
    quality_results: pd.DataFrame,
    start: date,
    end: date,
) -> pd.DataFrame:
    """Вернуть по одной строке на дату периода [start, end) и метрики со статусами.

    Все входы — DataFrame. Для каждой метрики M выход содержит M и M_status.
    Пропущенные платежи/подписки не превращаются в нулевые значения.
    """
    payments = _by_day(daily_payments, PAYMENT_COLUMNS)
    subscriptions = _by_day(daily_subscriptions, SUBSCRIPTION_COLUMNS)
    quality = _quality_by_day(quality_results)
    if start >= end:
        raise ValueError("Начальная дата должна быть раньше конечной")
    days = [start + timedelta(days=i) for i in range((end - start).days)]
    rows = []

    for day in days:
        payment = payments.loc[day] if day in payments.index else None
        subscription = subscriptions.loc[day] if day in subscriptions.index else None
        values = {metric: None for metric in METRICS}
        if payment is not None:
            values["refunded_payments"] = payment["refunded_payments"]
            values["revenue"] = payment["revenue"]
            values["successful_payments"] = payment["successful_payments"]
            attempts = payment["payment_attempts"]
            successful = payment["successful_payments"]
            if pd.notna(successful) and successful > 0 and pd.notna(payment["revenue"]):
                values["avg_payment"] = payment["revenue"] / successful
            if pd.notna(attempts) and attempts > 0 and pd.notna(payment["failed_payments"]):
                values["failed_payment_rate"] = payment["failed_payments"] / attempts
        if subscription is not None:
            for metric in SUBSCRIPTION_COLUMNS:
                values[metric] = subscription[metric]

        row = {"day": day}
        for metric in METRICS:
            row[metric], row[f"{metric}_status"] = _value(
                values[metric], _status(day, metric, quality)
            )
        rows.append(row)
    return pd.DataFrame(rows, columns=[
        "day", *(column for metric in METRICS for column in (metric, f"{metric}_status"))
    ])


def calculate_weekly_metrics(
    daily_payments: pd.DataFrame,
    daily_subscriptions: pd.DataFrame,
    quality_results: pd.DataFrame,
    period_active_subscriptions: int | pd.DataFrame | None,
    start: date,
    end: date,
) -> pd.DataFrame:
    """Рассчитать метрики за ровно семь суток [start, end).

    Активные подписки берутся ТОЛЬКО из периодного показателя С6.
    Частичная сумма за неполную неделю всегда маркируется partial.
    """
    if end - start != timedelta(days=7):
        raise ValueError("Недельный интервал должен содержать ровно 7 суток")

    payments = _by_day(daily_payments, PAYMENT_COLUMNS)
    subscriptions = _by_day(daily_subscriptions, SUBSCRIPTION_COLUMNS)
    quality = _quality_by_day(quality_results)
    days = [start + timedelta(days=offset) for offset in range(7)]

    values = {}
    statuses = {}
    for metric in ("revenue", "successful_payments", "refunded_payments", "new_subscriptions", "cancelled_subscriptions"):
        source = subscriptions if metric in SUBSCRIPTION_COLUMNS else payments
        present = [day for day in days if day in source.index and pd.notna(source.at[day, metric])]
        day_statuses = [_status(day, metric, quality) for day in present]
        if not present or all(status == "unavailable" for status in day_statuses):
            values[metric], statuses[metric] = None, "unavailable"
            continue
        valid = [day for day, status in zip(present, day_statuses) if status != "unavailable"]
        if not valid:
            values[metric], statuses[metric] = None, "unavailable"
            continue
        values[metric] = source.loc[valid, metric].sum()
        statuses[metric] = "ok" if len(valid) == 7 and all(
            status == "ok" for status in day_statuses
        ) else "partial"

    # Отношения рассчитываются из недельных сумм, не как средние дневных коэффициентов.
    for metric, numerator, denominator, dependent in (
        ("avg_payment", "revenue", "successful_payments", "avg_payment"),
        ("failed_payment_rate", "failed_payments", "payment_attempts", "failed_payment_rate"),
    ):
        valid = [day for day in days if day in payments.index
                 and pd.notna(payments.at[day, numerator])
                 and pd.notna(payments.at[day, denominator])
                 and _status(day, dependent, quality) != "unavailable"]
        if not valid:
            values[metric], statuses[metric] = None, "unavailable"
            continue
        total_denominator = payments.loc[valid, denominator].sum()
        if total_denominator <= 0:
            values[metric], statuses[metric] = None, "unavailable"
            continue
        values[metric] = payments.loc[valid, numerator].sum() / total_denominator
        statuses[metric] = "ok" if len(valid) == 7 and all(
            _status(day, dependent, quality) == "ok" for day in valid
        ) else "partial"

    active = period_active_subscriptions
    if isinstance(active, pd.DataFrame):
        needed = {"period_start", "period_end", "active_subscriptions"}
        if not needed.issubset(active.columns):
            raise ValueError("Нет полей периодных активных подписок")
        matching = active[
            (pd.to_datetime(active["period_start"]).dt.date == start)
            & (pd.to_datetime(active["period_end"]).dt.date == end)
        ]
        if len(matching) > 1:
            raise ValueError("Дублирующиеся периодные активные подписки")
        active = matching.iloc[0]["active_subscriptions"] if len(matching) else None
    active_status = [_status(day, "active_subscriptions", quality) for day in days]
    if pd.isna(active) or any(status == "unavailable" for status in active_status):
        values["active_subscriptions"], statuses["active_subscriptions"] = None, "unavailable"
    else:
        values["active_subscriptions"] = active
        statuses["active_subscriptions"] = "ok" if all(
            day in subscriptions.index and pd.notna(subscriptions.at[day, "active_subscriptions"])
            and status == "ok" for day, status in zip(days, active_status)
        ) else "partial"

    result = {"period_start": start, "period_end": end}
    for metric in METRICS:
        result[metric] = values[metric]
        result[f"{metric}_status"] = statuses[metric]
    return pd.DataFrame([result])

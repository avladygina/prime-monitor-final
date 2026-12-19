"""Бизнес-аномалии ПРАЙМ и переходы состояния инцидентов."""

from dataclasses import dataclass, replace
from datetime import date, timedelta
from math import isfinite
from statistics import median

import pandas as pd


@dataclass(frozen=True)
class AlertResult:
    day: date
    rule_id: str
    channel: str | None
    value: float | None
    median: float | None
    mad: float | None
    threshold: float | None
    history_count: int
    status: str
    reason: str | None = None


@dataclass(frozen=True)
class Incident:
    rule_id: str
    channel: str | None
    opened_at: date
    last_anomaly_at: date
    closed_at: date | None = None
    status: str = "open"


RULES = (
    ("revenue_drop", "revenue", True),
    ("failed_payment_rate_rise", "failed_payment_rate", False),
    ("cancellations_rise", "cancelled_subscriptions", False),
)
CHANNEL_RULE = "channel_cancellations_rise"


def _number(value: object) -> float | None:
    if pd.isna(value):
        return None
    number = float(value)
    return number if isfinite(number) else None


def _evaluate(day, rule_id, channel, value, history, lower, multiplier, min_history):
    count = len(history)
    center = median(history) if history else None
    mad = median(abs(x - center) for x in history) if history else None
    threshold = None
    reason = None
    if count < min_history:
        reason = "insufficient_history"
    else:
        # Предварительная политика: при MAD=0 граница равна медиане.
        spread = multiplier * 1.4826 * mad
        threshold = center - spread if lower else center + spread
    if value is None:
        reason = "unreliable_current_value"
    if reason is not None:
        status = "not_evaluated"
    else:
        anomaly = value < threshold if lower else value > threshold
        status = "anomaly" if anomaly else "normal"
    return AlertResult(day, rule_id, channel, value, center, mad,
                       threshold, count, status, reason)


def detect_anomalies(
    day: date,
    daily_metrics: pd.DataFrame,
    daily_cancellations_by_channel: pd.DataFrame,
    history_days: int = 28,
    mad_multiplier: float = 4,
    min_history: int = 14,
    tracked_channels: tuple[str, ...] = (),
) -> list[AlertResult]:
    """Проверить день по предыдущим календарным дням; без записи состояния.

    tracked_channels — каналы открытых инцидентов, включая исчезнувшие из окна.
    Настройки MAD предварительные до проверки на реальной истории.
    """
    if not 1 <= min_history <= history_days or not isfinite(mad_multiplier) or mad_multiplier <= 0:
        raise ValueError("Некорректные настройки исторического порога")
    start = day - timedelta(days=history_days)
    metrics = daily_metrics.copy()
    metrics["day"] = pd.to_datetime(metrics["day"]).dt.date
    metrics = metrics[metrics["day"].between(start, day)].set_index("day", verify_integrity=True)
    channels = daily_cancellations_by_channel.copy()
    channels["day"] = pd.to_datetime(channels["day"]).dt.date
    channels = channels[channels["day"].between(start, day)]
    if channels.duplicated(["day", "acquisition_channel"]).any():
        raise ValueError("Повторные строки отмен по каналу и дню")

    def reliable(metric, current_day):
        if current_day not in metrics.index:
            return None
        status = metrics.at[current_day, f"{metric}_status"]
        if pd.isna(status) or status != "ok":
            return None
        return _number(metrics.at[current_day, metric])

    results = []
    for rule_id, metric, lower in RULES:
        history = [value for d in metrics.index if d < day
                   if (value := reliable(metric, d)) is not None]
        results.append(_evaluate(day, rule_id, None, reliable(metric, day),
                                 history, lower, mad_multiplier, min_history))

    # Ноль по отсутствующему каналу допустим только при достоверном
    # общем числе отмен и совпадении суммы каналов с этим числом.
    channel_days = {}
    for d in metrics.index:
        total = reliable("cancelled_subscriptions", d)
        rows = channels[channels["day"] == d]
        values = {row.acquisition_channel: _number(row.cancelled_subscriptions)
                  for row in rows.itertuples(index=False)}
        if (total is not None and all(isinstance(c, str) and v is not None and v >= 0
                                     for c, v in values.items())
                and sum(values.values()) == total):
            channel_days[d] = values
    names = set(tracked_channels)
    for values in channel_days.values():
        names.update(values)
    for channel in sorted(names):
        history = [values.get(channel, 0.0) for d, values in channel_days.items() if d < day]
        value = channel_days[day].get(channel, 0.0) if day in channel_days else None
        results.append(_evaluate(day, CHANNEL_RULE, channel, value, history,
                                 False, mad_multiplier, min_history))
    return results


def update_incidents(
    results: list[AlertResult],
    open_incidents: list[Incident],
) -> tuple[list[Incident], list[Incident]]:
    """Вернуть изменённые инциденты и новые инциденты для уведомлений.

    Вызывать только для основного мониторинга, в порядке дат.
    Передавать открытые инциденты из хранилища. Backfill не вызывает функцию.
    """
    active = {(i.rule_id, i.channel): i for i in open_incidents if i.status == "open"}
    changes = []
    new_incidents = []
    for result in results:
        key = (result.rule_id, result.channel)
        incident = active.get(key)
        if incident is not None and result.day <= incident.last_anomaly_at:
            continue
        if result.status == "anomaly":
            if incident is None:
                incident = Incident(result.rule_id, result.channel, result.day, result.day)
                new_incidents.append(incident)
            else:
                incident = replace(incident, last_anomaly_at=result.day)
            changes.append(incident)
            active[key] = incident
        elif result.status == "normal" and incident is not None:
            changes.append(replace(incident, closed_at=result.day, status="closed"))
            del active[key]
    return changes, new_incidents
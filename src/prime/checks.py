import logging
from dataclasses import dataclass
from datetime import date, timedelta

import pandas as pd

log = logging.getLogger(__name__)

EXPECTED_SOURCES = (
    "payments",
    "transactions",
    "service_usage",
    "support_tickets",
)


@dataclass(frozen=True)
class QualityCheck:
    day: date
    source: str
    check_name: str
    status: str
    actual: float | None
    threshold: float | None
    message: str


def check_source_activity(
    activity: pd.DataFrame,
    target: date,
    history_days: int = 28,
    min_history_days: int = 7,
    volume_threshold: float = 0.7,
) -> list[QualityCheck]:

    results = []

    activity = activity.copy()
    activity["day"] = pd.to_datetime(activity["day"]).dt.date

    for source in EXPECTED_SOURCES:
        current = activity[
            (activity["day"] == target)
            & (activity["source"] == source)
        ]

        # 1. Проверка наличия данных
        row_count = (
            int(current.iloc[0]["row_count"])
            if not current.empty else 0
        )

        results.append(QualityCheck(
            target,
            source,
            "data_presence",
            "ok" if row_count > 0 else "warning",
            row_count,
            1,
            "Данные присутствуют"
            if row_count > 0 else "Данные отсутствуют",
        ))

        if row_count == 0:
            continue

        # 2. Проверка объёма данных
        history = activity[
            (activity["source"] == source)
            & (activity["day"] < target)
            & (activity["day"] >= target - timedelta(days=history_days))
            & (activity["row_count"] > 0)
            & (activity["observed_hours"] == 24)
        ]

        if len(history) >= min_history_days:
            median = float(history["row_count"].median())
            ratio = row_count / median

            results.append(QualityCheck(
                target,
                source,
                "data_volume",
                "warning" if ratio < volume_threshold else "ok",
                round(ratio * 100, 2),
                volume_threshold * 100,
                f"Объём составляет {ratio:.1%} исторической медианы",
            ))
        else:
            results.append(QualityCheck(
                target,
                source,
                "data_volume",
                "not_checked",
                None,
                volume_threshold * 100,
                "Недостаточно исторических данных",
            ))

        # 3. Проверка покрытия суток
        observed_hours = int(current.iloc[0]["observed_hours"])

        results.append(QualityCheck(
            target,
            source,
            "hour_coverage",
            "ok" if observed_hours == 24 else "warning",
            observed_hours,
            24,
            f"Данные присутствуют за {observed_hours} из 24 часов",
        ))

    return results

def check_data_integrity(
    activity: pd.DataFrame,
    quality_stats: pd.DataFrame,
    target: date,
    session_threshold: float = 0.005,
) -> list[QualityCheck]:

    results = []

    activity = activity.copy()
    quality_stats = quality_stats.copy()

    activity["day"] = pd.to_datetime(activity["day"]).dt.date
    quality_stats["day"] = pd.to_datetime(
        quality_stats["day"]
    ).dt.date

    current_activity = activity[activity["day"] == target]
    current_quality = quality_stats[quality_stats["day"] == target]

    rules = (
        ("payments", "nonpositive_payments", 0),
        ("payments", "duplicate_success_payments", 15),
        ("service_usage", "reversed_sessions", session_threshold),
    )

    for source, check_name, threshold in rules:

        source_data = current_activity[
            current_activity["source"] == source
        ]

        if source_data.empty:
            continue

        row_count = int(source_data.iloc[0]["row_count"])

        if row_count == 0:
            continue

        violations = current_quality[
            current_quality["check_name"] == check_name
        ]

        if violations.empty:
            results.append(QualityCheck(
                target,
                source,
                check_name,
                "not_checked",
                None,
                threshold * 100
                if check_name == "reversed_sessions"
                else threshold,
                "Статистика нарушений отсутствует",
            ))
            continue

        issue_count = int(violations.iloc[0]["issue_count"])

        if check_name == "reversed_sessions":
            ratio = issue_count / row_count

            status = "warning" if ratio > threshold else "ok"
            actual = round(ratio * 100, 4)
            limit = threshold * 100

            message = (
                f"Некорректных сессий: {issue_count} "
                f"из {row_count} ({ratio:.2%})"
            )

        else:
            status = "warning" if issue_count > threshold else "ok"
            actual = issue_count
            limit = threshold

            message = f"Количество нарушений: {issue_count}"

        results.append(QualityCheck(
            target,
            source,
            check_name,
            status,
            actual,
            limit,
            message,
        ))

    return results


def check_cancellation_reconciliation(
    subscriptions: pd.DataFrame,
    cancellations: pd.DataFrame,
    target: date,
) -> list[QualityCheck]:

    subscriptions = subscriptions.copy()
    cancellations = cancellations.copy()

    subscriptions["day"] = pd.to_datetime(
        subscriptions["day"]
    ).dt.date

    cancellations["day"] = pd.to_datetime(
        cancellations["day"]
    ).dt.date

    current = subscriptions[
        subscriptions["day"] == target
    ]

    if current.empty:
        return [QualityCheck(
            target,
            "subscriptions",
            "cancellation_reconciliation",
            "not_checked",
            None,
            0,
            "Данные по подпискам отсутствуют",
        )]

    total = int(
        current.iloc[0]["cancelled_subscriptions"]
    )

    by_channel = int(
        cancellations.loc[
            cancellations["day"] == target,
            "cancelled_subscriptions"
        ].sum()
    )

    difference = abs(total - by_channel)

    return [QualityCheck(
        target,
        "subscriptions",
        "cancellation_reconciliation",
        "ok" if difference == 0 else "warning",
        difference,
        0,
        f"Всего отмен: {total}, по каналам: {by_channel}",
    )]

def check_subscription_presence(
    subscriptions: pd.DataFrame,
    target: date,
) -> list[QualityCheck]:
    """Проверить наличие дневного агрегата подписок."""

    subscriptions = subscriptions.copy()
    subscriptions["day"] = pd.to_datetime(
        subscriptions["day"]
    ).dt.date

    current = subscriptions[
        subscriptions["day"] == target
    ]

    row_count = len(current)

    return [QualityCheck(
        target,
        "subscriptions",
        "data_presence",
        "ok" if row_count == 1 else "warning",
        row_count,
        1,
        "Данные по подпискам присутствуют"
        if row_count == 1
        else "Отсутствует уникальная дневная запись по подпискам",
    )]


def run_quality_checks(
    activity: pd.DataFrame,
    quality_stats: pd.DataFrame,
    subscriptions: pd.DataFrame,
    cancellations: pd.DataFrame,
    target: date,
    history_days: int = 28,
) -> list[QualityCheck]:

    results = check_source_activity(
        activity,
        target,
        history_days=history_days,
    )

    results.extend(
        check_data_integrity(
            activity,
            quality_stats,
            target,
        )
    )

    results.extend(
        check_cancellation_reconciliation(
            subscriptions,
            cancellations,
            target,
        )
    )

    results.extend(
        check_subscription_presence(
            subscriptions,
            target,
        )
    )

    for result in results:
        level = (
            logging.WARNING
            if result.status == "warning"
            else logging.INFO
        )

        log.log(
            level,
            "%s | %s | %s | %s | %s",
            result.day,
            result.source,
            result.check_name,
            result.status,
            result.message,
        )

    return results


"""Локальное хранилище данных системы мониторинга ПРАЙМ."""

import logging
import sqlite3
from contextlib import closing
from pathlib import Path
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from dataclasses import asdict, dataclass
from prime.alerts import AlertResult, Incident, CHANNEL_RULE
from prime.checks import QualityCheck

import pandas as pd


log = logging.getLogger(__name__)


def init_storage(db_path: Path) -> None:
    """Создать локальную базу и необходимые таблицы."""

    db_path.parent.mkdir(parents=True, exist_ok=True)

    with closing(sqlite3.connect(db_path)) as conn:
        with conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS daily_payments (
                    day TEXT PRIMARY KEY,
                    payment_attempts INTEGER NOT NULL,
                    successful_payments INTEGER NOT NULL,
                    failed_payments INTEGER NOT NULL,
                    refunded_payments INTEGER NOT NULL,
                    revenue_kopecks INTEGER
                );

                CREATE TABLE IF NOT EXISTS daily_subscriptions (
                    day TEXT PRIMARY KEY,
                    active_subscriptions INTEGER NOT NULL,
                    new_subscriptions INTEGER NOT NULL,
                    cancelled_subscriptions INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS
                daily_cancellations_by_channel (
                    day TEXT NOT NULL,
                    acquisition_channel TEXT NOT NULL,
                    cancelled_subscriptions INTEGER NOT NULL,
                    PRIMARY KEY (day, acquisition_channel)
                );

                CREATE TABLE IF NOT EXISTS daily_source_activity (
                    day TEXT NOT NULL,
                    source TEXT NOT NULL,
                    row_count INTEGER NOT NULL,
                    observed_hours INTEGER NOT NULL,
                    first_event TEXT,
                    last_event TEXT,
                    PRIMARY KEY (day, source)
                );

                CREATE TABLE IF NOT EXISTS daily_quality_stats (
                    day TEXT NOT NULL,
                    check_name TEXT NOT NULL,
                    issue_count INTEGER NOT NULL,
                    PRIMARY KEY (day, check_name)
                );

                CREATE TABLE IF NOT EXISTS loaded_days (
                    day TEXT NOT NULL PRIMARY KEY
                );
            """)

    log.info("Локальное хранилище инициализировано")


def to_kopecks(value) -> int | None:
    """Перевести денежную сумму из рублей в копейки."""

    if pd.isna(value):
        return None

    return int(Decimal(str(value)) * 100)


def save_daily_data(
    db_path: Path,
    start: date,
    end: date,
    payments: pd.DataFrame,
    subscriptions: pd.DataFrame,
    cancellations: pd.DataFrame,
    source_activity: pd.DataFrame,
    quality_stats: pd.DataFrame,
) -> None:
    """Сохранить агрегаты за период [start, end) одной транзакцией."""

    if start >= end:
        raise ValueError("Начальная дата должна быть раньше конечной")

    frames = {
        "daily_payments": payments,
        "daily_subscriptions": subscriptions,
        "daily_cancellations_by_channel": cancellations,
        "daily_source_activity": source_activity,
        "daily_quality_stats": quality_stats,
    }

    # Проверяем, что все записи относятся к заданному периоду.
    for table, frame in frames.items():
        days = pd.to_datetime(frame["day"]).dt.date

        if not ((days >= start) & (days < end)).all():
            raise ValueError(
                f"Таблица {table} содержит данные вне периода"
            )

    init_storage(db_path)

    with closing(sqlite3.connect(db_path)) as conn:
        with conn:
            # Удаляем предыдущие данные только за заданный период.
            for table in frames:
                conn.execute(
                    f"DELETE FROM {table} "
                    "WHERE day >= ? AND day < ?",
                    (start.isoformat(), end.isoformat()),
                )

            conn.executemany(
                """
                INSERT INTO daily_payments
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        str(row.day),
                        int(row.payment_attempts),
                        int(row.successful_payments),
                        int(row.failed_payments),
                        int(row.refunded_payments),
                        to_kopecks(row.revenue),
                    )
                    for row in payments.itertuples(index=False)
                ],
            )

            conn.executemany(
                """
                INSERT INTO daily_subscriptions
                VALUES (?, ?, ?, ?)
                """,
                [
                    (
                        str(row.day),
                        int(row.active_subscriptions),
                        int(row.new_subscriptions),
                        int(row.cancelled_subscriptions),
                    )
                    for row in subscriptions.itertuples(index=False)
                ],
            )

            conn.executemany(
                """
                INSERT INTO daily_cancellations_by_channel
                VALUES (?, ?, ?)
                """,
                [
                    (
                        str(row.day),
                        row.acquisition_channel,
                        int(row.cancelled_subscriptions),
                    )
                    for row in cancellations.itertuples(index=False)
                ],
            )

            conn.executemany(
                """
                INSERT INTO daily_source_activity
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        str(row.day),
                        row.source,
                        int(row.row_count),
                        int(row.observed_hours),
                        None if pd.isna(row.first_event)
                        else row.first_event.isoformat(),
                        None if pd.isna(row.last_event)
                        else row.last_event.isoformat(),
                    )
                    for row in source_activity.itertuples(index=False)
                ],
            )

            conn.executemany(
                """
                INSERT INTO daily_quality_stats
                VALUES (?, ?, ?)
                """,
                [
                    (
                        str(row.day),
                        row.check_name,
                        int(row.issue_count),
                    )
                    for row in quality_stats.itertuples(index=False)
                ],
            )

            conn.executemany(
                """
                INSERT OR IGNORE INTO loaded_days (day)
                VALUES (?)
                """,
                [
                    ((start + timedelta(days=i)).isoformat(),)
                    for i in range((end - start).days)
                ],
            )

    log.info(
        "Данные за период [%s, %s) сохранены в SQLite",
        start,
        end,
    )


def read_daily_data(
    db_path: Path,
    table: str,
    start: date,
    end: date,
) -> pd.DataFrame:
    """Прочитать сохранённые агрегаты за период [start, end)."""

    allowed_tables = {
        "daily_payments",
        "daily_subscriptions",
        "daily_cancellations_by_channel",
        "daily_source_activity",
        "daily_quality_stats",
    }

    if table not in allowed_tables:
        raise ValueError(f"Неизвестная таблица: {table}")

    if start >= end:
        raise ValueError(
            "Начальная дата должна быть раньше конечной"
        )

    if not db_path.exists():
        raise FileNotFoundError(
            f"Локальное хранилище не найдено: {db_path}"
        )

    with closing(sqlite3.connect(db_path)) as conn:
        result = pd.read_sql_query(
            f"""
            SELECT *
            FROM {table}
            WHERE day >= ? AND day < ?
            ORDER BY day
            """,
            conn,
            params=(start.isoformat(), end.isoformat()),
        )

    result["day"] = pd.to_datetime(result["day"]).dt.date

    if table == "daily_payments":
        result["revenue"] = result.pop("revenue_kopecks").map(
            lambda value: None
            if pd.isna(value)
            else Decimal(int(value)) / Decimal(100)
        )

    if table == "daily_source_activity":
        for column in ("first_event", "last_event"):
            result[column] = pd.to_datetime(
                result[column], utc=True
            )

    log.info(
        "Прочитано из %s за период [%s, %s): %s строк",
        table,
        start,
        end,
        len(result),
    )

    return result

def save_quality_results(
    db_path: Path,
    target: date,
    results: list[QualityCheck],
) -> None:

    if not results:
        raise ValueError("Список результатов проверок пуст")

    if any(result.day != target for result in results):
        raise ValueError("Результаты относятся к другой дате")

    db_path.parent.mkdir(parents=True, exist_ok=True)

    with closing(sqlite3.connect(db_path)) as conn:
        with conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS quality_results (
                    day TEXT NOT NULL,
                    source TEXT NOT NULL,
                    check_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    actual REAL,
                    threshold REAL,
                    message TEXT NOT NULL,
                    PRIMARY KEY (day, source, check_name)
                )
            """)

            conn.execute(
                "DELETE FROM quality_results WHERE day = ?",
                (target.isoformat(),),
            )

            conn.executemany("""
                INSERT INTO quality_results (
                    day, source, check_name, status,
                    actual, threshold, message
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, [
                (
                    result.day.isoformat(),
                    result.source,
                    result.check_name,
                    result.status,
                    result.actual,
                    result.threshold,
                    result.message,
                )
                for result in results
            ])
def read_quality_results(
    db_path: Path,
    start: date,
    end: date,
) -> pd.DataFrame:

    if start >= end:
        raise ValueError("Начало периода должно быть раньше конца")

    if not db_path.exists():
        raise FileNotFoundError(db_path)

    with closing(sqlite3.connect(db_path)) as conn:
        result = pd.read_sql_query("""
            SELECT *
            FROM quality_results
            WHERE day >= ? AND day < ?
            ORDER BY day, source, check_name
        """, conn, params=(
            start.isoformat(),
            end.isoformat(),
        ))

    result["day"] = pd.to_datetime(result["day"]).dt.date

    return result

def save_period_active_subscriptions(
    db_path: Path,
    start: date,
    end: date,
    active: int,
) -> None:

    if start >= end:
        raise ValueError("Некорректный период")

    if active < 0:
        raise ValueError("Количество подписок не может быть отрицательным")

    db_path.parent.mkdir(parents=True, exist_ok=True)

    with closing(sqlite3.connect(db_path)) as conn:
        with conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS period_active_subscriptions (
                    period_start TEXT NOT NULL,
                    period_end TEXT NOT NULL,
                    active_subscriptions INTEGER NOT NULL,
                    PRIMARY KEY (period_start, period_end)
                )
            """)

            conn.execute("""
                INSERT INTO period_active_subscriptions (
                    period_start,
                    period_end,
                    active_subscriptions
                )
                VALUES (?, ?, ?)
                ON CONFLICT (period_start, period_end)
                DO UPDATE SET
                    active_subscriptions = excluded.active_subscriptions
            """, (
                start.isoformat(),
                end.isoformat(),
                active,
            ))


def read_period_active_subscriptions(
    db_path: Path,
    start: date,
    end: date,
) -> int | None:

    if start >= end:
        raise ValueError("Некорректный период")

    if not db_path.exists():
        return None

    with closing(sqlite3.connect(db_path)) as conn:
        table = conn.execute("""
            SELECT name
            FROM sqlite_master
            WHERE type = 'table'
              AND name = 'period_active_subscriptions'
        """).fetchone()

        if table is None:
            return None

        row = conn.execute("""
            SELECT active_subscriptions
            FROM period_active_subscriptions
            WHERE period_start = ?
              AND period_end = ?
        """, (
            start.isoformat(),
            end.isoformat(),
        )).fetchone()

    return int(row[0]) if row is not None else None



# Структура таблиц с рассчитанными результатами.
METRIC_TYPES = {
    "revenue": "TEXT",
    "successful_payments": "INTEGER",
    "avg_payment": "TEXT",
    "failed_payment_rate": "REAL",
    "active_subscriptions": "INTEGER",
    "new_subscriptions": "INTEGER",
    "cancelled_subscriptions": "INTEGER",
    "refunded_payments": "INTEGER",
}

METRIC_FIELDS = {
    field: field_type
    for name, value_type in METRIC_TYPES.items()
    for field, field_type in (
        (name, value_type),
        (f"{name}_status", "TEXT"),
    )
}

REPORT_TABLES = {
    "daily_metrics": {
        "day": "TEXT NOT NULL",
        **METRIC_FIELDS,
    },
    "weekly_metrics": {
        "period_start": "TEXT NOT NULL",
        "period_end": "TEXT NOT NULL",
        **METRIC_FIELDS,
    },
    "factor_results": {
        "period_start": "TEXT NOT NULL",
        "period_end": "TEXT NOT NULL",
        "revenue_previous": "TEXT",
        "revenue_current": "TEXT",
        "revenue_delta": "TEXT",
        "active_subscriptions_effect": "TEXT",
        "payments_per_subscription_effect": "TEXT",
        "avg_payment_effect": "TEXT",
        "status": "TEXT",
        "reason": "TEXT",
    },
    "external_metrics": {
        "day": "TEXT NOT NULL",
        "usd_rate": "TEXT",
        "usd_rate_date": "TEXT",
        "revenue_usd": "TEXT",
        "external_message": "TEXT",
    },
    "alert_results": {
        "day": "TEXT NOT NULL",
        "rule_id": "TEXT NOT NULL",
        "channel": "TEXT NOT NULL",
        "value": "REAL",
        "median": "REAL",
        "mad": "REAL",
        "threshold": "REAL",
        "history_count": "INTEGER",
        "status": "TEXT NOT NULL",
        "reason": "TEXT",
    },
    "alert_incidents": {
        "rule_id": "TEXT NOT NULL",
        "channel": "TEXT NOT NULL",
        "opened_at": "TEXT NOT NULL",
        "last_anomaly_at": "TEXT NOT NULL",
        "closed_at": "TEXT",
        "status": "TEXT NOT NULL",
    },
    "quality_results": {
        "day": "TEXT NOT NULL",
        "source": "TEXT NOT NULL",
        "check_name": "TEXT NOT NULL",
        "status": "TEXT NOT NULL",
        "actual": "REAL",
        "threshold": "REAL",
        "message": "TEXT NOT NULL",
    },
}

REPORT_KEYS = {
    "daily_metrics": ("day",),
    "weekly_metrics": ("period_start", "period_end"),
    "factor_results": ("period_start", "period_end"),
    "external_metrics": ("day",),
    "quality_results": ("day", "source", "check_name"),
    "alert_results": ("day", "rule_id", "channel"),
    "alert_incidents": ("rule_id", "channel", "opened_at"),
}


@dataclass(frozen=True)
class Notification:
    """Сообщение для отправки в Telegram."""

    key: str
    report_date: date
    text: str


def create_report_tables(conn: sqlite3.Connection) -> None:
    """Создать таблицы для рассчитанных результатов."""

    for table, fields in REPORT_TABLES.items():
        columns = ", ".join(
            f"{name} {kind}" for name, kind in fields.items()
        )
        keys = ", ".join(REPORT_KEYS[table])

        conn.execute(f"""
            CREATE TABLE IF NOT EXISTS {table} (
                {columns},
                PRIMARY KEY ({keys})
            )
        """)


def write_report_frame(
    conn: sqlite3.Connection,
    table: str,
    frame: pd.DataFrame,
) -> None:
    """Сохранить DataFrame без дублирования записей."""

    fields = REPORT_TABLES[table]
    columns = list(fields)
    keys = list(REPORT_KEYS[table])

    if not set(columns).issubset(frame.columns):
        raise ValueError(f"Отсутствуют поля таблицы {table}")

    if frame.duplicated(keys).any():
        raise ValueError(f"Повторяющиеся ключи в {table}")

    if table == "quality_results":
        conn.executemany(
            "DELETE FROM quality_results WHERE day = ?",
            [(str(day),) for day in frame["day"].unique()],
        )

    rows = []

    for row in frame[columns].itertuples(
        index=False, name=None
    ):
        values = []

        for column, value in zip(columns, row):
            if pd.isna(value):
                values.append(None)
            elif fields[column] == "INTEGER":
                values.append(int(value))
            elif fields[column] == "REAL":
                values.append(float(value))
            else:
                values.append(str(value))

        rows.append(tuple(values))

    placeholders = ", ".join("?" for _ in columns)

    conn.executemany(
        f"INSERT OR REPLACE INTO {table} "
        f"({', '.join(columns)}) VALUES ({placeholders})",
        rows,
    )


def save_report_results(
    db_path: Path,
    result,
    *,
    advance_replay: bool = False,
    alert_results: list[AlertResult] | None = None,
    incident_changes: list[Incident] | None = None,
    notifications: list[Notification] | None = None,
) -> None:
    """Сохранить рассчитанные результаты одной транзакцией."""

    db_path.parent.mkdir(parents=True, exist_ok=True)

    weekly = pd.concat(
        [result.previous_week, result.current_week],
        ignore_index=True,
    )

    external = pd.DataFrame([{
        "day": result.periods.target,
        "usd_rate": result.usd_rate,
        "usd_rate_date": result.usd_rate_date,
        "revenue_usd": result.revenue_usd,
        "external_message": result.external_message,
    }])

    with closing(sqlite3.connect(db_path)) as conn:
        with conn:
            conn.execute("BEGIN")

            create_report_tables(conn)

            write_report_frame(
                conn, "daily_metrics", result.daily_metrics
            )
            write_report_frame(
                conn, "weekly_metrics", weekly
            )
            write_report_frame(
                conn, "factor_results", result.factors
            )
            write_report_frame(
                conn, "external_metrics", external
            )
            write_report_frame(
                conn, "quality_results", result.quality_results
            )

            if alert_results is not None:
                if any(item.day != result.periods.target
                       for item in alert_results):
                    raise ValueError("Алёрты относятся к другой дате")

                frame = pd.DataFrame(
                    [asdict(item) for item in alert_results],
                    columns=list(REPORT_TABLES["alert_results"]),
                )
                frame["channel"] = frame["channel"].fillna("")

                conn.execute(
                    "DELETE FROM alert_results WHERE day = ?",
                    (result.periods.target.isoformat(),),
                )
                write_report_frame(conn, "alert_results", frame)

            if advance_replay and incident_changes:
                frame = pd.DataFrame(
                    [asdict(item) for item in incident_changes]
                )
                frame["channel"] = frame["channel"].fillna("")
                write_report_frame(conn, "alert_incidents", frame)

            if notifications:
                write_notifications(conn, notifications)

            if advance_replay:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS replay_state (
                        id INTEGER PRIMARY KEY CHECK (id = 1),
                        last_report_date TEXT NOT NULL
                    )
                """)

                conn.execute("""
                    INSERT INTO replay_state (id, last_report_date)
                    VALUES (1, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        last_report_date = excluded.last_report_date
                    WHERE excluded.last_report_date > replay_state.last_report_date
                """, (result.periods.report_date.isoformat(),))

    log.info(
        "Результаты отчёта за %s сохранены",
        result.periods.report_date,
    )

def read_report_data(
    db_path: Path,
    table: str,
    start: date,
    end: date,
) -> pd.DataFrame:
    """Прочитать сохранённые результаты за период."""

    if table not in REPORT_TABLES:
        raise ValueError(f"Неизвестная таблица: {table}")

    if start >= end:
        raise ValueError("Некорректный период")

    columns = list(REPORT_TABLES[table])

    if not db_path.exists():
        return pd.DataFrame(columns=columns)

    date_column = "day" if "day" in columns else "period_end"
    if table == "alert_incidents":
        date_column = "opened_at"

    with closing(sqlite3.connect(db_path)) as conn:
        exists = conn.execute("""
            SELECT name
            FROM sqlite_master
            WHERE type = 'table' AND name = ?
        """, (table,)).fetchone()

        if exists is None:
            return pd.DataFrame(columns=columns)

        result = pd.read_sql_query(
            f"""
            SELECT *
            FROM {table}
            WHERE {date_column} >= ?
              AND {date_column} < ?
            ORDER BY {date_column}
            """,
            conn,
            params=(start.isoformat(), end.isoformat()),
        )

    if table in ("alert_results", "alert_incidents"):
        result.loc[result["rule_id"] != CHANNEL_RULE, "channel"] = None

    for column in (
        "day", "period_start", "period_end", "usd_rate_date",
        "opened_at", "last_anomaly_at", "closed_at",
    ):
        if column in result:
            result[column] = pd.to_datetime(result[column]).dt.date

    money_columns = (
        "revenue",
        "avg_payment",
        "revenue_previous",
        "revenue_current",
        "revenue_delta",
        "active_subscriptions_effect",
        "payments_per_subscription_effect",
        "avg_payment_effect",
        "usd_rate",
        "revenue_usd",
    )

    for column in money_columns:
        if column in result:
            result[column] = result[column].map(
                lambda value: None
                if pd.isna(value)
                else Decimal(str(value))
            )

    return result


def read_loaded_days(
    db_path: Path,
    start: date,
    end: date,
) -> set[date]:
    """Получить даты, данные за которые уже загружены."""

    if start >= end:
        raise ValueError("Некорректный период")

    if not db_path.exists():
        return set()

    with closing(sqlite3.connect(db_path)) as conn:
        exists = conn.execute("""
            SELECT name
            FROM sqlite_master
            WHERE type = 'table' AND name = 'loaded_days'
        """).fetchone()

        if exists is None:
            return set()

        rows = conn.execute("""
            SELECT day
            FROM loaded_days
            WHERE day >= ? AND day < ?
        """, (start.isoformat(), end.isoformat())).fetchall()

    return {date.fromisoformat(row[0]) for row in rows}


def read_last_replay_date(db_path: Path) -> date | None:
    """Получить последнюю успешно обработанную дату replay."""

    if not db_path.exists():
        return None

    with closing(sqlite3.connect(db_path)) as conn:
        exists = conn.execute("""
            SELECT name
            FROM sqlite_master
            WHERE type = 'table' AND name = 'replay_state'
        """).fetchone()

        if exists is None:
            return None

        row = conn.execute("""
            SELECT last_report_date
            FROM replay_state
            WHERE id = 1
        """).fetchone()

    return date.fromisoformat(row[0]) if row else None


def read_open_incidents(db_path: Path) -> list[Incident]:
    """Прочитать открытые инциденты для очередного запуска replay."""

    if not db_path.exists():
        return []

    with closing(sqlite3.connect(db_path)) as conn:
        exists = conn.execute("""
            SELECT name
            FROM sqlite_master
            WHERE type = 'table' AND name = 'alert_incidents'
        """).fetchone()

        if exists is None:
            return []

        rows = conn.execute("""
            SELECT rule_id, channel, opened_at, last_anomaly_at
            FROM alert_incidents
            WHERE status = 'open'
            ORDER BY opened_at, rule_id, channel
        """).fetchall()

    return [
        Incident(
            rule_id=rule_id,
            channel=channel if rule_id == CHANNEL_RULE else None,
            opened_at=date.fromisoformat(opened_at),
            last_anomaly_at=date.fromisoformat(last_anomaly_at),
        )
        for rule_id, channel, opened_at, last_anomaly_at in rows
    ]


def write_notifications(
    conn: sqlite3.Connection,
    notifications: list[Notification],
) -> None:
    """Сохранить уведомления без повторного добавления."""

    conn.execute("""
        CREATE TABLE IF NOT EXISTS notification_queue (
            notification_key TEXT PRIMARY KEY NOT NULL,
            report_date TEXT NOT NULL,
            message TEXT NOT NULL,
            sent_at TEXT
        )
    """)

    conn.executemany("""
        INSERT INTO notification_queue (
            notification_key, report_date, message
        )
        VALUES (?, ?, ?)
        ON CONFLICT(notification_key) DO NOTHING
    """, [
        (
            notification.key,
            notification.report_date.isoformat(),
            notification.text,
        )
        for notification in notifications
    ])


def read_pending_notifications(db_path: Path) -> list[Notification]:
    """Прочитать уведомления, которые ещё не отправлены."""

    if not db_path.exists():
        return []

    with closing(sqlite3.connect(db_path)) as conn:
        exists = conn.execute("""
            SELECT name
            FROM sqlite_master
            WHERE type = 'table' AND name = 'notification_queue'
        """).fetchone()

        if exists is None:
            return []

        rows = conn.execute("""
            SELECT notification_key, report_date, message
            FROM notification_queue
            WHERE sent_at IS NULL
            ORDER BY report_date, rowid
        """).fetchall()

    return [
        Notification(key, date.fromisoformat(report_date), message)
        for key, report_date, message in rows
    ]


def mark_notification_sent(db_path: Path, key: str) -> None:
    """Отметить успешно отправленное уведомление."""

    with closing(sqlite3.connect(db_path)) as conn:
        with conn:
            conn.execute("""
                UPDATE notification_queue
                SET sent_at = ?
                WHERE notification_key = ?
                  AND sent_at IS NULL
            """, (
                datetime.now(timezone.utc).isoformat(),
                key,
            ))

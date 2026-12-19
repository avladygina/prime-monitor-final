"""Загрузка данных из учебной базы ПРАЙМ."""

import logging
from datetime import date

import pandas as pd
from sqlalchemy import Engine, text

from prime.config import Settings


log = logging.getLogger(__name__)


def load_daily_payments(
    engine: Engine,
    settings: Settings,
    start: date,
    end: date,
) -> pd.DataFrame:
    """Загрузить дневные показатели платежей за период [start, end)."""

    if start >= end:
        raise ValueError("Начальная дата должна быть раньше конечной")

    schema = engine.dialect.identifier_preparer.quote_schema(
        settings.db_schema
    )

    query = text(f"""
        SELECT
            CAST(paid_at AS date) AS day,
            COUNT(*) AS payment_attempts,
            COUNT(*) FILTER (
                WHERE status = 'success'
            ) AS successful_payments,
            COUNT(*) FILTER (
                WHERE status = 'failed'
            ) AS failed_payments,
            COUNT(*) FILTER (
                WHERE status = 'refunded'
            ) AS refunded_payments,
            CASE
                WHEN COUNT(*) FILTER (
                    WHERE status = 'success'
                ) = 0 THEN 0
                WHEN COUNT(*) FILTER (
                    WHERE status = 'success' AND amount IS NULL
                ) > 0 THEN NULL
                ELSE SUM(amount) FILTER (
                    WHERE status = 'success'
                )
            END AS revenue
        FROM {schema}.payments
        WHERE paid_at >= :start
          AND paid_at < :end
        GROUP BY CAST(paid_at AS date)
        ORDER BY day
    """)

    with engine.connect() as conn:
        conn.execute(text("SET LOCAL TIME ZONE 'UTC'"))

        result = pd.read_sql_query(
            query,
            conn,
            params={"start": start, "end": end},
            coerce_float=False,
        )

    log.info(
        "Загружены агрегаты платежей за период [%s, %s): %s дней",
        start,
        end,
        len(result),
    )

    return result


def load_daily_subscriptions(
    engine: Engine,
    settings: Settings,
    start: date,
    end: date,
) -> pd.DataFrame:
    """Загрузить дневные показатели подписок за период [start, end)."""

    if start >= end:
        raise ValueError("Начальная дата должна быть раньше конечной")

    schema = engine.dialect.identifier_preparer.quote_schema(
        settings.db_schema
    )

    query = text(f"""
        WITH calendar AS (
            SELECT CAST(d AS date) AS day
            FROM generate_series(
                CAST(:start AS date),
                CAST(:end AS date) - 1,
                interval '1 day'
            ) AS d
        ),
        initial AS (
            SELECT COUNT(*) AS active_count
            FROM {schema}.subscriptions
            WHERE started_at < :start
              AND (ended_at IS NULL OR ended_at >= :start)
        ),
        started AS (
            SELECT
                CAST(started_at AS date) AS day,
                COUNT(*) AS new_subscriptions
            FROM {schema}.subscriptions
            WHERE started_at >= :start
              AND started_at < :end
            GROUP BY CAST(started_at AS date)
        ),
        ended AS (
            SELECT
                CAST(ended_at AS date) AS day,
                COUNT(*) AS cancelled_subscriptions
            FROM {schema}.subscriptions
            WHERE ended_at >= :start
              AND ended_at < :end
            GROUP BY CAST(ended_at AS date)
        ),
        daily AS (
            SELECT
                c.day,
                COALESCE(s.new_subscriptions, 0)
                    AS new_subscriptions,
                COALESCE(e.cancelled_subscriptions, 0)
                    AS cancelled_subscriptions
            FROM calendar c
            LEFT JOIN started s ON c.day = s.day
            LEFT JOIN ended e ON c.day = e.day
        )
        SELECT
            day,
            CAST(
                (SELECT active_count FROM initial)
                + SUM(
                    new_subscriptions - cancelled_subscriptions
                ) OVER (ORDER BY day)
                AS bigint
            ) AS active_subscriptions,
            new_subscriptions,
            cancelled_subscriptions
        FROM daily
        ORDER BY day
    """)

    with engine.connect() as conn:
        conn.execute(text("SET LOCAL TIME ZONE 'UTC'"))

        result = pd.read_sql_query(
            query,
            conn,
            params={"start": start, "end": end},
        )

    log.info(
        "Загружены агрегаты подписок за период [%s, %s): %s дней",
        start,
        end,
        len(result),
    )

    return result


def load_daily_cancellations_by_channel(
    engine: Engine,
    settings: Settings,
    start: date,
    end: date,
) -> pd.DataFrame:
    """Загрузить количество завершённых подписок по дням и каналам."""

    if start >= end:
        raise ValueError("Начальная дата должна быть раньше конечной")

    schema = engine.dialect.identifier_preparer.quote_schema(
        settings.db_schema
    )

    query = text(f"""
        SELECT
            CAST(s.ended_at AS date) AS day,
            COALESCE(
                NULLIF(TRIM(c.acquisition_channel), ''),
                'без канала'
            ) AS acquisition_channel,
            COUNT(*) AS cancelled_subscriptions
        FROM {schema}.subscriptions AS s
        LEFT JOIN {schema}.clients AS c
            ON s.owner_client_id = c.client_id
        WHERE s.ended_at >= :start
          AND s.ended_at < :end
        GROUP BY 1, 2
        ORDER BY day, acquisition_channel
    """)

    with engine.connect() as conn:
        conn.execute(text("SET LOCAL TIME ZONE 'UTC'"))

        result = pd.read_sql_query(
            query,
            conn,
            params={"start": start, "end": end},
        )

    log.info(
        "Загружены отмены по каналам за период [%s, %s): %s строк",
        start,
        end,
        len(result),
    )

    return result


def load_daily_source_activity(
    engine: Engine,
    settings: Settings,
    start: date,
    end: date,
) -> pd.DataFrame:
    """Загрузить дневную статистику поступления данных."""

    if start >= end:
        raise ValueError("Начальная дата должна быть раньше конечной")

    preparer = engine.dialect.identifier_preparer
    schema = preparer.quote_schema(settings.db_schema)

    sources = {
        "payments": "paid_at",
        "transactions": "occurred_at",
        "service_usage": "started_at",
        "support_tickets": "created_at",
    }

    results = []

    with engine.connect() as conn:
        conn.execute(text("SET LOCAL TIME ZONE 'UTC'"))

        for table, timestamp_column in sources.items():
            table_sql = preparer.quote(table)
            column_sql = preparer.quote(timestamp_column)

            query = text(f"""
                SELECT
                    CAST({column_sql} AS date) AS day,
                    COUNT(*) AS row_count,
                    COUNT(DISTINCT EXTRACT(
                        HOUR FROM {column_sql}
                    )) AS observed_hours,
                    MIN({column_sql}) AS first_event,
                    MAX({column_sql}) AS last_event
                FROM {schema}.{table_sql}
                WHERE {column_sql} >= :start
                  AND {column_sql} < :end
                GROUP BY 1
                ORDER BY day
            """)

            result = pd.read_sql_query(
                query,
                conn,
                params={"start": start, "end": end},
            )

            result["source"] = table
            results.append(result)

            log.info(
                "Источник %s, период [%s, %s): %s записей",
                table,
                start,
                end,
                result["row_count"].sum(),
            )

    return pd.concat(results, ignore_index=True)


def load_daily_quality_stats(
    engine: Engine,
    settings: Settings,
    start: date,
    end: date,
) -> pd.DataFrame:

    if start >= end:
        raise ValueError("Начало периода должно быть раньше конца")

    schema = engine.dialect.identifier_preparer.quote_schema(
        settings.db_schema
    )

    query = text(f"""
        WITH payment_stats AS (
            SELECT
                CAST(paid_at AS date) AS day,
                COUNT(*) FILTER (
                    WHERE status = 'success'
                      AND (amount IS NULL OR amount <= 0)
                ) AS nonpositive_payments
            FROM {schema}.payments
            WHERE paid_at >= :start
              AND paid_at < :end
            GROUP BY 1
        ),

        ordered_payments AS (
            SELECT
                paid_at,
                LAG(paid_at) OVER (
                    PARTITION BY subscription_id, amount
                    ORDER BY paid_at, payment_id
                ) AS previous_paid_at
            FROM {schema}.payments
            WHERE status = 'success'
              AND subscription_id IS NOT NULL
              AND amount IS NOT NULL
              AND paid_at >= CAST(:start AS date)
                  - INTERVAL '20 minutes'
              AND paid_at < :end
        ),

        duplicate_stats AS (
            SELECT
                CAST(paid_at AS date) AS day,
                COUNT(*) FILTER (
                    WHERE paid_at - previous_paid_at
                        < INTERVAL '20 minutes'
                ) AS duplicate_success_payments
            FROM ordered_payments
            WHERE paid_at >= :start
            GROUP BY 1
        ),

        session_stats AS (
            SELECT
                CAST(started_at AS date) AS day,
                COUNT(*) FILTER (
                    WHERE ended_at < started_at
                ) AS reversed_sessions
            FROM {schema}.service_usage
            WHERE started_at >= :start
              AND started_at < :end
            GROUP BY 1
        )

        SELECT
            day,
            'nonpositive_payments' AS check_name,
            nonpositive_payments AS issue_count
        FROM payment_stats

        UNION ALL

        SELECT
            p.day,
            'duplicate_success_payments' AS check_name,
            COALESCE(d.duplicate_success_payments, 0)
                AS issue_count
        FROM payment_stats p
        LEFT JOIN duplicate_stats d ON p.day = d.day

        UNION ALL

        SELECT
            day,
            'reversed_sessions' AS check_name,
            reversed_sessions AS issue_count
        FROM session_stats

        ORDER BY day, check_name
    """)

    with engine.connect() as conn:
        conn.execute(text("SET LOCAL TIME ZONE 'UTC'"))

        result = pd.read_sql_query(
            query,
            conn,
            params={"start": start, "end": end},
        )

    log.info(
        "Загружена статистика качества данных: %s строк",
        len(result),
    )

    return result


def load_and_save_data(
    engine: Engine,
    settings: Settings,
    start: date,
    end: date,
) -> None:
    """Загрузить данные из PostgreSQL и сохранить в SQLite."""

    from prime.store import save_daily_data

    log.info("Начата загрузка данных за [%s, %s)", start, end)

    payments = load_daily_payments(engine, settings, start, end)
    subscriptions = load_daily_subscriptions(engine, settings, start, end)
    cancellations = load_daily_cancellations_by_channel(
        engine, settings, start, end
    )
    source_activity = load_daily_source_activity(
        engine, settings, start, end
    )
    quality_stats = load_daily_quality_stats(
        engine, settings, start, end
    )

    save_daily_data(
        settings.sqlite_path,
        start,
        end,
        payments,
        subscriptions,
        cancellations,
        source_activity,
        quality_stats,
    )

    log.info("Загрузка данных успешно завершена")


def load_period_active_subscriptions(
    engine: Engine,
    settings: Settings,
    start: date,
    end: date,
) -> int:
    """Количество активных подписок за период по методике С6."""

    if start >= end:
        raise ValueError(
            "Начало периода должно быть раньше конца"
        )

    schema = engine.dialect.identifier_preparer.quote_schema(
        settings.db_schema
    )

    query = text(f"""
        SELECT COUNT(*)
        FROM {schema}.subscriptions
        WHERE started_at < :end
          AND (
              ended_at IS NULL
              OR ended_at >= :start
          )
    """)

    with engine.connect() as conn:
        conn.execute(text("SET LOCAL TIME ZONE 'UTC'"))

        active = conn.execute(
            query,
            {"start": start, "end": end},
        ).scalar_one()

    log.info(
        "Активные подписки за период [%s, %s): %s",
        start, end, active,
    )

    return int(active)

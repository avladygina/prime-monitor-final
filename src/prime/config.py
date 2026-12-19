"""Конфигурация системы мониторинга ПРАЙМ."""

import os
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import Engine, create_engine


ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    """Общие настройки системы."""

    dsn: str = field(repr=False)
    db_schema: str
    data_dir: Path
    sqlite_path: Path
    log_path: Path
    start_date: date
    end_date: date
    history_days: int
    alert_mad_multiplier: float
    telegram_token: str = field(repr=False)
    telegram_chat_id: str = field(repr=False)


def load_settings() -> Settings:
    """Загрузить настройки из переменных окружения."""

    load_dotenv(ROOT / ".env")

    data_dir = ROOT / os.getenv("PRIME_DATA_DIR", "data")

    return Settings(
        dsn=os.getenv("PRIME_DSN", ""),
        db_schema=os.getenv("PRIME_SCHEMA", "prime"),
        data_dir=data_dir,
        sqlite_path=data_dir / "monitor.sqlite3",
        log_path=ROOT / "logs" / "prime.log",
        start_date=date.fromisoformat(
            os.getenv("PRIME_START_DATE", "2025-02-04")
        ),
        end_date=date.fromisoformat(
            os.getenv("PRIME_END_DATE", "2026-08-31")
        ),
        history_days=int(os.getenv("PRIME_HISTORY_DAYS", "28")),
        alert_mad_multiplier=float(
            os.getenv("PRIME_ALERT_MAD_MULTIPLIER", "5")
        ),
        telegram_token=os.getenv("TELEGRAM_TOKEN", ""),
        telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", ""),
    )


def get_engine(settings: Settings | None = None) -> Engine:
    """Вернуть движок SQLAlchemy к базе ПРАЙМ."""

    if settings is None:
        settings = load_settings()

    if not settings.dsn:
        raise RuntimeError(
            "Не найдена переменная PRIME_DSN. "
            "Скопируйте .env.example в .env и впишите строку "
            "подключения, которую выдал бот курса."
        )

    return create_engine(settings.dsn)

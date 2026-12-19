"""Текстовые отчёты и предупреждения ПРАЙМ."""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

import pandas as pd

from prime.metrics import METRICS

if TYPE_CHECKING:
    from prime.alerts import AlertResult
    from prime.pipeline import ReportData

LABELS = {
    'revenue': 'Выручка',
    'successful_payments': 'Успешные платежи',
    'avg_payment': 'Средний платёж',
    'failed_payment_rate': 'Доля неуспешных платежей',
    'active_subscriptions': 'Активные подписки',
    'new_subscriptions': 'Новые подписки',
    'cancelled_subscriptions': 'Отмены подписок',
    'refunded_payments': 'Возвраты платежей',
}
RULES = {
    'revenue_drop': ('Падение выручки', 'revenue', 'число платежей, активные подписки и средний платёж'),
    'failed_payment_rate_rise': ('Рост доли неуспешных платежей', 'failed_payment_rate', 'причины отказов и работу платёжного сервиса'),
    'cancellations_rise': ('Рост отмен подписок', 'cancelled_subscriptions', 'причины отмен и распределение по каналам'),
    'channel_cancellations_rise': ('Рост отмен по каналу', 'cancelled_subscriptions', 'причины отмен в указанном канале'),
}


def _number(value, digits=0, signed=False):
    return format(value, f'{"+" if signed else ""},.{digits}f').replace(',', ' ').replace('.', ',')


def _value(metric, value):
    if pd.isna(value):
        return 'Нет данных'
    if metric == 'failed_payment_rate':
        return _number(value * 100, 2) + '%'
    if metric in ('revenue', 'avg_payment'):
        return _number(value, 2) + ' ₽'
    return _number(value)


def _metric(row, metric):
    if row[f'{metric}_status'] == 'unavailable':
        return 'Нет данных'
    return _value(metric, row[metric]) + ('*' if row[f'{metric}_status'] == 'partial' else '')


def _change(old, new, metric):
    if any(row[f'{metric}_status'] != 'ok' or pd.isna(row[metric]) for row in (old, new)):
        return 'н/д'
    a, b = (Decimal(str(row[metric])) for row in (old, new))
    if metric == 'failed_payment_rate':
        return _number((b - a) * 100, 2, True) + ' п.п.'
    if a == 0:
        return 'н/д'
    return _number((b - a) / a * 100, 1, True) + '%'


def _day_rows(frame, day):
    return frame if frame.empty else frame.loc[pd.to_datetime(frame['day']).dt.date == day]


def format_alert(alert: AlertResult) -> str:
    """Сформировать предупреждение только для обнаруженной аномалии."""
    if alert.status != 'anomaly':
        raise ValueError('Предупреждение формируется только для аномалии')
    title, metric, advice = RULES[alert.rule_id]
    lines = [f'⚠ Бизнес-аномалия — {alert.day:%d.%m.%Y}', title]
    if alert.channel is not None:
        lines.append(f'Канал: {alert.channel}')
    lines.extend([f'Факт: {_value(metric, alert.value)}',
                  f'Медиана: {_value(metric, alert.median)}',
                  f'Порог: {_value(metric, alert.threshold)}'])
    if alert.value is not None and alert.median is not None:
        delta = alert.value - alert.median
        deviation = (_number(delta * 100, 2, True) + ' п.п.' if metric == 'failed_payment_rate'
                     else _number(delta, 2 if metric == 'revenue' else 0, True) + (' ₽' if metric == 'revenue' else ''))
        lines.append(f'Отклонение от медианы: {deviation}')
    lines.append(f'Что проверить: {advice}.')
    return '\n'.join(lines)


def format_report(data: ReportData) -> str:
    """Сформировать отчёт без записи состояния и отправки сообщений."""
    p = data.periods
    daily = _day_rows(data.daily_metrics, p.target).iloc[0]
    old, new = data.previous_week.iloc[0], data.current_week.iloc[0]
    lines = [
    'PRIME | Ежедневный отчёт',
    f'Дата отчёта: {p.report_date:%d.%m.%Y}',
    f'Анализируемый день: {p.target:%d.%m.%Y}',
    '',
    'Дневные показатели',
]
    lines.extend(f'{LABELS[m]}: {_metric(daily, m)}' for m in METRICS)
    lines.extend(['', f'Неделя {p.current_start:%d.%m}–{p.target:%d.%m.%Y}',
                  f'Сравнение с {p.previous_start:%d.%m}–{p.current_start - timedelta(days=1):%d.%m.%Y}'])
    lines.extend(f'{LABELS[m]}: {_metric(new, m)} ({_change(old, new, m)})' for m in METRICS)
    lines.append('* — неполные или недостаточно надёжные данные; н/д — изменение недоступно.')
    lines.extend(['', 'Факторы изменения недельной выручки'])
    factor = data.factors.iloc[0]
    if factor['status'] == 'ok':
        for key, label in [('active_subscriptions_effect', 'Активные подписки'), ('payments_per_subscription_effect', 'Платежи на подписку'), ('avg_payment_effect', 'Средний платёж'), ('revenue_delta', 'Итого')]:
            lines.append(f'{label}: {_number(factor[key], 2, True)} ₽')
    else:
        lines.append(f'Недоступно: {factor["reason"]}')
    lines.extend(['', 'Отмены по каналам'])
    channels = _day_rows(data.cancellations, p.target)
    if daily['cancelled_subscriptions_status'] != 'ok':
        lines.append('Распределение не подтверждено качеством данных.')
    elif channels.empty:
        lines.append('Отмен нет.' if daily['cancelled_subscriptions'] == 0 else 'Нет данных по каналам.')
    else:
        for row in channels.sort_values('cancelled_subscriptions', ascending=False).itertuples(index=False):
            lines.append(f'{row.acquisition_channel}: {_value("cancelled_subscriptions", row.cancelled_subscriptions)}')
    lines.extend(['', 'Качество данных'])
    quality = _day_rows(data.quality_results, p.target)
    issues = quality[quality['status'] != 'ok'] if not quality.empty else quality
    if quality.empty:
        lines.append('Нет результатов проверок.')
    elif issues.empty:
        lines.append('Проблем не обнаружено.')
    else:
        for row in issues.itertuples(index=False):
            prefix = 'Предупреждение' if row.status == 'warning' else 'Не проверено'
            lines.append(f'{prefix}: {row.source} — {row.check_name}: {row.message}')
    lines.extend(['', 'Бизнес-аномалии'])
    alerts = [a for a in data.alert_results if a.day == p.target]
    anomalies = [a for a in alerts if a.status == 'anomaly']
    skipped = sum(a.status == 'not_evaluated' for a in alerts)
    if anomalies:
        for a in anomalies:
            title, metric, _ = RULES[a.rule_id]
            channel = f' ({a.channel})' if a.channel is not None else ''
            lines.append(f'{title}{channel}: {_value(metric, a.value)}; медиана {_value(metric, a.median)}')
    elif alerts and skipped < len(alerts):
        lines.append('Среди выполненных проверок аномалий нет.')
    else:
        lines.append('Нет выполненных проверок аномалий.')
    if skipped:
        lines.append(f'Не выполнено проверок: {skipped}.')
    lines.extend(['', 'Курс и выручка в USD'])
    if data.usd_rate is not None:
        lines.append(f'Курс ЦБ: {_number(data.usd_rate, 4)} ₽/USD ({data.usd_rate_date:%d.%m.%Y})')
    if data.revenue_usd is not None:
        lines.append(f'Выручка: {_number(data.revenue_usd, 2)} USD')
    if data.external_message:
        lines.append(data.external_message)
    return '\n'.join(lines)

"""Дашборд сохранённых результатов мониторинга ПРАЙМ."""

from datetime import timedelta

import pandas as pd
from matplotlib import pyplot as plt

from prime.config import load_settings
from prime.factors import waterfall
from prime.pipeline import get_report_periods
from prime.store import read_daily_data, read_report_data


LABELS = {
    'revenue': 'Выручка, ₽',
    'successful_payments': 'Успешные платежи',
    'avg_payment': 'Средний платёж, ₽',
    'failed_payment_rate': 'Доля неуспешных платежей, %',
    'active_subscriptions': 'Активные подписки',
    'new_subscriptions': 'Новые подписки',
    'cancelled_subscriptions': 'Отмены подписок',
    'refunded_payments': 'Возвраты платежей',
}


def metric_value(row, metric):
    """Отображаемое значение с учётом статуса и единиц измерения."""
    value = row[metric]
    status = row[f'{metric}_status']
    if status not in ('ok', 'partial') or pd.isna(value):
        return None
    return float(value) * (100 if metric == 'failed_payment_rate' else 1)


def metric_text(row, metric):
    value = metric_value(row, metric)
    if value is None:
        return 'Нет данных'
    decimals = 2 if metric in ('revenue', 'avg_payment', 'failed_payment_rate') else 0
    text = f'{value:,.{decimals}f}'.replace(',', ' ').replace('.', ',')
    return text + (' *' if row[f'{metric}_status'] == 'partial' else '')


def load_report(db_path, report_date, history_days):
    """Читать только сохранённые результаты выбранного отчёта."""
    p = get_report_periods(report_date, history_days)
    external = read_report_data(db_path, 'external_metrics', p.target, report_date)
    if external.empty:
        return None
    weekly = read_report_data(db_path, 'weekly_metrics', p.current_start, report_date + timedelta(days=1))
    previous = weekly[(weekly.period_start == p.previous_start) & (weekly.period_end == p.current_start)]
    current = weekly[(weekly.period_start == p.current_start) & (weekly.period_end == report_date)]
    factors = read_report_data(db_path, 'factor_results', report_date, report_date + timedelta(days=1))
    factors = factors[factors.period_start == p.current_start]
    return {
        'daily': read_report_data(db_path, 'daily_metrics', p.target, report_date),
        'previous': previous,
        'current': current,
        'factors': factors,
        'quality': read_report_data(db_path, 'quality_results', p.target, report_date),
        'cancellations': read_daily_data(db_path, 'daily_cancellations_by_channel', p.target, report_date),
        'external': external,
    }


def main():
    import streamlit as st

    st.set_page_config(page_title='PRIME | Мониторинг', layout='wide')
    st.title('PRIME | Мониторинг подписки')
    settings = load_settings()
    db = settings.sqlite_path
    report_date = st.sidebar.date_input('Дата отчёта', value=settings.end_date,
                                        min_value=settings.start_date, max_value=settings.end_date)
    target = report_date - timedelta(days=1)
    st.caption(f'Дата отчёта: {report_date:%d.%m.%Y} | Анализируемый день: {target:%d.%m.%Y}')
    data = load_report(db, report_date, settings.history_days)
    if data is None:
        st.info('За выбранную дату результаты отчёта ещё не сохранены в SQLite.')
        return
    st.caption('* — неполные данные. Отсутствующие значения не заменяются нулями.')
    start = st.sidebar.date_input('Начало истории (анализируемый день)',
                                  value=max(settings.start_date - timedelta(days=1), target - timedelta(days=27)),
                                  min_value=settings.start_date - timedelta(days=1), max_value=target)
    st.header('1. Дневные показатели')
    if data['daily'].empty:
        st.info('Нет дневных показателей.')
    else:
        row = data['daily'].iloc[0]
        for offset in (0, 4):
            for col, metric in zip(st.columns(4), list(LABELS)[offset:offset + 4]):
                col.metric(LABELS[metric], metric_text(row, metric))

    st.header('2. Динамика метрик')
    metric = st.selectbox('Метрика', list(LABELS), format_func=LABELS.get)
    history = read_report_data(db, 'daily_metrics', start, report_date)
    if history.empty:
        st.info('Нет сохранённых показателей за период.')
    else:
        history['Значение'] = [metric_value(row, metric) for _, row in history.iterrows()]
        history['Полные данные'] = history['Значение'].where(history[f'{metric}_status'] == 'ok')
        history['Неполные данные'] = history['Значение'].where(history[f'{metric}_status'] == 'partial')
        chart = history.set_index('day')[['Полные данные', 'Неполные данные']]
        chart.index = pd.to_datetime(chart.index)
        chart = chart.reindex(pd.date_range(start, target))
        st.line_chart(chart)
        st.dataframe(history[['day', 'Значение', f'{metric}_status']], hide_index=True)

    st.header('3. Сравнение недель')
    old, new = data['previous'], data['current']
    st.caption(f'{report_date - timedelta(days=14):%d.%m.%Y}–{report_date - timedelta(days=8):%d.%m.%Y} / '
               f'{report_date - timedelta(days=7):%d.%m.%Y}–{target:%d.%m.%Y}')
    rows = []
    for key, label in LABELS.items():
        rows.append({'Метрика': label,
                     'Предыдущая неделя': metric_text(old.iloc[0], key) if not old.empty else 'Нет данных',
                     'Текущая неделя': metric_text(new.iloc[0], key) if not new.empty else 'Нет данных'})
    st.dataframe(pd.DataFrame(rows), hide_index=True)

    st.header('4. Факторный анализ')
    factors = data['factors']
    if factors.empty:
        st.info('Факторный анализ не сохранён.')
    elif factors.iloc[0].status != 'ok':
        st.warning(factors.iloc[0].reason or 'Факторный анализ недоступен.')
    else:
        ax = waterfall(factors)
        st.pyplot(ax.figure)
        plt.close(ax.figure)

    st.header('5. Отмены по каналам')
    cancellations = data['cancellations']
    if data['daily'].empty or metric_value(data['daily'].iloc[0], 'cancelled_subscriptions') is None:
        st.info('Данные об отменах недоступны.')
    elif cancellations.empty:
        st.info('Нет сохранённых строк по каналам.')
    else:
        if data['daily'].iloc[0].cancelled_subscriptions_status == 'partial':
            st.warning('Данные об отменах неполные.')
        st.bar_chart(cancellations.set_index('acquisition_channel')['cancelled_subscriptions'])
        st.dataframe(cancellations, hide_index=True)

    st.header('6. Качество данных')
    if data['quality'].empty:
        st.info('Результаты проверок не сохранены.')
    else:
        st.dataframe(data['quality'], hide_index=True)

    st.header('7. История аномалий')
    alerts = read_report_data(db, 'alert_results', start, report_date)
    if alerts.empty:
        st.info('Результаты проверок аномалий за период не сохранены.')
    else:
        anomalies = alerts[alerts.status == 'anomaly']
        if anomalies.empty:
            st.info('Среди сохранённых проверок аномалии не обнаружены.')
        else:
            st.dataframe(anomalies, hide_index=True)
        unchecked = alerts[alerts.status == 'not_evaluated']
        if not unchecked.empty:
            st.warning('Некоторые проверки не выполнены.')
            st.dataframe(unchecked, hide_index=True)

    st.header('8. Внешние данные')
    external = data['external'].iloc[0]
    for key, label in [('usd_rate', 'Курс USD/RUB'), ('usd_rate_date', 'Дата курса'), ('revenue_usd', 'Выручка, USD')]:
        value = external[key]
        st.write(f'{label}: {value if pd.notna(value) else "Нет данных"}')
    if pd.notna(external.external_message):
        st.warning(external.external_message)


if __name__ == '__main__':
    main()

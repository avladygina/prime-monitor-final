import unittest
from datetime import date, timedelta
from decimal import Decimal

import pandas as pd
from prime.alerts import AlertResult
from prime.metrics import METRICS
from prime.pipeline import ReportData, get_report_periods
from prime.report import format_alert, format_report


class ReportTests(unittest.TestCase):
    def setUp(self):
        p = get_report_periods(date(2026, 8, 24))
        row = {m: 100 for m in METRICS}
        row.update({f'{m}_status': 'ok' for m in METRICS})
        row['failed_payment_rate'] = 0.04
        self.data = ReportData(
            periods=p,
            daily_metrics=pd.DataFrame([dict(row, day=p.target - timedelta(days=1), revenue=999999), dict(row, day=p.target)]),
            previous_week=pd.DataFrame([row]), current_week=pd.DataFrame([dict(row, failed_payment_rate=0.05)]),
            factors=pd.DataFrame([{'status': 'ok', 'active_subscriptions_effect': Decimal('10'), 'payments_per_subscription_effect': Decimal('-5'), 'avg_payment_effect': Decimal('2'), 'revenue_delta': Decimal('7')}]),
            quality_results=pd.DataFrame([{'day': p.target - timedelta(days=1), 'status': 'warning', 'source': 'payments', 'check_name': 'history', 'message': 'СТАРАЯ ОШИБКА'}, {'day': p.target, 'status': 'warning', 'source': 'payments', 'check_name': 'hour_coverage', 'message': 'Текущая ошибка'}]),
            cancellations=pd.DataFrame([{'day': p.target, 'acquisition_channel': 'web', 'cancelled_subscriptions': 100}]),
            usd_rate=None, usd_rate_date=None, revenue_usd=None, external_message='Курс недоступен',
        )

    def test_report(self):
        text = format_report(self.data)
        self.assertIn('Дата отчёта: 24.08.2026', text)
        self.assertIn('Анализируемый день: 23.08.2026', text)
        for value in ('23.08.2026', 'Выручка: 100,00 ₽', '+1,00 п.п.', 'Текущая ошибка', 'web: 100', 'Курс недоступен', 'Итого: +7,00 ₽'):
            self.assertIn(value, text)
        self.assertNotIn('СТАРАЯ ОШИБКА', text)
        self.assertNotIn('999 999', text)
        self.assertLessEqual(len(text), 4096)

    def test_partial_and_unavailable(self):
        self.data.current_week.loc[0, 'revenue_status'] = 'partial'
        self.data.daily_metrics.loc[1, 'avg_payment_status'] = 'unavailable'
        self.assertIn('Выручка: 100,00 ₽* (н/д)', format_report(self.data))
        self.assertIn('Средний платёж: Нет данных', format_report(self.data))

    def test_alert(self):
        alert = AlertResult(self.data.periods.target, 'channel_cancellations_rise', 'web', 100, 10, 2, 25, 28, 'anomaly')
        self.data.alert_results = [alert]
        self.assertIn('Рост отмен по каналу (web)', format_report(self.data))
        self.assertIn('Отклонение от медианы: +90', format_alert(alert))
        self.assertIn('Что проверить:', format_alert(alert))

    def test_not_evaluated(self):
        alert = AlertResult(self.data.periods.target, 'revenue_drop', None, None, 10, 2, 5, 28, 'not_evaluated')
        self.data.alert_results = [alert]
        self.assertIn('Не выполнено проверок: 1', format_report(self.data))
        with self.assertRaises(ValueError):
            format_alert(alert)

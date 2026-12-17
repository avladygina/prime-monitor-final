"""Недельное разложение изменения выручки методом цепных подстановок."""

from datetime import timedelta
from decimal import Decimal
from fractions import Fraction
from math import prod

import pandas as pd
from matplotlib import pyplot as plt
from matplotlib.axes import Axes


REQUIRED_METRICS = ("active_subscriptions", "successful_payments", "avg_payment", "revenue")
EFFECTS = (
    "active_subscriptions_effect",
    "payments_per_subscription_effect",
    "avg_payment_effect",
)


def calculate_factors(
    previous_week: pd.DataFrame,
    current_week: pd.DataFrame,
) -> pd.DataFrame:
    """Сравнить две смежные недели; денежные результаты — Decimal в рублях."""
    required = {"period_start", "period_end", *REQUIRED_METRICS,
                *(f"{metric}_status" for metric in REQUIRED_METRICS)}
    for week in (previous_week, current_week):
        if len(week) != 1 or not required.issubset(week.columns):
            raise ValueError("Ожидается одна строка недельных метрик")
    old, new = previous_week.iloc[0], current_week.iloc[0]
    if (old.period_end - old.period_start != timedelta(days=7)
            or new.period_end - new.period_start != timedelta(days=7)
            or old.period_end != new.period_start):
        raise ValueError("Ожидаются две смежные недели по семь суток")

    result = {
        "period_start": new.period_start,
        "period_end": new.period_end,
        "revenue_previous": old.revenue if old.revenue_status == "ok" else None,
        "revenue_current": new.revenue if new.revenue_status == "ok" else None,
        "revenue_delta": None,
        **dict.fromkeys(EFFECTS),
        "status": "unavailable",
        "reason": None,
    }
    # Нулевые знаменатели объясняем отдельно: avg_payment при нуле платежей отсутствует.
    for metric, reason in (("active_subscriptions", "Отсутствуют активные подписки"),
                           ("successful_payments", "Отсутствуют успешные платежи")):
        if any(row[f"{metric}_status"] == "ok" and pd.notna(row[metric])
               and row[metric] == 0 for row in (old, new)):
            result["reason"] = reason
            return pd.DataFrame([result])
    if any(row[f"{metric}_status"] == "partial"
           for row in (old, new) for metric in REQUIRED_METRICS):
        result["reason"] = "Недостаточное качество данных"
        return pd.DataFrame([result])
    if any(row[f"{metric}_status"] != "ok" or pd.isna(row[metric])
           for row in (old, new) for metric in REQUIRED_METRICS):
        result["reason"] = "Отсутствуют необходимые метрики"
        return pd.DataFrame([result])

    factors = []
    revenues = []
    for row in (old, new):
        active, payments, revenue = (Fraction(str(row[name])) for name in
                                     ("active_subscriptions", "successful_payments", "revenue"))
        if active <= 0 or payments <= 0 or revenue < 0:
            result["reason"] = "Некорректные значения метрик"
            return pd.DataFrame([result])
        if active.denominator != 1 or payments.denominator != 1 or (revenue * 100).denominator != 1:
            raise ValueError("Некорректные единицы недельных метрик")
        if abs(Fraction(str(row.avg_payment)) * payments - revenue) > Fraction(1, 100):
            raise ValueError("Средний платёж не согласуется с выручкой")
        factors.append([active, payments / active, revenue / payments])
        revenues.append(revenue)

    cur = factors[0].copy()
    contributions = []
    for i in range(len(EFFECTS)):
        before = prod(cur)
        cur[i] = factors[1][i]
        contributions.append(prod(cur) - before)
    delta = revenues[1] - revenues[0]
    if sum(contributions) != delta:
        raise ArithmeticError("Сумма вкладов не равна изменению выручки")

    # Округляем только итоговые вклады; остаток копейки относим к
    # фактору с наибольшей абсолютной ошибкой в нужном направлении.
    exact = [value * 100 for value in contributions]
    cents = [round(value) for value in exact]
    residual = int(delta * 100) - sum(cents)
    if residual:
        i = max(range(len(cents)), key=lambda i: residual * (exact[i] - cents[i]))
        cents[i] += residual
    result.update({name: Decimal(value).scaleb(-2) for name, value in zip(EFFECTS, cents)})
    result.update(revenue_previous=Decimal(int(revenues[0] * 100)).scaleb(-2),
                  revenue_current=Decimal(int(revenues[1] * 100)).scaleb(-2),
                  revenue_delta=Decimal(int(delta * 100)).scaleb(-2), status="ok")
    return pd.DataFrame([result])


def waterfall(factors: pd.DataFrame) -> Axes:
    """Построить каскад по готовым вкладам, без повторного разложения."""
    if len(factors) != 1 or factors.iloc[0]["status"] != "ok":
        raise ValueError("Нет достоверного факторного разложения")
    row = factors.iloc[0]
    deltas = pd.Series([float(row[name]) / 1000 for name in EFFECTS],
                       index=["Активные\nподписки", "Платежей\nна подписку", "Средний\nплатёж"])
    before = deltas.cumsum() - deltas
    colors = ["#C1272D" if value < 0 else "#2A9D8F" for value in deltas]
    _, ax = plt.subplots(figsize=(9, 4.6), layout="constrained")
    bars = ax.bar(deltas.index, deltas, bottom=before, color=colors)
    total = ax.bar("Итого", float(row.revenue_delta) / 1000, color="#6B7280")
    for group in (bars, total):
        ax.bar_label(group, labels=[f"{bar.get_height():+,.3f}".replace(",", " ")
                                   for bar in group], padding=3)
    ax.axhline(0, color="#111827", linewidth=0.8)
    ax.set_title("Изменение недельной выручки")
    previous_start = row.period_start - timedelta(days=7)
    previous_end = row.period_start - timedelta(days=1)
    current_end = row.period_end - timedelta(days=1)
    ax.set_xlabel(f"{row.period_start:%d.%m.%Y}–{current_end:%d.%m.%Y} против "
                  f"{previous_start:%d.%m.%Y}–{previous_end:%d.%m.%Y}\n"
                  "Порядок подстановок: активные подписки → платежи на подписку → средний платёж")
    ax.set_ylabel("тыс. ₽")
    ax.margins(y=0.2)
    return ax
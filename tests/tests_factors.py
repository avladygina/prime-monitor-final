from datetime import date, timedelta
from decimal import Decimal
from random import Random

import matplotlib
matplotlib.use("Agg")
from matplotlib import pyplot as plt
import pandas as pd
import pytest

from prime.factors import calculate_factors, waterfall


START = date(2026, 5, 27)
EFFECTS = ("active_subscriptions_effect", "payments_per_subscription_effect", "avg_payment_effect")


def week(start, active=100, payments=200, revenue="55000"):
    revenue = Decimal(revenue)
    row = dict(period_start=start, period_end=start + timedelta(days=7),
               active_subscriptions=active, successful_payments=payments,
               revenue=revenue, avg_payment=revenue / payments if payments else None)
    for metric in ("active_subscriptions", "successful_payments", "revenue", "avg_payment"):
        row[f"{metric}_status"] = "ok" if row[metric] is not None else "unavailable"
    return pd.DataFrame([row])


@pytest.mark.parametrize("revenue, expected", [("65000", "10000"), ("45000", "-10000"), ("55000", "0")])
def test_revenue_change(revenue, expected):
    row = calculate_factors(week(START), week(START + timedelta(days=7), revenue=revenue)).iloc[0]
    assert row.status == "ok"
    assert row.reason is None
    assert row.revenue_delta == Decimal(expected)
    assert [row[name] for name in EFFECTS] == [0, 0, Decimal(expected)]


def test_opposing_effects():
    row = calculate_factors(week(START), week(START + timedelta(days=7), 200, 300, "90000")).iloc[0]
    assert [row[name] for name in EFFECTS] == [55000, -27500, 7500]
    assert row.revenue_delta == 35000


def test_rounding_balance():
    rng = Random(42)
    for _ in range(250):
        weeks = [week(START + timedelta(days=7*i), rng.randint(1, 1000),
                      rng.randint(1, 1000), str(Decimal(rng.randint(1, 1000000)).scaleb(-2)))
                 for i in range(2)]
        row = calculate_factors(*weeks).iloc[0]
        assert row.status == "ok"
        assert sum(row[name] for name in EFFECTS) == row.revenue_delta
        assert all(row[name].as_tuple().exponent == -2 for name in EFFECTS)


@pytest.mark.parametrize("column,value,reason", [
    ("revenue_status", "partial", "Недостаточное качество данных"),
    ("revenue_status", "unavailable", "Отсутствуют необходимые метрики"),
    ("revenue", None, "Отсутствуют необходимые метрики"),
    ("active_subscriptions", 0, "Отсутствуют активные подписки"),
])
def test_unavailable(column, value, reason):
    current = week(START + timedelta(days=7))
    current.loc[0, column] = value
    row = calculate_factors(week(START), current).iloc[0]
    assert row.status == "unavailable"
    assert row.reason == reason
    assert all(pd.isna(row[name]) for name in (*EFFECTS, "revenue_delta"))


def test_zero_payments():
    row = calculate_factors(week(START), week(START + timedelta(days=7), payments=0, revenue="0")).iloc[0]
    assert row.status == "unavailable"
    assert row.reason == "Отсутствуют успешные платежи"


@pytest.mark.parametrize("offset,length", [(8, 7), (6, 7), (7, 6), (7, 8)])
def test_invalid_period(offset, length):
    current = week(START + timedelta(days=offset))
    current.loc[0, "period_end"] = START + timedelta(days=offset + length)
    with pytest.raises(ValueError, match="смежные недели"):
        calculate_factors(week(START), current)


def test_waterfall():
    result = calculate_factors(week(START), week(START + timedelta(days=7), revenue="65000"))
    ax = waterfall(result)
    try:
        assert len(ax.patches) == 4
        assert ax.patches[-1].get_height() == 10
        assert "03.06.2026–09.06.2026 против 27.05.2026–02.06.2026" in ax.get_xlabel()
        assert "Порядок подстановок: активные подписки → платежи на подписку → средний платёж" in ax.get_xlabel()
        ax.figure.canvas.draw()
    finally:
        plt.close(ax.figure)


def test_waterfall_unavailable():
    result = calculate_factors(week(START), week(START + timedelta(days=7), active=0))
    with pytest.raises(ValueError, match="Нет достоверного"):
        waterfall(result)
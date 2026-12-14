"""Regression: automatic price discharge thresholds must not cross midnight."""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from custom_components.omnibattery.const import PREDICTIVE_MODE_DYNAMIC_PRICING
from custom_components.omnibattery.pricing import PriceSlot
from custom_components.omnibattery.pricing.engine import PricingManager

DAY = datetime(2026, 1, 10)
NOW = DAY + timedelta(hours=20)
TOMORROW = DAY + timedelta(days=1)
END = DAY + timedelta(days=2)
STEP = timedelta(minutes=15)

def manager(monkeypatch, missing=None, **settings):
    slots = [
        PriceSlot(DAY + i * STEP, DAY + (i + 1) * STEP,
                  0.36 if i < 96 else 0.28 if i < 120 else 0.34)
        for i in range(192) if i != missing
    ]
    ctrl = SimpleNamespace(
        predictive_charging_mode=PREDICTIVE_MODE_DYNAMIC_PRICING,
        dp_price_discharge_control=True,
        _dp_daily_avg_price=0.36,
        **settings,
    )
    mgr = PricingManager(SimpleNamespace(), ctrl)
    monkeypatch.setattr(mgr, "price_slots_between", lambda start, end: [
        slot for slot in slots if slot.end > start and slot.start < end
    ])
    return mgr

def test_local_day_average(monkeypatch):
    mgr = manager(monkeypatch)
    thresholds = mgr._dp_planning_discharge_thresholds(NOW, END)
    assert thresholds[DAY.date()] == pytest.approx(0.36)
    assert thresholds[TOMORROW.date()] == pytest.approx(0.325)
    assert mgr._dp_price_discharge_threshold() == pytest.approx(0.36)
    assert 0.34 > thresholds[TOMORROW.date()]
    assert 0.34 <= thresholds[DAY.date()]

@pytest.mark.parametrize("missing", [96, 123, 191])
def test_incomplete_future_day_does_not_inherit_today(monkeypatch, missing):
    mgr = manager(monkeypatch, missing=missing)
    assert mgr._dp_planning_discharge_thresholds(NOW, END) == {DAY.date(): 0.36}

@pytest.mark.parametrize("setting", ["discharge_price_threshold", "max_price_threshold"])
def test_explicit_threshold_remains_fixed(monkeypatch, setting):
    mgr = manager(monkeypatch, **{setting: 0.33})
    assert mgr._dp_planning_discharge_thresholds(NOW, END) == {
        DAY.date(): 0.33, TOMORROW.date(): 0.33,
    }

def test_disabled_and_same_day(monkeypatch):
    mgr = manager(monkeypatch)
    assert mgr._dp_planning_discharge_thresholds(NOW, TOMORROW) == {DAY.date(): 0.36}
    mgr._controller.dp_price_discharge_control = False
    assert mgr._dp_planning_discharge_thresholds(NOW, END) == {}

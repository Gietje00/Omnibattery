"""Use the real HA template engine with a local, read-only Nord Pool service."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import yaml
from homeassistant.components.template import DATA_COORDINATORS
from homeassistant.core import SupportsResponse
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.json import json_bytes
from homeassistant.helpers.template import Template
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry
from custom_components.omnibattery.tools.checks import validate_day

ZONE = ZoneInfo("Europe/Amsterdam")
PACKAGE = Path(__file__).parents[1] / "examples" / "omnibattery_nordpool_nl.yaml"


def market_day(date):
    midnight = datetime.fromisoformat(str(date)).replace(tzinfo=ZONE)
    ts = midnight.astimezone(timezone.utc)
    end = (midnight + timedelta(days=1)).astimezone(timezone.utc)
    rows = []
    while ts < end:
        following = ts + timedelta(minutes=15)
        rows.append({"start": ts.isoformat(), "end": following.isoformat(), "price": -12.34})
        ts = following
    return rows


@pytest.mark.parametrize("date,count", [("2027-01-03", 96), ("2027-03-28", 92), ("2027-10-31", 100)])
async def test_nl_template(hass, freezer, date, count):
    freezer.move_to(date + " 15:10:00+00:00")
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    entry = MockConfigEntry(domain="nordpool", data={})
    entry.add_to_hass(hass)
    source = "nord_pool_nl_huidige_prijs"
    er.async_get(hass).async_get_or_create("sensor", "nordpool", source, suggested_object_id=source, config_entry=entry)
    hass.states.async_set(f"sensor.{source}", "-0.01234", {"unit_of_measurement": "EUR/kWh"})
    requests = []
    rows = market_day(date)
    tomorrow = (datetime.fromisoformat(date) + timedelta(days=1)).date().isoformat()
    future = market_day(tomorrow)

    async def prices(call):
        requests.append(call.data["date"])
        assert call.data["areas"] == ["NL"]
        assert call.data["currency"] == "EUR"
        assert call.data["config_entry"] == entry.entry_id
        return {"NL": rows if str(call.data["date"]) == date else future}

    hass.services.async_register("nordpool", "get_prices_for_date", prices, supports_response=SupportsResponse.ONLY)
    config = yaml.safe_load(PACKAGE.read_text(encoding="utf-8"))
    assert await async_setup_component(hass, "template", config)
    await hass.async_block_till_done()

    async def refresh():
        hass.bus.async_fire("event_template_reloaded")
        await hass.async_block_till_done()
        return hass.states.get("sensor.omnibattery_nord_pool_nl")

    state = await refresh()
    assert list(map(str, requests[-2:])) == [date, tomorrow]
    assert state.state == "-0.01234"
    assert len(state.attributes["raw_today"]) == count
    assert state.attributes["raw_today"][0]["value"] == -0.01234
    assert len(state.attributes["raw_tomorrow"]) == 96
    assert state.attributes["tomorrow_valid"] is True
    assert len(json_bytes(dict(state.attributes))) <= 16384
    hourly_id = "sensor.omnibattery_nl_uurprijs_incl_btw"
    hourly = hass.states.get(hourly_id)
    assert float(hourly.state) == round(-0.01234 * 1.21, 6)
    assert len(json_bytes(dict(hourly.attributes))) <= 16384
    assert len(hourly.attributes["raw_today"]) == count
    assert len(hourly.attributes["raw_tomorrow"]) == 96
    assert [r["start"] for r in hourly.attributes["raw_today"]] == [r["start"] for r in state.attributes["raw_today"]]
    for row, price in zip(rows, [-50, 0, 100, 150]):
        row["price"] = price
    await refresh()
    hourly_rows = hass.states.get(hourly_id).attributes["raw_today"]
    assert [r["value"] for r in hourly_rows[:4]] == [0.0605] * 4
    assert hourly_rows[4]["value"] == round(-0.01234 * 1.21, 6)
    # Test the two downstream tariff templates without creating a real contract.
    entity_id = "input_text.omni_tools_price_source"
    hass.states.async_set(entity_id, state.entity_id)
    path = PACKAGE.parents[1] / "custom_components/omnibattery/tools/bundled/omnibattery_tarieven.yaml"
    for spec in yaml.safe_load(path.read_text(encoding="utf-8"))["template"][0]["sensor"]:
        attrs = {k: Template(t, hass).async_render() for k, t in spec["attributes"].items()}
        assert validate_day(attrs["raw_today"], datetime.fromisoformat(date).date(), ZONE)["complete"]
        assert validate_day(attrs["raw_tomorrow"], datetime.fromisoformat(tomorrow).date(), ZONE)["complete"]
        assert len(json_bytes(attrs)) + 160 <= 16384
    future.clear()
    state = await refresh()
    assert state.attributes["tomorrow_valid"] is False
    assert state.attributes["raw_tomorrow"] == []
    assert state.state == "-0.01234"
    assert hass.states.get(hourly_id).attributes["raw_tomorrow"] == []
    original = rows[2]
    for bad in [rows[1], {**original, "price": None}, {**original, "price": "nan"}]:
        rows[2] = bad
        assert (await refresh()).state == "unavailable"
        assert hass.states.get(hourly_id).state == "unavailable"
    rows.pop(2)
    assert (await refresh()).state == "unavailable"
    rows.insert(2, original)
    freezer.move_to(date + " 07:10:00+00:00")
    requests.clear()
    state = await refresh()
    assert list(map(str, requests)) == [date]
    assert state.state == "-0.01234"
    assert state.attributes["raw_tomorrow"] == []
    hass.states.async_set(f"sensor.{source}", "0.5", {"unit_of_measurement": "SEK/kWh"})
    assert (await refresh()).state == "unavailable"
    for coordinator in hass.data[DATA_COORDINATORS]:
        await coordinator.async_shutdown()

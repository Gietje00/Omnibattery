"""Simulate the four real coordinator paths. No hardware connections."""

import asyncio
from datetime import timedelta
from unittest.mock import call

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from custom_components.omnibattery.fleet_control import PENDING, FleetControl
from tests.test_rs485_switch import _switch


def setup_group():
    units = [_switch()[1] for _ in range(4)]
    entry = units[0]._config_entry
    entry.data["batteries"] = []
    for i, c in enumerate(units):
        c._config_entry = entry
        c.name = f"Unit {i + 1}"
        c.host = f"192.0.2.{i + 1}"
        c.driver.switch_definitions = [
            {"key": "rs485_control_mode", "command_on": 0x55AA, "command_off": 0x55BB}
        ]
        c.data["battery_soc"] = 60
        c._last_update_times = {
            ("battery_soc",): dt_util.utcnow(),
            ("rs485_control_mode",): dt_util.utcnow(),
        }
        c._last_refresh_duration_s = 0
        c.driver.owns = False
        entry.data["batteries"].append(
            {
                "name": c.name,
                "host": c.host,
                "port": 502,
                "slave_id": 1,
                "rs485_user_disabled": True,
            }
        )

        async def change(enabled, unit=c):
            if enabled:
                assert all(x.rs485_user_disabled for x in units)
                assert all(b["rs485_user_disabled"] for b in entry.data["batteries"])
            unit.driver.owns = enabled
            unit.data["rs485_control_mode"] = 0x55AA if enabled else 0x55BB
            unit._last_update_times[("rs485_control_mode",)] = dt_util.utcnow()
            return True

        c.driver.set_rs485_control.side_effect = change
        c.driver.get_rs485_control.side_effect = lambda unit=c: unit.driver.owns
    group = FleetControl(entry, units)
    group.hass = None
    return group, units


async def test_boot_no_write_then_consent_and_full_release():
    sw, units = setup_group()
    assert sw.supported(sw.entry, units)
    assert sw.is_on is False
    await sw.async_turn_off()
    for c in units:
        c.driver.set_rs485_control.assert_not_awaited()
    await sw.async_turn_on()
    assert sw.is_on is True and sw.extra_state_attributes["confirmed"] == 4
    assert all(not b["rs485_user_disabled"] for b in sw.entry.data["batteries"])
    await sw.async_turn_on()
    await sw.async_toggle()
    assert sw.is_on is False and all(c.rs485_user_disabled for c in units)
    for c in units:
        assert c.driver.set_rs485_control.await_args_list == [call(True), call(False)]
        c.driver.standby.assert_awaited_once()
        c.driver.apply_config.assert_awaited_once()
    assert not any(b.get(PENDING) for b in sw.entry.data["batteries"])


@pytest.mark.parametrize(
    "reason",
    [
        "pending",
        "lost",
        "unreachable",
        "meter",
        "backup",
        "soc",
        "old",
        "missing",
        "extern",
    ],
)
async def test_preflight_has_no_side_effects(reason):
    sw, units = setup_group()
    u = units[-1]
    if reason == "pending":
        u._release_pending = True
    if reason == "lost":
        u._is_connected = False
    if reason == "unreachable":
        u.driver.connect.return_value = False
    if reason == "meter":
        u.states.clear()
    if reason == "backup":
        u.driver.on_backup_power.return_value = True
    if reason == "soc":
        u.data["battery_soc"] = float("nan")
    if reason == "old":
        u._last_update_times[("battery_soc",)] -= timedelta(seconds=150)
    if reason == "missing":
        sw.entry.data["batteries"].pop()
    if reason == "extern":
        u.driver.owns = True
    with pytest.raises(HomeAssistantError):
        await sw.async_turn_on()
    for c in units:
        c.driver.set_rs485_control.assert_not_awaited()
        assert c.rs485_user_disabled


@pytest.mark.parametrize("bad", ["readback", "timeout", "cancel", "limits", "storage"])
async def test_rollback_of_incomplete_takeover(bad):
    sw, units = setup_group()
    d = units[2].driver
    if bad == "readback":
        d.get_rs485_control.side_effect = [False, False, False, False]
    if bad == "timeout":
        d.standby.side_effect = TimeoutError
    if bad == "cancel":
        d.apply_config.side_effect = asyncio.CancelledError
    if bad == "limits":
        d.apply_config.return_value = False
    if bad == "storage":
        update = units[0].hass.config_entries.async_update_entry.side_effect

        def persist(entry, *, data):
            if any(not b["rs485_user_disabled"] for b in data["batteries"]):
                raise RuntimeError
            update(entry, data=data)

        units[0].hass.config_entries.async_update_entry.side_effect = persist
    with pytest.raises((HomeAssistantError, asyncio.CancelledError)):
        await sw.async_turn_on()
    assert all(c.rs485_user_disabled and not c.driver.owns for c in units)
    assert sw.is_on is False
    assert all(
        b["rs485_user_disabled"] and not b.get(PENDING)
        for b in sw.entry.data["batteries"]
    )


async def test_unconfirmed_off_resumes_monitoring_no_reenable_and_retry():
    sw, units = setup_group()
    await sw.async_turn_on()
    bad = units[1]
    bad._is_connected = False
    assert sw.is_on is None
    original = bad.driver.set_rs485_control.side_effect
    bad.driver.set_rs485_control.side_effect = TimeoutError()
    with pytest.raises(HomeAssistantError, match="Unit 2"):
        await sw.async_toggle()
    assert all(c.rs485_user_disabled for c in units)
    assert sw.is_on is None and sw.extra_state_attributes["can_release"]
    assert sw.entry.data["batteries"][1][PENDING]
    bad._release_pending = False
    restored = FleetControl(sw.entry, units)
    restored.hass = None
    assert restored.requested and restored.is_on is None
    bad.driver.set_rs485_control.side_effect = original
    await restored.async_turn_off()
    assert restored.is_on is False
    assert not any(c.driver.owns or c._release_pending for c in units)


async def test_parallel_stop_wins():
    sw, units = setup_group()
    signal, go = asyncio.Event(), asyncio.Event()

    async def wait():
        signal.set()
        await go.wait()
        return True

    units[0].driver.standby.side_effect = wait
    turn_on = asyncio.create_task(sw.async_turn_on())
    await asyncio.wait_for(signal.wait(), 3)
    off = asyncio.create_task(sw.async_turn_off())
    await asyncio.sleep(0)
    go.set()
    with pytest.raises(HomeAssistantError):
        await turn_on
    await off
    assert all(c.rs485_user_disabled and not c.driver.owns for c in units)

"""Exercise the actual switch and coordinator against a recording battery."""
import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from custom_components.omnibattery.infra.coordinator import MarstekVenusDataUpdateCoordinator
from custom_components.omnibattery.switch import MarstekVenusSwitch


def _state(value, unit, age=0):
    return SimpleNamespace(
        state=str(value), attributes={"unit_of_measurement": unit},
        last_reported=dt_util.utcnow() - timedelta(seconds=age)
    )


def _switch(*, disabled=True, mode=0x55BB):
    c = MarstekVenusDataUpdateCoordinator.__new__(MarstekVenusDataUpdateCoordinator)
    c.name = "BAT1"
    c.host, c.port, c.slave_id = "192.0.2.1", 502, 1
    c._is_shutting_down = c.reload_entry_when_reachable = c._release_pending = False
    c.lock, c.rs485_transition_lock = asyncio.Lock(), asyncio.Lock()
    c.rs485_user_disabled = disabled
    c._effective_max_charge_power, c._effective_max_discharge_power = 800, 700
    c.min_soc, c.max_soc = 15, 95
    c._is_connected = True
    c._consecutive_failures = 0
    c._sync_driver_definitions = None
    c.phase, c.consumption_sensor = "l1", "sensor.grid"
    c.data = {"rs485_control_mode": mode}
    c.async_request_refresh = AsyncMock()
    states = {"sensor.grid": _state(400, "W"), "sensor.l1": _state(2, "A")}
    c.hass = SimpleNamespace(states=SimpleNamespace(get=states.get), config_entries=Mock())
    c.states = states
    c._config_entry = SimpleNamespace(data={
        "three_phase_enabled": True, "phase_1_current_sensor": "sensor.l1", "phase_1_fuse_size": 25,
        "batteries": [
            {"host": c.host, "port": 502, "slave_id": 1, "rs485_user_disabled": disabled},
            {"host": c.host, "port": 502, "slave_id": 2, "rs485_user_disabled": True},
        ],
    })
    def save(entry, *, data):
        entry.data = data
    c.hass.config_entries.async_update_entry.side_effect = save
    d = c.driver = Mock()
    d.capabilities = SimpleNamespace(has_rs485_control=True, push_telemetry=False)
    d.connect = AsyncMock(return_value=True)
    d.read_telemetry = AsyncMock(return_value={"battery_soc": 50})
    d.on_backup_power.return_value = False
    for name in ("write_control", "apply_setpoint", "set_charge_cutoff", "apply_operating_mode",
                 "apply_config", "standby", "get_rs485_control", "set_rs485_control"):
        setattr(d, name, AsyncMock(return_value=True))
    sw = MarstekVenusSwitch.__new__(MarstekVenusSwitch)
    sw.coordinator = c
    sw.hass = None
    sw.definition = {"key": "rs485_control_mode"}
    sw._command_on, sw._command_off = 0x55AA, 0x55BB
    return sw, c


def _persisted(c):
    return [b["rs485_user_disabled"] for b in c._config_entry.data["batteries"]]


async def test_passive_reconnect_poll_setpoints_settings_shutdown_and_repeated_off_do_not_write():
    sw, c = _switch(mode=0x55AA)
    assert sw.is_on is False
    assert sw.extra_state_attributes["external_control_register"] is True
    assert await c.async_reconnect_fresh()
    await sw.async_turn_off()
    assert not await c.write_control("force_mode", 1)
    assert not await c.write_control("max_charge_power", 100)
    for watts in (0, 500, -500):
        assert not (await c.apply_power(watts)).ok
    assert not await c.set_rs485_control(True)
    assert not await c.set_rs485_control(False)
    assert not await c.apply_config(max_soc_pct=90, min_soc_pct=20, max_charge_power_w=800, max_discharge_power_w=800)
    assert not await c.set_charge_cutoff(100)
    assert not (await c.apply_operating_mode("manual")).ok
    assert not await c.standby()
    for name in ("write_control", "apply_setpoint", "set_charge_cutoff", "apply_operating_mode",
                 "apply_config", "standby", "set_rs485_control"):
        getattr(c.driver, name).assert_not_awaited()
    assert _persisted(c) == [True, True]


async def test_rs485_turn_on_from_off_reconnects_and_verifies_before_persisting():
    sw, c = _switch()
    async def verify():
        assert _persisted(c) == [True, True] and c.rs485_user_disabled
        return True
    c.driver.get_rs485_control.side_effect = verify
    await sw.async_turn_on()
    c.driver.connect.assert_awaited_once()
    c.driver.set_rs485_control.assert_awaited_once_with(True)
    c.driver.get_rs485_control.assert_awaited_once()
    c.driver.apply_config.assert_awaited_once_with(
        max_soc_pct=95, min_soc_pct=15, max_charge_power_w=800, max_discharge_power_w=700
    )
    c.async_request_refresh.assert_awaited_once()
    assert not c.rs485_user_disabled and _persisted(c) == [False, True]


async def test_rs485_turn_on_when_already_on_does_not_reconnect():
    sw, c = _switch(disabled=False, mode=0x55AA)
    await sw.async_turn_on()
    c.driver.connect.assert_not_awaited()
    c.driver.set_rs485_control.assert_not_awaited()
    c.driver.get_rs485_control.assert_awaited_once()


@pytest.mark.parametrize("failure", ["connect", "ack", "verify", "config", "idle", "storage", "cancel"])
async def test_rs485_failed_enable_does_not_grant_control_on_reconnect(failure):
    sw, c = _switch()
    d = c.driver
    d.connect.return_value = failure != "connect"
    d.set_rs485_control.side_effect = [failure != "ack", True]
    d.get_rs485_control.side_effect = [False] if failure == "ack" else [failure != "verify", False]
    d.apply_config.return_value = failure != "config"
    d.standby.return_value = failure != "idle"
    if failure == "storage":
        c.hass.config_entries.async_update_entry.side_effect = RuntimeError()
    if failure == "cancel":
        d.apply_config.side_effect = asyncio.CancelledError
    with pytest.raises((HomeAssistantError, RuntimeError, asyncio.CancelledError)):
        await sw.async_turn_on()
    assert c.rs485_user_disabled and _persisted(c) == [True, True]
    d.connect.return_value = True
    assert await c.async_reconnect_fresh()
    assert d.set_rs485_control.await_args_list == ([] if failure == "connect" else [call(True), call(False)])
    c.async_request_refresh.assert_not_awaited()


@pytest.mark.parametrize("sensor,value", [
    ("sensor.grid", None), ("sensor.grid", _state("nan", "W")), ("sensor.grid", _state(0, "W", 120)),
    ("sensor.l1", _state(2, "W")), ("sensor.l1", _state(2, "A", 120)), ("sensor.l1", _state(-25, "A")),
])
async def test_missing_stale_or_unsafe_meter_prevents_takeover(sensor, value):
    sw, c = _switch()
    c.states[sensor] = value
    with pytest.raises(HomeAssistantError):
        await sw.async_turn_on()
    c.driver.set_rs485_control.assert_not_awaited()


async def test_rs485_turn_off_writes_semantic_command_and_verifies_register():
    sw, c = _switch(disabled=False, mode=0x55AA)
    c.driver.get_rs485_control.return_value = False
    await sw.async_turn_off()
    assert _persisted(c) == [True, True] and sw.is_on is False
    c.driver.set_rs485_control.assert_awaited_once_with(False)
    c.driver.get_rs485_control.assert_awaited_once()
    c.async_request_refresh.assert_awaited_once()


async def test_rs485_turn_off_fails_when_readback_is_not_disabled_and_can_retry():
    sw, c = _switch(disabled=False, mode=0x55AA)
    with pytest.raises(HomeAssistantError, match="verified as disabled"):
        await sw.async_turn_off()
    assert c.rs485_user_disabled and sw.is_on is None and _persisted(c) == [True, True]
    c.async_request_refresh.assert_not_awaited()
    c.driver.get_rs485_control.return_value = False
    await sw.async_turn_off()
    assert sw.is_on is False


async def test_racing_off_prevents_further_writes():
    sw, c = _switch()
    c.driver.get_rs485_control.side_effect = [True, False]
    await asyncio.gather(sw.async_turn_on(), sw.async_turn_off())
    assert _persisted(c) == [True, True]
    assert not (await c.apply_power(-500)).ok
    assert c.driver.set_rs485_control.await_args_list == [call(True), call(False)]


async def test_four_monitoring_devices_setup_restart_and_unload(monkeypatch):
    """Run the actual per-link setup and shutdown paths twice with fake hardware."""
    import custom_components.omnibattery as integration
    from custom_components.omnibattery import (backup_discharge_store, config_backup,
                                              synthetic_energy_backup)
    from custom_components.omnibattery.const import DOMAIN

    configs = [{
        "name": f"Battery {i}", "host": f"192.0.2.{i}", "port": 502,
        "brand": "marstek", "battery_version": "v3", "rs485_user_disabled": True,
        "max_charge_power": 800, "max_discharge_power": 800, "max_soc": 95, "min_soc": 15,
        "battery_phase": phase,
    } for i, phase in enumerate(["l1", "l1", "l2", "l3"], 1)]
    entry = SimpleNamespace(entry_id="test", data={"batteries": configs, "consumption_sensor": "sensor.p1"})
    hass = SimpleNamespace(data={}, config_entries=Mock())
    hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
    hass.config_entries.async_entries.return_value = [entry, SimpleNamespace(entry_id="other")]
    monkeypatch.setattr(integration, "_async_register_services", Mock())
    monkeypatch.setattr(integration, "_async_register_frontend_panel", AsyncMock())
    monkeypatch.setattr(config_backup, "async_save_config_backup", AsyncMock())
    monkeypatch.setattr(synthetic_energy_backup, "async_get_backup", AsyncMock())
    monkeypatch.setattr(backup_discharge_store, "async_get_backup_discharge_store", AsyncMock())
    monkeypatch.setattr(integration.asyncio, "sleep", AsyncMock())

    def device(_hass, config, **kwargs):
        return SimpleNamespace(
            name=config["name"], _is_connected=True,
            configured_max_charge_power=800, configured_max_discharge_power=800,
            effective_max_charge_power=800, effective_max_discharge_power=800,
            capabilities=SimpleNamespace(has_rs485_control=True), connect=AsyncMock(return_value=True),
            set_rs485_control=AsyncMock(), apply_config=AsyncMock(), standby=AsyncMock(),
            async_request_refresh=AsyncMock(), set_shutting_down=Mock(), disconnect=AsyncMock(),
            driver=SimpleNamespace(on_backup_power=Mock(return_value=False)), data={"battery_soc": 40},
        )

    class AllBatteriesReady(Exception):
        pass
    monkeypatch.setattr(integration, "MarstekVenusDataUpdateCoordinator", device)
    monkeypatch.setattr(integration, "ChargeDischargeController", Mock(side_effect=AllBatteriesReady))
    for _ in range(2):
        opened = []
        with pytest.raises(AllBatteriesReady):
            await integration._async_setup_entry(hass, entry, opened)
        assert len(opened) == 4
        hass.data[DOMAIN][entry.entry_id] = {"coordinators": opened}
        assert await integration.async_unload_entry(hass, entry)
        for device_mock in opened:
            assert device_mock.rs485_user_disabled
            device_mock.async_request_refresh.assert_awaited_once()
            device_mock.set_rs485_control.assert_not_awaited()
            device_mock.apply_config.assert_not_awaited()
            device_mock.standby.assert_not_awaited()
            device_mock.disconnect.assert_awaited_once()

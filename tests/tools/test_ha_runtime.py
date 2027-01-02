"""Runtime smoke tests against real Home Assistant Core, not Entity stubs."""

import asyncio
import importlib
import logging
import tempfile
import unittest
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.components.button import ButtonEntity
from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.components.sensor import SensorEntity

from custom_components.omnibattery.tools import DOMAIN, VERSION
from custom_components.omnibattery.tools import button, binary_sensor, sensor
from custom_components.omnibattery.tools.device import management_device_info
from custom_components.omnibattery.tools.management import ACTIONS
from custom_components.omnibattery.tools.live_power import (
    AC_IN,
    AC_OUT,
    CELL,
    CHARGE,
    DISCHARGE,
    PACK,
    PV_SOURCE,
    SOC,
    STATUS,
)
from custom_components.omnibattery.tools.live_sensors import LiveSensor
from custom_components.omnibattery.tools.queue import ActionQueue
from custom_components.omnibattery.tools.status_entities import (
    StatusSensor,
    STATUS_KEYS,
)


def info_field(info, key):
    # 2026.10 DeviceInfo is a TypedDict. 2026.11 uses a data class.
    return info[key] if isinstance(info, dict) else getattr(info, key)


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_runtime_imports(self):
        self.assertGreaterEqual(
            tuple(map(int, version("homeassistant").split(".")[:2])), (2026, 10)
        )
        for module in (
            "button",
            "binary_sensor",
            "sensor",
            "status_entities",
            "coordinator",
            "bridge",
            "options",
            "outage_options",
        ):
            self.assertIsNotNone(
                importlib.import_module("custom_components.omnibattery.tools." + module)
            )
        self.assertTrue(issubclass(button.ToolsButton, ButtonEntity))
        self.assertTrue(issubclass(binary_sensor.GridOutage, BinarySensorEntity))
        self.assertTrue(issubclass(StatusSensor, SensorEntity))

    async def test_shared_metadata_is_not_an_entity_descriptor(self):
        q = ActionQueue(AsyncMock())
        b = button.ToolsButton(ACTIONS[0], q)
        outage = binary_sensor.GridOutage(SimpleNamespace(entry_id="runtime"))
        for e in (b, outage):
            self.assertIsInstance(
                e.device_info, dict if isinstance(e.device_info, dict) else DeviceInfo
            )
            self.assertEqual(
                info_field(e.device_info, "identifiers"), {(DOMAIN, "management")}
            )
            self.assertEqual(info_field(e.device_info, "sw_version"), VERSION)
        a = management_device_info()
        info_field(a, "identifiers").clear()
        self.assertEqual(
            info_field(management_device_info(), "identifiers"),
            {(DOMAIN, "management")},
        )
        self.assertEqual(outage.entity_id, "binary_sensor.omni_tools_stroomstoring")
        self.assertEqual(outage.unique_id, "omni_tools_outage_v1")

    async def test_platform_setup_submits_all_real_entities(self):
        # Real HA Core and service registration. Capture the entity-platform
        # callback boundary; no external devices, no user's DB, no hardware actions.
        with tempfile.TemporaryDirectory() as root:
            hass = HomeAssistant(root)
            hass.config_entries = SimpleNamespace(async_entries=lambda domain: [])
            entry = SimpleNamespace(
                entry_id="runtime", async_on_unload=Mock(), options={}
            )
            q = ActionQueue(AsyncMock())
            buttons, binary, sensors = [], [], []
            with patch.object(button, "get_queue", AsyncMock(return_value=q)):
                await button.async_setup_entry(hass, entry, buttons.extend)
            await binary_sensor.async_setup_entry(hass, entry, binary.extend)
            with patch.object(sensor, "get_queue", AsyncMock(return_value=q)):
                await sensor.async_setup_platform(hass, {}, sensors.extend)
                await sensor.async_setup_platform(hass, {}, sensors.extend)
            self.assertEqual(len(buttons), 16)
            self.assertEqual(len(binary), 1)
            self.assertEqual(len(sensors), 92)
            self.assertEqual(
                {e.entity_id for e in buttons},
                {"button.omni_tools_" + a.key for a in ACTIONS},
            )
            self.assertEqual(
                {e.entity_id for e in sensors if isinstance(e, StatusSensor)},
                {"sensor.omni_tools_" + key for key in STATUS_KEYS},
            )
            archive = [e for e in sensors if isinstance(e, sensor.ArchiveSensor)]
            self.assertEqual(len(archive), 88)
            self.assertEqual(
                {e.entity_id for e in archive},
                {"sensor.omni_archief_" + k for k in sensor.build_archive_sensors()},
            )
            live = []
            await sensor.async_setup_entry(hass, entry, live.extend)
            self.assertEqual(
                {e.entity_id for e in live if isinstance(e, LiveSensor)},
                {CHARGE, DISCHARGE, STATUS},
            )
            self.assertEqual(
                {e.entity_id for e in live if isinstance(e, sensor.FleetSensor)},
                {"sensor.omni_tools_accus", "sensor.omni_tools_celvermogen"},
            )
            self.assertIn("sensor.omni_tools_proefplanning", {e.entity_id for e in live})
            self.assertEqual(
                {e.entity_id for e in live if isinstance(e, sensor.MeterSensor)},
                {"sensor.omni_tools_netvermogen", "sensor.omni_tools_zonnevermogen"},
            )
            self.assertIn("sensor.omni_tools_virtuele_planning", {e.entity_id for e in live})
            self.assertEqual(len(live), 9)
            for entity in live:
                self.assertEqual(
                    info_field(entity.device_info, "identifiers"),
                    {(DOMAIN, "management")},
                )
            entities = buttons + binary + sensors + live
            self.assertEqual(len({e.entity_id for e in entities}), len(entities))
            self.assertEqual(len({e.unique_id for e in entities}), len(entities))
            self.assertTrue(hass.services.has_service(DOMAIN, "simulate_outage"))
            self.assertTrue(hass.services.has_service(DOMAIN, "backup"))
            self.assertTrue(
                (Path(root) / "omni_energy_archive" / "energy.sqlite3").is_file()
            )
            self.assertFalse(binary[0].available)
            self.assertFalse(binary[0].is_on)
            # The isolated core never started; no startup import or device action.
            await hass.async_block_till_done()

    async def test_live_sensor_updates_and_unavailable(self):
        with tempfile.TemporaryDirectory() as root:
            hass = HomeAssistant(root)
            pv = "sensor.kwh_meter_productievermogen"
            for key, value in [
                (PACK, 0),
                (SOC, 97),
                (AC_IN, 0),
                (AC_OUT, 525),
                (pv, 525),
            ]:
                hass.states.async_set(
                    key, str(value), {"unit_of_measurement": "%" if key == SOC else "W"}
                )
            live = {}
            for key in (STATUS, CHARGE, DISCHARGE):
                entity = live[key] = LiveSensor(key)
                entity.hass = hass
                entity.async_write_ha_state = Mock()
                await entity.async_added_to_hass()
                self.addCleanup(entity._detach)

            def values():
                return tuple(
                    live[key].native_value for key in (STATUS, CHARGE, DISCHARGE)
                )

            self.assertEqual(values(), ("Accu omzeild", 0, 0))
            self.assertEqual(live[STATUS].extra_state_attributes["vermogen_w"], 525)
            hass.states.async_set(PV_SOURCE, "sensor.other_solar")
            await hass.async_block_till_done()
            self.assertEqual(values(), ("In rust", 0, 0))
            hass.states.async_set(
                "sensor.other_solar", "0.53", {"unit_of_measurement": "kW"}
            )
            await hass.async_block_till_done()
            self.assertEqual(live[STATUS].extra_state_attributes["vermogen_w"], 530)
            for power, expected in [
                ("-150", ("Ontladen", 0, 150)),
                ("200", ("Laden", 200, 0)),
                ("unavailable", (None, None, None)),
            ]:
                hass.states.async_set(PACK, power, {"unit_of_measurement": "W"})
                await hass.async_block_till_done()
                self.assertEqual(values(), expected)
            self.assertFalse(any(entity.available for entity in live.values()))
            hass.states.async_set(CELL, "0.1", {"unit_of_measurement": "kW"})
            await hass.async_block_till_done()
            self.assertEqual(values(), ("Laden", 100, 0))
            self.assertTrue(all(entity.available for entity in live.values()))
            for entity in live.values():
                entity._detach()
            hass.states.async_set(PACK, "0", {"unit_of_measurement": "W"})
            await hass.async_block_till_done()
            self.assertEqual(values(), ("Laden", 100, 0))

    async def test_live_status_properties(self):
        q = ActionQueue(AsyncMock())
        for key in STATUS_KEYS:
            entity = StatusSensor(q, key)
            self.assertEqual(entity.unique_id, "omni_tools_status_" + key)
            self.assertEqual(entity.entity_id, "sensor.omni_tools_" + key)
            self.assertIsNone(entity.device_info)  # legacy YAML platform
            with patch.object(entity, "async_write_ha_state") as write:
                with patch(
                    "custom_components.omnibattery.tools.status_entities.checks",
                    return_value=[],
                ):
                    entity.changed()
                    self.assertIsNotNone(entity.native_value)
                    self.assertIsInstance(entity.extra_state_attributes, dict)
                    write.assert_called_once()


if __name__ == "__main__":
    unittest.main()

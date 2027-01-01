import sys, unittest
from pathlib import Path

from custom_components.omnibattery.tools.outage import (
    Outage,
    grid_signal,
    estimate_hours,
)


class OutageTests(unittest.TestCase):
    def test_debounce_unknown_and_recovery(self):
        m = Outage()
        self.assertEqual(m.observe(True, 0, 5, 60), [])
        self.assertEqual(m.observe(None, 4, 5, 60), [])
        self.assertEqual(m.observe(True, 5, 5, 60), [])
        self.assertEqual(m.observe(True, 10, 5, 60), ["start"])
        self.assertTrue(m.active)
        self.assertEqual(m.observe(None, 100, 5, 60), [])
        self.assertTrue(m.active)
        self.assertEqual(m.observe(False, 101, 5, 60), [])
        self.assertEqual(m.observe(False, 160, 5, 60), [])
        self.assertEqual(m.observe(False, 161, 5, 60), ["recovery"])
        self.assertFalse(m.active)

    def test_levels_once_and_restart(self):
        m = Outage(active=True, levels={"level1"})
        levels = [("level1", 50), ("level2", 25), ("level3", 15)]
        self.assertEqual(m.observe(True, 0, 5, 60, 14, levels), ["level2", "level3"])
        self.assertEqual(m.observe(True, 2, 5, 60, 12, levels), [])
        self.assertEqual(m.observe(None, 3, 5, 60, 1, levels), [])

    def test_no_false_outage(self):
        for state in ("0", "0.0", "unavailable", "unknown", None):
            self.assertIsNone(grid_signal(state, "off"))
        self.assertIs(grid_signal("off", "off"), True)
        self.assertIs(grid_signal("on", "off"), False)

    def test_runtime(self):
        self.assertEqual(estimate_hours(6, 8, 10, 400, "W"), 13)
        self.assertIsNone(estimate_hours(6, 8, 10, 0, "W"))
        self.assertIsNone(estimate_hours(6, 8, 10, 400, "kWh"))

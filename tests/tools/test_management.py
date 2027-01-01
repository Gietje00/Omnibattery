import asyncio, sys, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from custom_components.omnibattery.tools.management import ACTIONS, dispatch
from custom_components.omnibattery.tools.maintenance import archive_old_files, rollback


class ManagementTests(unittest.IsolatedAsyncioTestCase):
    def make_hass(self, admin=True, available=True):
        return SimpleNamespace(
            auth=SimpleNamespace(
                async_get_user=AsyncMock(return_value=SimpleNamespace(is_admin=admin))
            ),
            services=SimpleNamespace(
                has_service=Mock(return_value=available), async_call=AsyncMock()
            ),
            states=SimpleNamespace(get=Mock(return_value=SimpleNamespace(state="off"))),
        )

    async def test_all_buttons_dispatch_existing_services(self):
        h = self.make_hass()
        context = SimpleNamespace(user_id="admin")
        lock = asyncio.Lock()
        self.assertEqual(len(ACTIONS), 16)
        self.assertEqual(len({a.key for a in ACTIONS}), 16)
        for a in ACTIONS:
            await dispatch(h, a, context, lock)
            h.services.async_call.assert_awaited_with(
                a.domain,
                a.target_service,
                {"entity_id": a.entity_id} if a.entity_id else {},
                blocking=True,
                context=context,
            )

    async def test_non_admin_rejected(self):
        h = self.make_hass(admin=False)
        with self.assertRaises(PermissionError):
            await dispatch(
                h, ACTIONS[0], SimpleNamespace(user_id="other"), asyncio.Lock()
            )
        h.services.async_call.assert_not_called()

    async def test_busy_or_unavailable(self):
        h = self.make_hass()
        lock = asyncio.Lock()
        async with lock:
            with self.assertRaises(RuntimeError):
                await dispatch(h, ACTIONS[0], None, lock)
        h.services.has_service.return_value = False
        with self.assertRaises(RuntimeError):
            await dispatch(h, ACTIONS[0], None, lock)
        h.services.async_call.assert_not_called()

    async def test_archive_only_and_rollback(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t)
            (p / "packages").mkdir()
            (p / "omnibattery/packages").mkdir(parents=True)
            package = p / "packages/omni_energy_archive.yaml"
            package.write_text("leave intact")
            (p / "omnibattery_161_reparatie").mkdir()
            (p / "omnibattery_161_reparatie_v2").mkdir()
            (p / "omnibattery/packages/local.yaml").write_text(
                "# omnibattery_161_reparatie_v2"
            )
            # Separate names because the v2 name contains the v1 substring.
            (p / "omnibattery_broncode.txt").write_text("old")
            result = archive_old_files(p)
            self.assertTrue((p / "omnibattery_161_reparatie_v2").exists())
            self.assertFalse((p / "omnibattery_broncode.txt").exists())
            self.assertEqual(package.read_text(), "leave intact")
            j = Path(next(x[9:] for x in result if x.startswith("JOURNAL: ")))
            rollback(p, j)
            self.assertEqual((p / "omnibattery_broncode.txt").read_text(), "old")

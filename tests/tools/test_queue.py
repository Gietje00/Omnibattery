import asyncio, sys, unittest
from pathlib import Path

from custom_components.omnibattery.tools.queue import ActionQueue
from custom_components.omnibattery.tools.dashboard import patch


class QueueTests(unittest.IsolatedAsyncioTestCase):
    async def make_queue(self):
        self.saved = []

        async def save(data):
            self.saved.append(data)

        return ActionQueue(save)

    async def test_order_dedup_and_persistence(self):
        q = await self.make_queue()
        order = []
        gate = asyncio.Event()

        async def a(call):
            order.append("a")
            await gate.wait()
            return "confirmed"

        async def b(call):
            order.append("b")

        q.handlers.update(a=a, b=b)
        first = q.submit("a")
        await asyncio.sleep(0)
        self.assertIs(first, q.submit("a"))
        second = q.submit("b")
        self.assertEqual(q.snapshot()["queue"], ["b"])
        gate.set()
        await second
        self.assertEqual(order, ["a", "b"])
        self.assertEqual((await first)["status"], "Geslaagd")
        await q.task
        self.assertEqual(self.saved[-1]["history"][-1]["action"], "b")

    async def test_plan_failure_stops_dependents(self):
        q = await self.make_queue()
        order = []

        async def a(call):
            order.append("a")

        async def b(call):
            raise RuntimeError("test error")

        q.handlers.update(a=a, b=b, c=a)
        q.start_plan("test", ("a", "b", "c"))
        await q.task
        self.assertEqual(order, ["a"])
        self.assertEqual(q.plan["done"], 1)
        self.assertEqual(q.plan["status"], "Mislukt")
        self.assertEqual(q.results["c"]["status"], "Overgeslagen")

    async def test_plan_repeat_backup(self):
        q = await self.make_queue()
        order = []

        async def a(call):
            order.append("a")

        q.handlers["a"] = a
        q.start_plan("test", ("a", "a"))
        await q.task
        self.assertEqual(order, ["a", "a"])
        self.assertEqual(q.plan["done"], 2)

    async def test_installation_queue_behind_existing_job_and_duplicate(self):
        q = await self.make_queue()
        order = []
        gate = asyncio.Event()

        async def first(call):
            order.append("first")
            await gate.wait()

        async def second(call):
            order.append("second")

        q.handlers.update(first=first, second=second)
        f = q.submit("first")
        await asyncio.sleep(0)
        self.assertTrue(q.start_plan("Installatie", ("second",)))
        self.assertFalse(q.start_plan("Installatie", ("second",)))
        gate.set()
        await f
        await q.task
        self.assertEqual(order, ["first", "second"])
        self.assertEqual(q.last_install["status"], "Geslaagd")

    async def test_restore_interrupted(self):
        q = await self.make_queue()
        q.restore(
            {
                "results": {
                    "backup": {"status": "Bezig"},
                    "import": {"status": "Wachtrij"},
                },
                "plan": {"status": "Bezig"},
            }
        )
        self.assertEqual(q.results["backup"]["status"], "Onderbroken")
        self.assertEqual(q.results["import"]["status"], "Onderbroken")
        self.assertEqual(q.plan["status"], "Onderbroken")
        self.assertFalse(q.busy)

    async def test_compact_navigation(self):
        old = {
            "views": [
                {
                    "path": p,
                    "type": "sections",
                    "header": {"card": {"type": "heading", "heading": p.capitalize()}},
                    "sections": [
                        {
                            "type": "grid",
                            "cards": [
                                {
                                    "type": "button",
                                    "name": "Terug naar Telefoon",
                                    "tap_action": {
                                        "action": "navigate",
                                        "navigation_path": "/dashboard-telefoon/0",
                                    },
                                },
                                {"type": "markdown", "content": "behouden"},
                            ],
                        }
                    ],
                }
                for p in ("vandaag", "morgen")
            ]
        }
        new, _ = patch(old)
        self.assertEqual(patch(new)[0], new)
        for v in new["views"][:2]:
            c = v["sections"][0]["cards"]
            self.assertEqual(c[0]["type"], "heading")
            self.assertEqual(c[0]["badges"][0]["text"], "Telefoon")
            self.assertFalse(any(x.get("name") == "Terug naar Telefoon" for x in c))
            self.assertEqual(c[1]["content"], "behouden")

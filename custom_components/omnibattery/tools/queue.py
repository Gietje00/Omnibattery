"""Single serial coordinator for manual and scheduled maintenance."""

import asyncio
from collections import deque
import copy
import logging

_LOGGER = logging.getLogger(__name__)
from datetime import datetime, timezone
from .management import ACTIONS

NAMES = {a.key: a.name for a in ACTIONS}
NAMES.update(settings="Instellingen opslaan", validate_setup="Configuratie valideren")
INSTALL = (
    "validate_setup",
    "backup",
    "check_files",
    "prepare_dashboard",
    "apply_dashboard",
    "import_history",
    "recalculate",
    "reevaluate",
    "backup",
    "validate_setup",
)
MAINTENANCE = ("backup", "check_files", "import_history", "recalculate", "self_check")


def stamp():
    return datetime.now(timezone.utc).isoformat()


class ActionQueue:
    def __init__(self, save, spawn=asyncio.create_task):
        self.save = save
        self.spawn = spawn
        self.handlers = {}
        self.pending = deque()
        self.current = None
        self.results = {}
        self.history = []
        self.plan = {}
        self.last_install = {}
        self.listeners = set()
        self.task = None
        self.closed = False
        self.persistence_error = None
        self._save_lock = asyncio.Lock()

    def restore(self, data):
        data = data or {}
        self.results = dict(data.get("results", {}))
        self.history = list(data.get("history", []))[-100:]
        self.plan = dict(data.get("plan", {}))
        self.last_install = dict(data.get("last_install", {}))
        if (
            not self.last_install
            and self.plan.get("name") == "Installatie"
            and self.plan.get("status") == "Geslaagd"
        ):
            self.last_install = copy.deepcopy(self.plan)
        for key, row in self.results.items():
            if row.get("status") in ("Wachtrij", "Bezig"):
                row.update(
                    status="Onderbroken",
                    ended=stamp(),
                    detail="Home Assistant herstart; controleer het resultaat en voer opnieuw uit.",
                )
        if self.plan.get("status") in ("Bezig", "Wachtrij"):
            self.plan["status"] = "Onderbroken"
            for step in self.plan.get("steps", []):
                if step.get("status") in ("Bezig", "Wachtrij"):
                    step["status"] = "Onderbroken"

    @property
    def busy(self):
        return bool(self.current or self.pending)

    def snapshot(self):
        return {
            "results": copy.deepcopy(self.results),
            "history": copy.deepcopy(self.history[-100:]),
            "plan": copy.deepcopy(self.plan),
            "last_install": copy.deepcopy(self.last_install),
            "current": self.current[0] if self.current else None,
            "queue": [job[0] for job in self.pending],
            "persistence_error": self.persistence_error,
        }

    def notify(self):
        for cb in tuple(self.listeners):
            try:
                cb()
            except Exception:
                _LOGGER.exception("Statuslistener mislukt")

    async def persist(self):
        async with self._save_lock:
            try:
                import copy

                await self.save(copy.deepcopy(self.snapshot()))
                self.persistence_error = None
            except Exception as exc:
                self.persistence_error = str(exc)
        self.notify()

    def _enqueue(self, key, call, batch=None):
        future = asyncio.get_running_loop().create_future()
        self.pending.append((key, call, batch, future))
        self.results[key] = {"status": "Wachtrij", "requested": stamp()}
        return future

    def submit(self, key, call=None):
        if self.closed:
            raise RuntimeError("Beheer wordt afgesloten.")
        if key not in self.handlers:
            raise RuntimeError("Actie niet beschikbaar; controleer het YAML-archief.")
        for job in ([self.current] if self.current else []) + list(self.pending):
            if job[0] == key:
                return job[3]
        if len(self.pending) >= 24:
            raise RuntimeError("Wachtrij vol.")
        future = self._enqueue(key, call)
        self.notify()
        self.kick()
        return future

    def start_plan(self, name, keys, call=None):
        if self.closed:
            raise RuntimeError("Beheer wordt afgesloten.")
        if self.plan.get("status") in ("Wachtrij", "Bezig"):
            if self.plan.get("name") == name:
                return False
            raise RuntimeError("Er loopt al een stappenplan; volg de live voortgang.")
        if len(self.pending) + len(keys) > 24:
            raise RuntimeError("Wachtrij vol.")
        if not all(k in self.handlers for k in keys):
            raise RuntimeError(
                "Niet alle acties zijn beschikbaar; controleer het YAML-archief."
            )
        batch = stamp()
        self.plan = {
            "id": batch,
            "name": name,
            "status": "Wachtrij",
            "done": 0,
            "total": len(keys),
            "steps": [{"action": k, "status": "Wachtrij"} for k in keys],
        }
        for k in keys:
            self._enqueue(k, call, batch)
        self.notify()
        self.kick()
        return True

    def kick(self):
        if self.task is None or self.task.done():
            self.task = self.spawn(self.run())

    async def run(self):
        while self.pending and not self.closed:
            job = self.pending.popleft()
            key, call, batch, future = job
            self.current = job
            row = {"status": "Bezig", "started": stamp()}
            self.results[key] = row
            if batch:
                self.plan["status"] = "Bezig"
                self.plan["steps"][self.plan["done"]]["status"] = "Bezig"
            self.notify()
            await self.persist()
            try:
                detail = await self.handlers[key](call)
                row.update(
                    status="Geslaagd", detail=str(detail or "Actie voltooid")[:1000]
                )
            except asyncio.CancelledError:
                row.update(
                    status="Onderbroken", detail="Afsluiting; resultaat niet bevestigd."
                )
                if not future.done():
                    future.set_result(dict(row))
                self.current = None
                if batch:
                    self.plan["status"] = "Onderbroken"
                self.notify()
                raise
            except Exception as exc:
                row.update(status="Mislukt", detail=str(exc)[:1000])
            row["ended"] = stamp()
            self.history.append({"action": key, **row})
            self.history = self.history[-100:]
            if batch:
                self.plan["steps"][self.plan["done"]]["status"] = row["status"]
                if row["status"] == "Geslaagd":
                    self.plan["done"] += 1
                    if self.plan["done"] == self.plan["total"]:
                        self.plan["status"] = "Geslaagd"
                        self.plan["ended"] = stamp()
                        if self.plan.get("name") == "Installatie":
                            self.last_install = copy.deepcopy(self.plan)
                else:
                    self.plan["status"] = "Mislukt"
                    self.plan["ended"] = stamp()
                    for step in self.plan["steps"][self.plan["done"] + 1 :]:
                        step["status"] = "Overgeslagen"
                    keep = deque()
                    for item in self.pending:
                        if item[2] == batch:
                            skipped = {
                                "status": "Overgeslagen",
                                "detail": "Vorige stap mislukt",
                                "ended": stamp(),
                            }
                            if item[0] != key:
                                self.results[item[0]] = skipped
                            if not item[3].done():
                                item[3].set_result(skipped)
                        else:
                            keep.append(item)
                    self.pending = keep
            self.current = None
            self.notify()
            await self.persist()
            if not future.done():
                future.set_result(dict(row))
        self.notify()

    async def stop(self):
        self.closed = True
        for key, call, batch, future in self.pending:
            row = {
                "status": "Onderbroken",
                "detail": "Home Assistant stopt; niet uitgevoerd.",
                "ended": stamp(),
            }
            self.results[key] = row
            if not future.done():
                future.set_result(row)
        self.pending.clear()
        if self.plan.get("status") in ("Wachtrij", "Bezig"):
            self.plan["status"] = "Onderbroken"
            for step in self.plan.get("steps", []):
                if step.get("status") == "Wachtrij":
                    step["status"] = "Onderbroken"
        # Do not cancel an in-flight executor/database transaction.
        await self.persist()

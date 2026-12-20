"""Non-actuating bounded comparison history; never restore control orders."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging

from homeassistant.helpers.storage import Store

_LOGGER = logging.getLogger(__name__)
MAX_SNAPSHOTS = 288
RETENTION = timedelta(days=3)


class ComparisonHistory:
    def __init__(self):
        self._store = None
        self.latest = None
        self.history = []

    async def async_load(self, hass, entry_id):
        self._store = Store(hass, 1, f"omnibattery.{entry_id}.optimizer_comparison")
        try:
            stored = await self._store.async_load()
            if isinstance(stored, dict):
                self.latest = stored.get("latest") if isinstance(stored.get("latest"), dict) else None
                self.history = self._prune(stored.get("history") or [], datetime.now(timezone.utc))
        except Exception:
            _LOGGER.exception("Could not restore optimizer comparison history")

    @staticmethod
    def _prune(rows, now):
        result = []
        for row in rows if isinstance(rows, list) else []:
            try:
                at = datetime.fromisoformat(row["recorded_at"])
                if at.tzinfo is not None and now - RETENTION <= at <= now:
                    result.append(row)
            except (KeyError, TypeError, ValueError):
                continue
        return result[-MAX_SNAPSHOTS:]

    async def async_record(self, snapshot):
        """Keep latest DTO plus compact summaries; horizons overlap, don't sum."""
        if not isinstance(snapshot, dict):
            return
        now = datetime.now(timezone.utc)
        self.latest = {**snapshot, "recorded_at": now.isoformat()}
        row = {k: self.latest.get(k) for k in (
            "recorded_at", "evaluated_at", "horizon_end", "status", "reason",
            "estimated_adjusted_saving",
        )}
        self.history = self._prune([*self.history, row], now)
        if self._store is not None:
            try:
                await self._store.async_save({"latest": self.latest, "history": self.history})
            except Exception:
                _LOGGER.exception("Could not persist optimizer comparison history")

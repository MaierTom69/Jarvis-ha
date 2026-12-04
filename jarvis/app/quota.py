"""Gemini-Kontingent: zählt Aufrufe pro Tag und merkt sich, wann das Kontingent erschöpft war.

Google setzt das Tageskontingent um Mitternacht Pazifikzeit zurück, deshalb zählt der Tag ab dort."""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

log = logging.getLogger("jarvis.quota")

PACIFIC = ZoneInfo("America/Los_Angeles")
COOLDOWN = 15 * 60  # nach "Kontingent erschöpft" so lange gleich lokal antworten
WARN_SHARE = 0.8


def quota_day(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts if ts is not None else time.time(), PACIFIC).strftime("%Y-%m-%d")


class Quota:
    def __init__(self, path: Path, daily_limit: int = 250, simulate: bool = False):
        self.path = path
        self.limit = max(1, int(daily_limit or 250))
        self.simulate = bool(simulate)
        self.data = {"day": quota_day(), "calls": 0, "errors": 0, "local": 0, "web": 0, "exhausted_at": 0}
        try:
            stored = json.loads(path.read_text())
            if isinstance(stored, dict):
                self.data.update(stored)
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as err:
            log.warning("%s nicht lesbar: %s", path.name, err)
        if self.simulate:
            log.warning("Testmodus simulate_quota: Gemini gilt als erschöpft, es antwortet nur der lokale Agent")

    def _roll(self, now: float | None = None):
        day = quota_day(now)
        if self.data.get("day") != day:
            self.data = {"day": day, "calls": 0, "errors": 0, "local": 0, "web": 0, "exhausted_at": 0}

    def _save(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data))
            os.replace(tmp, self.path)
        except OSError as err:
            log.warning("Kontingent nicht speicherbar: %s", err)

    def count(self, kind: str = "calls", now: float | None = None):
        self._roll(now)
        self.data[kind] = int(self.data.get(kind, 0)) + 1
        self._save()

    def mark_exhausted(self, now: float | None = None):
        self._roll(now)
        self.data["exhausted_at"] = now if now is not None else time.time()
        self._save()

    def exhausted(self, now: float | None = None) -> bool:
        """True, wenn Gemini gerade gar nicht erst gefragt werden soll."""
        if self.simulate:
            return True
        now = now if now is not None else time.time()
        self._roll(now)
        return now - float(self.data.get("exhausted_at") or 0) < COOLDOWN

    def block_web(self, now: float | None = None):
        """Web-Suche für den Rest des Tages sperren (z. B. nicht im kostenlosen Tarif)."""
        self._roll(now)
        self.data["web_blocked"] = True
        self._save()

    def web_blocked(self, now: float | None = None) -> bool:
        self._roll(now)
        return bool(self.data.get("web_blocked"))

    def used_today(self, kind: str, now: float | None = None) -> int:
        self._roll(now)
        return int(self.data.get(kind, 0))

    def status(self, now: float | None = None) -> dict:
        self._roll(now)
        calls = int(self.data.get("calls", 0))
        share = calls / self.limit
        return {"calls": calls, "limit": self.limit, "share": round(share, 3), "warn": share >= WARN_SHARE,
                "local": int(self.data.get("local", 0)), "web": int(self.data.get("web", 0)),
                "exhausted": self.exhausted(now), "simulate": self.simulate}

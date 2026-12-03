"""Timer und Erinnerungen, die einen Neustart überstehen, und tägliche Aufgaben (Briefing, Lernlauf)."""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from store import JsonStore

log = logging.getLogger("jarvis.reminders")

MAX_OPEN = 20
VIA = {"speaker", "push", "both"}


def parse_when(value: str, now: datetime) -> datetime:
    """ISO-Zeit ("2026-12-04T18:00", "18:00") in eine Zeit mit Zeitzone; Uhrzeit allein = nächstes Vorkommen."""
    value = str(value or "").strip()
    if not value:
        raise ValueError("Zeitpunkt fehlt")
    if len(value) <= 5 and ":" in value:  # nur Uhrzeit
        h, m = (int(x) for x in value.split(":", 1))
        dt = now.replace(hour=h, minute=m, second=0, microsecond=0)
        return dt if dt > now else dt + timedelta(days=1)
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=now.tzinfo)
    return dt


def fmt_left(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 90:
        return f"{seconds} s"
    if seconds < 5400:
        return f"{round(seconds / 60)} min"
    h, rest = divmod(seconds, 3600)
    return f"{h} h {rest // 60} min"


class Reminders(JsonStore):
    """Einträge: {id, kind: timer|reminder, due (Unix-Zeit), text, person, via, speaker, created}."""

    def add(self, kind: str, due: float, text: str, person: str | None, via: str = "speaker",
            speaker: str | None = None, now: float | None = None) -> dict:
        now = now if now is not None else time.time()
        if due <= now:
            raise ValueError("Der Zeitpunkt liegt in der Vergangenheit")
        if due - now > 366 * 86400:
            raise ValueError("Höchstens ein Jahr im Voraus")
        if len(self.items) >= MAX_OPEN:
            raise ValueError(f"Es sind schon {MAX_OPEN} Timer und Erinnerungen offen. Bitte erst einen löschen.")
        via = via if via in VIA else "speaker"
        item = {"id": uuid.uuid4().hex[:8], "kind": "timer" if kind == "timer" else "reminder", "due": float(due),
                "text": " ".join(str(text or "").split())[:200], "person": person or "haushalt", "via": via,
                "speaker": (speaker or "").strip() or None, "created": int(now)}
        self.items.append(item)
        self.items.sort(key=lambda r: r["due"])
        self.save()
        return item

    def visible(self, person: str | None) -> list[dict]:
        p = person or "haushalt"
        return [r for r in self.items if r.get("person") in (p, "haushalt")]

    def cancel(self, key: str, person: str | None = None) -> dict | None:
        k = str(key or "").strip().lower()
        pool = self.visible(person) if person is not None else self.items
        hit = next((r for r in pool if r["id"] == k), None) or next(
            (r for r in pool if k and k in r["text"].lower()), None)
        if hit is None and pool and k in ("", "timer", "den timer", "letzten", "alle") and len(pool) == 1:
            hit = pool[0]
        if hit:
            self.items = [r for r in self.items if r["id"] != hit["id"]]
            self.save()
        return hit

    def pop_due(self, now: float | None = None) -> list[dict]:
        now = now if now is not None else time.time()
        due = [r for r in self.items if r["due"] <= now]
        if due:
            self.items = [r for r in self.items if r["due"] > now]
            self.save()
        return due

    def describe(self, person: str | None, now: float | None = None) -> list[dict]:
        now = now if now is not None else time.time()
        return [{"id": r["id"], "kind": r["kind"], "text": r["text"], "via": r["via"],
                 "due": datetime.fromtimestamp(r["due"]).astimezone().isoformat(timespec="minutes"),
                 "left": fmt_left(r["due"] - now), "due_ts": int(r["due"]), "person": r["person"]}
                for r in self.visible(person)]


class Daily(JsonStore):
    """Merkt sich, wann eine tägliche Aufgabe zuletzt lief (überlebt Neustarts)."""

    def last(self, name: str) -> str | None:
        return next((d["date"] for d in self.items if d.get("name") == name), None)

    def mark(self, name: str, date: str):
        self.items = [d for d in self.items if d.get("name") != name] + [{"name": name, "date": date}]
        self.save()


def daily_due(hhmm: str | None, last_date: str | None, now: datetime) -> bool:
    """True, wenn die Uhrzeit heute erreicht ist und die Aufgabe heute noch nicht lief (höchstens 2 h zu spät)."""
    if not hhmm:
        return False
    try:
        h, m = (int(x) for x in str(hhmm).strip().split(":", 1))
    except ValueError:
        return False
    at = now.replace(hour=h, minute=m, second=0, microsecond=0)
    today = now.strftime("%Y-%m-%d")
    return at <= now < at + timedelta(hours=2) and last_date != today


class Scheduler:
    """Ein Loop für alles Zeitgesteuerte. Die eigentlichen Aktionen kommen als Rückruffunktionen herein."""

    def __init__(self, ha, data_dir: Path, fire, jobs: dict):
        self.ha = ha
        self.reminders = Reminders(data_dir / "reminders.json")
        self.daily = Daily(data_dir / "daily.json")
        self.fire = fire      # async fire(reminder)
        self.jobs = jobs      # name -> (uhrzeit "HH:MM" oder None, async job())

    async def loop(self):
        while True:
            try:
                for r in self.reminders.pop_due():
                    asyncio.create_task(self._safe(self.fire(r), f"Erinnerung {r['id']}"))
                now = self.ha.now()
                for name, (hhmm, job) in self.jobs.items():
                    if daily_due(hhmm, self.daily.last(name), now):
                        self.daily.mark(name, now.strftime("%Y-%m-%d"))
                        asyncio.create_task(self._safe(job(), name))
            except Exception:  # noqa: BLE001
                log.exception("Zeitplan-Fehler")
            await asyncio.sleep(5)

    @staticmethod
    async def _safe(coro, what: str):
        try:
            await coro
        except Exception as err:  # noqa: BLE001
            log.warning("%s fehlgeschlagen: %s", what, err)

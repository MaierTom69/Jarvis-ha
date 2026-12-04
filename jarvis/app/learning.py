"""Jarvis lernt dazu: Begriffe (Aliase), Gewohnheiten beim Schalten, nächtliche Auswertung der Gespräche
und die Wunschliste mit Dingen, die Jarvis noch nicht kann. Alles getrennt nach Person."""
from __future__ import annotations

import json
import logging
import re
import time
import uuid
from collections import Counter
from pathlib import Path

from store import JsonStore

log = logging.getLogger("jarvis.learning")

MAX_ALIASES = 200
MAX_USAGE = 3000
MAX_TRANSCRIPT = 60          # Gesprächszeilen pro Person und Tag
MAX_WISHES = 100
HABIT_MIN = 5                # so oft muss etwas gleich gewünscht worden sein
DAYPARTS = [(5, "morgens"), (11, "mittags"), (14, "nachmittags"), (18, "abends"), (22, "nachts")]
HABIT_KEYS = ("brightness_pct", "color_temp_kelvin", "temperature", "position", "volume_level", "percentage")

_SECRET = re.compile(r"(passwort|password|kennwort|\bpin\b|\btan\b|zugangsdaten|api[- ]?key|schlüssel\s*[:=]|"
                     r"code|passw|\b\d{6,}\b|iban|kreditkarte)", re.I)


def looks_secret(text: str) -> bool:
    """Grober Filter: Codes, Passwörter und lange Ziffernfolgen gehören nicht ins Gedächtnis."""
    return bool(_SECRET.search(text or ""))


def daypart(hour: int) -> str:
    part = "nachts"
    for start, name in DAYPARTS:
        if hour >= start:
            part = name
    return part


class Aliases(JsonStore):
    """Eigene Begriffe pro Person: "Stehlampe" -> light.wohnzimmer_stehleuchte."""

    def learn(self, person: str, term: str, entity_id: str) -> dict:
        term = " ".join(str(term).lower().split())[:60]
        if not term or "." not in entity_id:
            raise ValueError("Begriff und entity_id nötig")
        for a in self.items:
            if a["person"] == person and a["term"] == term:
                a.update({"entity_id": entity_id, "count": a.get("count", 0) + 1, "t": int(time.time())})
                self.save()
                return a
        a = {"person": person, "term": term, "entity_id": entity_id, "count": 1, "t": int(time.time())}
        self.items.append(a)
        self.items = sorted(self.items, key=lambda x: x["t"])[-MAX_ALIASES:]
        self.save()
        return a

    def for_person(self, person: str | None) -> list[dict]:
        return [a for a in self.items if a["person"] in (person or "haushalt", "haushalt")]

    def lookup(self, person: str | None, text: str) -> list[dict]:
        t = (text or "").lower()
        return [a for a in self.for_person(person) if a["term"] in t]

    def as_prompt(self, person: str | None) -> str:
        items = self.for_person(person)
        return "; ".join(f"„{a['term']}“ = {a['entity_id']}" for a in items[-40:]) or "keine"


class Usage(JsonStore):
    """Protokoll der Schaltungen durch Jarvis: daraus werden Standardwerte (Gewohnheiten)."""

    def record(self, person: str | None, entity_id: str, service: str, data: dict, hour: int):
        values = {k: data[k] for k in HABIT_KEYS if k in (data or {})}
        self.items.append({"p": person or "haushalt", "e": entity_id, "s": service, "h": hour, "v": values,
                           "t": int(time.time())})
        if len(self.items) > MAX_USAGE:
            self.items = self.items[-MAX_USAGE:]
        self.save()

    def habits(self, person: str | None) -> list[str]:
        """Werte, die eine Person zu einer Tageszeit mindestens HABIT_MIN-mal gleich gewählt hat."""
        p = person or "haushalt"
        counts: Counter = Counter()
        for u in self.items:
            if u["p"] != p or not u["v"]:
                continue
            for k, v in u["v"].items():
                counts[(u["e"], daypart(u["h"]), k, v)] += 1
        out = []
        for (eid, part, key, val), n in counts.most_common(15):
            if n >= HABIT_MIN:
                out.append(f"{eid} {part}: {key}={val} ({n}×)")
        return out


class Transcript(JsonStore):
    """Gespräche des Tages für den nächtlichen Lernlauf. Wird danach geleert."""

    def add(self, person: str | None, text: str, reply: str):
        p = person or "haushalt"
        mine = [x for x in self.items if x["p"] == p]
        if len(mine) >= MAX_TRANSCRIPT:
            return
        self.items.append({"p": p, "q": str(text)[:400], "a": str(reply)[:400], "t": int(time.time())})
        self.save()

    def take(self, person: str) -> list[dict]:
        mine = [x for x in self.items if x["p"] == person]
        self.items = [x for x in self.items if x["p"] != person]
        self.save()
        return mine

    def persons(self) -> list[str]:
        return sorted({x["p"] for x in self.items})


class Wishes(JsonStore):
    """„Was Jarvis noch nicht kann“: Anfragen ohne passendes Werkzeug, als Grundlage für neue Etappen.

    Optional wird die Liste nach jeder Änderung zusätzlich als Kopie abgelegt (z. B. /share/jarvis/wuensche.json),
    damit sie außerhalb der App lesbar ist. Fehler beim Spiegeln stören Jarvis nicht."""

    EXPORT_KEYS = ("id", "text", "idea", "person", "count", "t", "done")

    def __init__(self, path: Path, export_path: Path | None = None):
        super().__init__(path)
        self.export_path = export_path
        self.export()

    def save(self):
        super().save()
        self.export()

    def export(self):
        if not self.export_path:
            return
        try:
            self.export_path.parent.mkdir(parents=True, exist_ok=True)
            data = [{k: w.get(k) for k in self.EXPORT_KEYS} for w in self.items]
            tmp = self.export_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.export_path)
        except OSError as err:
            log.warning("Wunschliste nicht nach %s gespiegelt: %s", self.export_path, err)

    def open_items(self) -> list[dict]:
        return sorted((w for w in self.items if not w.get("done")), key=lambda w: (-w.get("count", 1), -w.get("t", 0)))

    def add(self, person: str | None, text: str, idea: str = "") -> dict:
        text = " ".join(str(text).split())[:200]
        if not text:
            raise ValueError("Leerer Wunsch")
        for w in self.items:
            if w["text"].lower() == text.lower():
                w["count"] = w.get("count", 1) + 1
                w["t"] = int(time.time())
                self.save()
                return w
        w = {"id": uuid.uuid4().hex[:8], "text": text, "idea": " ".join(str(idea).split())[:300],
             "person": person or "haushalt", "count": 1, "t": int(time.time()), "done": False}
        self.items.append(w)
        self.items = self.items[-MAX_WISHES:]
        self.save()
        return w

    def set_done(self, wid: str, done: bool = True) -> bool:
        for w in self.items:
            if w["id"] == wid:
                w["done"] = done
                self.save()
                return True
        return False

    def remove(self, wid: str) -> bool:
        before = len(self.items)
        self.items = [w for w in self.items if w["id"] != wid]
        if len(self.items) != before:
            self.save()
            return True
        return False


LEARN_PROMPT = (
    "Du wertest die Gespräche eines Tages zwischen {name} und dem Haus-Assistenten aus. Finde dauerhafte "
    "Vorlieben, Gewohnheiten und Fakten über {name} oder den Haushalt, die bei künftigen Anfragen helfen. "
    "Keine einmaligen Wünsche, keine Stimmungen, keine Passwörter, Codes, PINs oder Zahlenfolgen. "
    "Vergleiche mit dem, was schon gespeichert ist: Doppeltes weglassen, Widersprüche als Ersetzung melden. "
    "Antworte nur mit JSON: {{\"neu\": [{{\"text\": \"…\", \"fuer\": \"person\"|\"haushalt\"}}], "
    "\"ersetzen\": [{{\"id\": \"…\", \"text\": \"…\"}}]}}. Höchstens 5 neue Einträge, kurze Sätze in der dritten Person.\n\n"
    "Schon gespeichert:\n{memory}\n\nGespräche:\n{dialog}"
)


class Learner:
    def __init__(self, data_dir: Path, memory, people, brain, wishes_export: str | None = None):
        self.aliases = Aliases(data_dir / "aliases.json")
        self.usage = Usage(data_dir / "usage.json")
        self.transcript = Transcript(data_dir / "transcript.json")
        self.wishes = Wishes(data_dir / "wishes.json", Path(wishes_export) if wishes_export else None)
        self.memory = memory
        self.people = people
        self.brain = brain
        self.last_run: dict = {}

    def prompt_block(self, person: str | None) -> str:
        habits = self.usage.habits(person)
        return (f"Eigene Begriffe: {self.aliases.as_prompt(person)}\n"
                f"Gewohnheiten (als Standard nutzen, wenn nichts anderes gesagt wird): "
                f"{'; '.join(habits) if habits else 'noch keine'}")

    def apply(self, person: str, data: dict) -> dict:
        """Wendet das Ergebnis des Lernlaufs an. Getrennt, damit es ohne Gemini testbar ist."""
        added, replaced, skipped = [], [], []
        for item in (data.get("neu") or [])[:5]:
            text = str(item.get("text", "")).strip()
            if not text or looks_secret(text):
                skipped.append(text)
                continue
            owner = "haushalt" if item.get("fuer") == "haushalt" else person
            try:
                added.append(self.memory.add(text, source="gelernt", person=owner)["text"])
            except ValueError as err:
                skipped.append(f"{text} ({err})")
        for item in (data.get("ersetzen") or [])[:5]:
            text = str(item.get("text", "")).strip()
            if text and not looks_secret(text) and self.memory.replace(str(item.get("id", "")), text, person):
                replaced.append(text)
        return {"neu": added, "ersetzt": replaced, "verworfen": skipped}

    async def run(self) -> dict:
        """Nächtlicher Lernlauf: pro Person genau ein Gemini-Aufruf über die Gespräche des Tages."""
        if not self.brain.ready:
            return {"error": "Kein Gemini-Schlüssel"}
        from google.genai import types  # erst hier, damit die Tests ohne Gemini laufen
        result = {}
        for person in self.transcript.persons():
            lines = self.transcript.take(person)
            if not lines:
                continue
            dialog = "\n".join(f"Nutzer: {x['q']}\nJarvis: {x['a']}" for x in lines)
            prompt = LEARN_PROMPT.format(name=self.people.name(person), dialog=dialog[:12000],
                                         memory=self.memory.as_prompt(person, self.people.names()))
            cfg = types.GenerateContentConfig(temperature=0.2, response_mime_type="application/json")
            try:
                resp = await self.brain._generate([types.Content(role="user", parts=[types.Part(text=prompt)])], cfg)
                data = json.loads(resp.text or "{}")
            except Exception as err:  # noqa: BLE001
                log.warning("Lernlauf für %s fehlgeschlagen: %s", person, err)
                result[person] = {"error": str(err)}
                continue
            result[person] = self.apply(person, data if isinstance(data, dict) else {})
            log.info("Gelernt für %s: %d neu, %d ersetzt", person, len(result[person]["neu"]),
                     len(result[person]["ersetzt"]))
        self.last_run = {"t": int(time.time()), "result": result}
        self.brain.on_change()
        return result

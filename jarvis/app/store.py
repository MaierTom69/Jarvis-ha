"""Dauerhafte Ablage für Gedächtnis und eigene Widgets (JSON-Dateien im Add-on-Datenordner)."""
from __future__ import annotations

import json
import logging
import os
import time
import uuid
from pathlib import Path

log = logging.getLogger("jarvis.store")

MAX_MEMORIES = 100  # pro Person
HOUSEHOLD = "haushalt"
MAX_MEMORY_LEN = 300
MAX_WIDGETS = 12
MAX_WIDGET_ENTITIES = 8
WIDGET_KINDS = {"values", "bars", "toggles", "history"}


class JsonStore:
    def __init__(self, path: Path):
        self.path = path
        self.items: list[dict] = []
        try:
            data = json.loads(path.read_text())
            if isinstance(data, list):
                self.items = data
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as err:
            log.warning("%s nicht lesbar, beginne leer: %s", path.name, err)

    def save(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.items, ensure_ascii=False, indent=1))
            os.replace(tmp, self.path)
        except OSError as err:
            log.warning("%s konnte nicht gespeichert werden: %s", self.path.name, err)


class Memory(JsonStore):
    """Fakten und Vorlieben, die Jarvis sich merken soll, getrennt nach Person.

    Jeder Eintrag gehört einer Person (z. B. "maier", "alex") oder dem ganzen Haushalt ("haushalt").
    Eine Person sieht immer nur ihre eigenen Einträge und die des Haushalts."""

    def __init__(self, path: Path):
        super().__init__(path)
        changed = False
        for item in self.items:  # Einträge aus Version 0.5 gehören dem Haushalt
            if not item.get("person"):
                item["person"] = HOUSEHOLD
                changed = True
        if changed:
            self.save()

    @staticmethod
    def _owner(person: str | None) -> str:
        return (person or HOUSEHOLD).strip().lower() or HOUSEHOLD

    def visible(self, person: str | None) -> list[dict]:
        owner = self._owner(person)
        return [m for m in self.items if m.get("person", HOUSEHOLD) in (owner, HOUSEHOLD)]

    def add(self, text: str, source: str = "chat", person: str | None = None) -> dict:
        text = " ".join(str(text).split())[:MAX_MEMORY_LEN]
        if not text:
            raise ValueError("Leerer Eintrag")
        owner = self._owner(person)
        for item in self.items:
            if item.get("person", HOUSEHOLD) == owner and item["text"].lower() == text.lower():
                return item
        if sum(1 for m in self.items if m.get("person", HOUSEHOLD) == owner) >= MAX_MEMORIES:
            raise ValueError(f"Das Gedächtnis ist voll ({MAX_MEMORIES} Einträge). Bitte alte Einträge löschen.")
        item = {"id": uuid.uuid4().hex[:10], "text": text, "created": int(time.time()), "source": source,
                "person": owner}
        self.items.append(item)
        self.save()
        return item

    def replace(self, memory_id: str, text: str, person: str | None = None, source: str = "gelernt") -> dict | None:
        """Ersetzt einen sichtbaren Eintrag (z. B. wenn sich eine Vorliebe geändert hat)."""
        text = " ".join(str(text).split())[:MAX_MEMORY_LEN]
        for m in self.visible(person):
            if m["id"] == memory_id and text:
                m.update({"text": text, "source": source, "created": int(time.time())})
                self.save()
                return m
        return None

    def remove(self, memory_id: str, person: str | None = None) -> bool:
        """Löscht einen Eintrag. Mit person nur, wenn er für diese Person sichtbar ist."""
        allowed = {m["id"] for m in (self.visible(person) if person is not None else self.items)}
        if memory_id not in allowed:
            return False
        self.items = [m for m in self.items if m["id"] != memory_id]
        self.save()
        return True

    def find(self, query: str, person: str | None = None) -> list[dict]:
        q = query.lower().strip()
        pool = self.visible(person) if person is not None else self.items
        return [m for m in pool if q and (q in m["text"].lower() or m["id"] == q)]

    def as_prompt(self, person: str | None = None, names: dict | None = None) -> str:
        items = self.visible(person)
        if not items:
            return "Du hast dir noch nichts gemerkt."
        names = names or {}
        def who(m):
            p = m.get("person", HOUSEHOLD)
            return "Haushalt" if p == HOUSEHOLD else names.get(p, p)
        return "\n".join(f"- [{m['id']}] ({who(m)}) {m['text']}" for m in items)


class Widgets(JsonStore):
    """Eigene Widgets, die Jarvis auf Wunsch im HUD anlegt."""

    def upsert(self, title: str, kind: str, entities: list[str], hours: int = 24) -> dict:
        title = " ".join(str(title).split())[:40]
        if not title:
            raise ValueError("Ein Widget braucht einen Titel")
        if kind not in WIDGET_KINDS:
            raise ValueError(f"Unbekannte Art {kind}, erlaubt: {', '.join(sorted(WIDGET_KINDS))}")
        entities = list(dict.fromkeys(entities))[:MAX_WIDGET_ENTITIES]
        if not entities:
            raise ValueError("Ein Widget braucht mindestens eine Entität")
        if kind == "history":
            entities = entities[:3]
        hours = max(1, min(int(hours or 24), 168))
        for w in self.items:
            if w["title"].lower() == title.lower():
                w.update({"kind": kind, "entities": entities, "hours": hours})
                self.save()
                return w
        if len(self.items) >= MAX_WIDGETS:
            raise ValueError(f"Es gibt schon {MAX_WIDGETS} eigene Widgets. Bitte erst eines entfernen.")
        w = {"id": uuid.uuid4().hex[:10], "title": title, "kind": kind, "entities": entities, "hours": hours,
             "created": int(time.time())}
        self.items.append(w)
        self.save()
        return w

    def remove(self, key: str) -> bool:
        k = key.lower().strip()
        before = len(self.items)
        self.items = [w for w in self.items if w["id"] != key and w["title"].lower() != k]
        if len(self.items) != before:
            self.save()
            return True
        return False

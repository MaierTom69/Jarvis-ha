"""Dauerhafte Ablage für Gedächtnis und eigene Widgets (JSON-Dateien im Add-on-Datenordner)."""
import json
import logging
import os
import time
import uuid
from pathlib import Path

log = logging.getLogger("jarvis.store")

MAX_MEMORIES = 100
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
    """Fakten und Vorlieben, die Jarvis sich merken soll. Für den Nutzer jederzeit sichtbar und löschbar."""

    def add(self, text: str, source: str = "chat") -> dict:
        text = " ".join(str(text).split())[:MAX_MEMORY_LEN]
        if not text:
            raise ValueError("Leerer Eintrag")
        for item in self.items:
            if item["text"].lower() == text.lower():
                return item
        if len(self.items) >= MAX_MEMORIES:
            raise ValueError(f"Das Gedächtnis ist voll ({MAX_MEMORIES} Einträge). Bitte alte Einträge löschen.")
        item = {"id": uuid.uuid4().hex[:10], "text": text, "created": int(time.time()), "source": source}
        self.items.append(item)
        self.save()
        return item

    def remove(self, memory_id: str) -> bool:
        before = len(self.items)
        self.items = [m for m in self.items if m["id"] != memory_id]
        if len(self.items) != before:
            self.save()
            return True
        return False

    def find(self, query: str) -> list[dict]:
        q = query.lower().strip()
        return [m for m in self.items if q and (q in m["text"].lower() or m["id"] == q)]

    def as_prompt(self) -> str:
        if not self.items:
            return "Du hast dir noch nichts gemerkt."
        return "\n".join(f"- [{m['id']}] {m['text']}" for m in self.items)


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

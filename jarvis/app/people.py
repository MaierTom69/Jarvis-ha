"""Personen im Haushalt: wer spricht gerade, wie heißt die Person, wohin gehen ihre Push-Nachrichten."""
from __future__ import annotations

import logging

log = logging.getLogger("jarvis.people")

HOUSEHOLD = "haushalt"


def parse_pairs(values) -> dict[str, str]:
    """Liest Optionen der Form "schlüssel=wert" (oder "schlüssel: wert") in ein Wörterbuch."""
    out: dict[str, str] = {}
    for raw in values or []:
        text = str(raw)
        sep = "=" if "=" in text else (":" if ":" in text else None)
        if not sep:
            continue
        key, val = text.split(sep, 1)
        if key.strip() and val.strip():
            out[key.strip().lower()] = val.strip()
    return out


class People:
    def __init__(self, ha, opts: dict):
        self.ha = ha
        # Option device_persons: "<device_id oder Satelliten-Entität>=<person>", z. B. für ein Voice-Gerät im Bad
        self.device_persons = parse_pairs(opts.get("device_persons"))
        # Option notify_targets: "<person>=<notify-Dienst>", überschreibt die automatische Zuordnung
        self.notify_override = parse_pairs(opts.get("notify_targets"))

    # ---------- Personen ----------
    def persons(self) -> dict[str, dict]:
        """person-Kürzel (Objekt-ID von person.*) -> Name, user_id, Geräte-Tracker."""
        out = {}
        for eid, st in self.ha.states.items():
            if not eid.startswith("person."):
                continue
            a = st.get("attributes") or {}
            key = eid.split(".", 1)[1]
            out[key] = {"entity_id": eid, "name": a.get("friendly_name") or key, "user_id": a.get("user_id"),
                        "trackers": a.get("device_trackers") or [], "state": st.get("state")}
        return out

    def names(self) -> dict[str, str]:
        return {k: v["name"] for k, v in self.persons().items()}

    def name(self, person: str | None) -> str:
        if not person or person == HOUSEHOLD:
            return "Haushalt"
        return self.names().get(person, person)

    def from_user(self, user_id: str | None) -> str | None:
        if not user_id:
            return None
        for key, p in self.persons().items():
            if p["user_id"] and p["user_id"] == user_id:
                return key
        return None

    def from_device(self, *ids: str | None) -> str | None:
        for i in ids:
            if i and i.lower() in self.device_persons:
                return self.device_persons[i.lower()]
        return None

    def resolve(self, user_id: str | None = None, device_id: str | None = None,
                satellite_id: str | None = None) -> str | None:
        """Fester Geräte-Eintrag schlägt den Benutzer (ein gemeinsames Wandtablet ist mit einem Konto angemeldet)."""
        return self.from_device(device_id, satellite_id) or self.from_user(user_id)

    def match(self, text: str | None) -> str | None:
        """Findet eine Person über Namen oder Kürzel ("Alex", "alex", "person.alex", "mir")."""
        if not text:
            return None
        t = text.strip().lower().removeprefix("person.")
        for key, p in self.persons().items():
            if t in (key, p["name"].lower()) or p["name"].lower().startswith(t):
                return key
        return None

    # ---------- Push ----------
    def notify_service(self, person: str, services: set[str]) -> str | None:
        """Notify-Dienst (ohne "notify.") für eine Person, sonst None.

        Reihenfolge: Option notify_targets, dann die Handys aus den Geräte-Trackern der Person
        (device_tracker.iphone_von_thomas -> notify.mobile_app_iphone_von_thomas)."""
        if person in self.notify_override:
            return self.notify_override[person].removeprefix("notify.")
        p = self.persons().get(person)
        if not p:
            return None
        for tracker in p["trackers"]:
            obj = tracker.split(".", 1)[-1]
            cand = f"mobile_app_{obj}"
            if cand in services:
                return cand
        return None

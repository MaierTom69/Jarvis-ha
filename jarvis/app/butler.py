"""Proaktiver Butler: Jarvis meldet sich selbst, wenn im Haus etwas passiert.

Regeln laufen ohne Gemini. Nur die Klingel-Regel schaut sich das Kamerabild an (ein Gemini-Aufruf).
Ruhezeiten: dann nur Push, außer bei Warnungen. Dazu ein Limit pro Stunde."""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from datetime import datetime, timedelta

from store import JsonStore

log = logging.getLogger("jarvis.butler")

RULES = {
    "klingel": {"name": "Klingel-Durchsage mit Kamerabild", "default": True, "urgent": True,
                "hint": "Sagt beim Klingeln in der Küche, wer vor der Tür steht (Kamerabild)."},
    "willkommen": {"name": "Begrüßung an der Haustür", "default": True,
                   "hint": "Gesichtserkennung am Eingang, nur wenn die Person vorher weg war."},
    "nina": {"name": "NINA-Warnungen", "default": True, "urgent": True,
             "hint": "Neue Warnung: Durchsage und Push, auch in der Ruhezeit."},
    "frost": {"name": "Fenster offen bei Frost", "default": True,
              "hint": "Durchsage und Push, wenn ein Fenster oder eine Tür länger offen ist und es draußen friert."},
    "ungewoehnlich": {"name": "Tür/Fenster zu ungewohnter Zeit", "default": True,
                      "hint": "Push, wenn ein Kontakt zu einer Stunde öffnet, die es in 3 Wochen nie gab."},
    "waesche": {"name": "Wäsche und Trockner fertig", "default": False,
                "hint": "Aus, weil die Automationen „Waschmaschine/Trockner fertig“ das schon melden."},
}
DOORBELL = "binary_sensor.eingang_besucher"
FACE = "input_text.eingang_erkannte_person"
APPLIANCES = {"input_boolean.waschmaschine_lauft": "Die Waschmaschine ist fertig.",
              "binary_sensor.trockner_lauft": "Der Trockner ist fertig."}
OUTDOOR_CANDIDATES = ("sensor.gw2000a_outdoor_temperature",)
NO_FACE = {"", "unknown", "unbekannt", "unavailable", "none", "-"}
FROST_BELOW = 2.0          # °C
FROST_OPEN_MIN = 15        # Minuten offen
WELCOME_GAP = 6 * 3600     # höchstens alle 6 Stunden pro Person
BASELINE_DAYS = 21
BASELINE_MIN_EVENTS = 10   # erst ab so vielen Öffnungen im Lernzeitraum melden
DOORBELL_PROMPT = ("Gerade hat jemand an der Haustür geklingelt. Beschreibe in einem kurzen deutschen Satz, wer "
                   "oder was vor der Tür zu sehen ist (z. B. Paketbote mit Paket, Kind, zwei Erwachsene). Keine "
                   "Vermutungen über Namen. Ist niemand zu sehen, sag genau: niemand zu sehen.")


def parse_quiet(value: str | None) -> tuple[int, int] | None:
    """'22-7' oder '22:00-07:00' -> (Startminute, Endminute) des Tages."""
    value = str(value or "").strip()
    if not value or "-" not in value:
        return None
    try:
        parts = []
        for p in value.split("-", 1):
            h, _, m = p.strip().partition(":")
            parts.append(int(h) * 60 + int(m or 0))
        return parts[0] % 1440, parts[1] % 1440
    except ValueError:
        return None


def in_quiet(quiet: tuple[int, int] | None, now: datetime) -> bool:
    if not quiet:
        return False
    start, end = quiet
    minute = now.hour * 60 + now.minute
    return start <= minute < end if start <= end else (minute >= start or minute < end)


def opening_hours(rows: list[dict]) -> tuple[set[int], int]:
    """Aus einem Verlauf: Stunden, in denen der Kontakt geöffnet wurde, und die Zahl der Öffnungen."""
    hours, count, prev = set(), 0, None
    for r in rows:
        s = r.get("state")
        ts = r.get("last_changed") or r.get("last_updated")
        if s == "on" and prev != "on" and ts:
            try:
                hours.add(datetime.fromisoformat(ts).astimezone().hour)
                count += 1
            except ValueError:
                pass
        prev = s
    return hours, count


class RuleStore(JsonStore):
    """Einträge: {id, enabled}."""

    def enabled(self, rid: str) -> bool:
        hit = next((r for r in self.items if r.get("id") == rid), None)
        return bool(hit["enabled"]) if hit else bool(RULES[rid]["default"])

    def set(self, rid: str, enabled: bool):
        self.items = [r for r in self.items if r.get("id") != rid] + [{"id": rid, "enabled": bool(enabled)}]
        self.save()


class Butler:
    def __init__(self, ha, opts: dict, data_dir, speakers, skills, people, quota, on_change=None):
        self.ha = ha
        self.speakers = speakers
        self.skills = skills
        self.people = people
        self.quota = quota
        self.on_change = on_change or (lambda: None)
        self.rules = RuleStore(data_dir / "butler.json")
        self.quiet = parse_quiet(opts.get("quiet_hours", "22:00-07:00"))
        self.max_per_hour = max(1, int(opts.get("butler_max_per_hour") or 6))
        self.speaker = (opts.get("butler_speaker") or "").strip() or None
        self.doorbell_speaker = (opts.get("butler_doorbell_speaker") or "media_player.kuche").strip() or None
        self.doorbell_volume = opts.get("butler_doorbell_volume", 60)
        self.push_persons = [p.strip().removeprefix("person.") for p in (opts.get("butler_push_persons") or ["maier"])
                             if p and p.strip()]
        self.camera = (opts.get("camera_entity") or "camera.eingang").strip()
        self.window_opt = [e for e in (opts.get("butler_windows") or []) if e]
        self.outdoor_opt = (opts.get("outdoor_temp_entity") or "").strip() or None
        self.last: dict[str, str | None] = {}
        self.sent: deque = deque()            # Zeitpunkte der Meldungen (Limit pro Stunde)
        self.recent: deque = deque(maxlen=15)  # für das HUD
        self.cooldown: dict[str, float] = {}
        self.frost_store = JsonStore(data_dir / "butler_frost.json")  # schon gemeldet, überlebt Neustarts
        self.frost_done: set[str] = {str(e) for e in self.frost_store.items}
        self.baseline: dict[str, tuple[set[int], int]] = {}
        self.baseline_at = 0.0
        self._watched: set[str] = set()
        self._windows: set[str] = set()

    # ---------- Auswahl der Entitäten ----------
    def windows(self) -> list[str]:
        if self.window_opt:
            return [e for e in self.window_opt if e in self.ha.states]
        out = []
        for eid, st in self.ha.states.items():
            if not eid.startswith("binary_sensor."):
                continue
            a = st.get("attributes") or {}
            name = str(a.get("friendly_name") or "").lower()
            if a.get("device_class") == "window" or (a.get("device_class") in ("door", "opening") and "fenster" in name):
                out.append(eid)
        return sorted(out)

    def outdoor(self) -> float | None:
        for eid in [self.outdoor_opt, *OUTDOOR_CANDIDATES]:
            st = self.ha.states.get(eid or "")
            if st:
                try:
                    return float(st.get("state"))
                except (TypeError, ValueError):
                    continue
        return None

    def watched(self) -> set[str]:
        nina = {e for e in self.ha.states if e.startswith("binary_sensor.nina_warning")}
        self._windows = set(self.windows())
        return {DOORBELL, FACE, *APPLIANCES, *nina, *self._windows}

    def describe(self) -> dict:
        return {"rules": [{"id": rid, "name": r["name"], "hint": r["hint"], "enabled": self.rules.enabled(rid)}
                          for rid, r in RULES.items()],
                "recent": list(self.recent)[::-1], "quiet": self.quiet is not None and in_quiet(self.quiet, self.ha.now())}

    def set_rule(self, rid: str, enabled: bool) -> bool:
        if rid not in RULES:
            return False
        self.rules.set(rid, enabled)
        self.on_change()
        return True

    # ---------- Ereignisse ----------
    def on_state(self, entity_id: str):
        """Rückruf aus ha.py bei jeder Zustandsänderung ("*" = alles neu geladen)."""
        if entity_id == "*":
            self._watched = self.watched()
            for eid in self._watched:
                self.last[eid] = (self.ha.states.get(eid) or {}).get("state")
            return
        if entity_id not in self._watched:
            return
        old = self.last.get(entity_id)
        new = (self.ha.states.get(entity_id) or {}).get("state")
        self.last[entity_id] = new
        if old is None or old == new or old in ("unavailable", "unknown"):
            return  # erster Wert nach dem Start oder Gerät kommt nur wieder
        try:
            self._dispatch(entity_id, old, new)
        except Exception:  # noqa: BLE001
            log.exception("Butler-Regel fehlgeschlagen")

    def _dispatch(self, eid: str, old, new):
        if eid == DOORBELL and new == "on" and self.rules.enabled("klingel"):
            asyncio.create_task(self._doorbell())
        elif eid == FACE and str(new).strip().lower() not in NO_FACE and self.rules.enabled("willkommen"):
            asyncio.create_task(self._welcome(str(new).strip()))
        elif eid.startswith("binary_sensor.nina_warning") and new == "on" and self.rules.enabled("nina"):
            attrs = (self.ha.states.get(eid) or {}).get("attributes") or {}
            text = attrs.get("headline") or attrs.get("title") or "Es gibt eine neue amtliche Warnung."
            asyncio.create_task(self.deliver("nina", f"Achtung, Warnung: {text}", via="both", urgent=True))
        elif eid in APPLIANCES and old == "on" and new == "off" and self.rules.enabled("waesche"):
            asyncio.create_task(self.deliver("waesche", APPLIANCES[eid], via="speaker"))
        elif eid in self._windows:
            if new == "off" and eid in self.frost_done:
                self.frost_done.discard(eid)
                self._save_frost()
            elif new == "on" and self.rules.enabled("ungewoehnlich"):
                self._unusual(eid)

    async def _doorbell(self):
        """Klingeln: sofort sagen, wer vor der Tür steht. Nur ohne Kamerabeschreibung kommt ein kurzer Hinweis."""
        if not self._cool("klingel", 30):
            return
        bell = {"speaker": self.doorbell_speaker, "volume": self.doorbell_volume, "urgent": True}
        desc = ""
        if self.quota is not None and self.quota.exhausted():
            log.info("Klingel: Gemini-Kontingent erschöpft, keine Kamerabeschreibung")
        else:
            try:
                desc = (await self.skills.describe_camera(self.camera, DOORBELL_PROMPT, prompt_is_full=True))
            except Exception as err:  # noqa: BLE001
                log.warning("Klingel: Kamerabild nicht auswertbar: %s", err)
        desc = desc.strip().rstrip(".")
        if not desc:
            text = "Es klingelt an der Haustür."
        elif "niemand zu sehen" in desc.lower():
            text = "Es hat geklingelt, vor der Tür ist aber niemand zu sehen."
        else:
            text = f"An der Tür: {desc}."
        await self.deliver("klingel", text, via="speaker", **bell)

    async def _welcome(self, name: str):
        person = self.people.match(name) if self.people else None
        if not person or not self._cool(f"willkommen:{person}", WELCOME_GAP):
            return
        st = self.ha.states.get(f"person.{person}") or {}
        changed = st.get("last_changed")
        recently_home = False
        if st.get("state") == "home" and changed:
            try:
                recently_home = (self.ha.now() - datetime.fromisoformat(changed)).total_seconds() < 15 * 60
            except ValueError:
                pass
        if st.get("state") == "home" and not recently_home:
            self.cooldown.pop(f"willkommen:{person}", None)
            return  # war schon zu Hause: kein Kommen, sondern Gehen oder Vorbeilaufen
        await self.deliver("willkommen", f"Willkommen zu Hause, {self.people.name(person)}.", via="speaker",
                           quiet_ok=False)

    def _unusual(self, eid: str):
        hours, count = self.baseline.get(eid, (set(), 0))
        if count < BASELINE_MIN_EVENTS:
            return
        now = self.ha.now()
        if now.hour in hours:
            return
        if not self._cool(f"ungewoehnlich:{eid}", 3600):
            return
        asyncio.create_task(self.deliver(
            "ungewoehnlich", f"{self.ha.name(eid)} wurde um {now:%H:%M} Uhr geöffnet. Um diese Uhrzeit war das in "
                             f"den letzten {BASELINE_DAYS} Tagen nie der Fall.", via="push"))

    def _cool(self, key: str, seconds: float) -> bool:
        now = time.time()
        if now - self.cooldown.get(key, 0) < seconds:
            return False
        self.cooldown[key] = now
        return True

    # ---------- Zustellung ----------
    async def deliver(self, rid: str, text: str, via: str = "push", urgent: bool = False, quiet_ok: bool = True,
                      speaker: str | None = None, volume: int | None = None):
        """Durchsage und/oder Push (nur an butler_push_persons). In der Ruhezeit nur Push, außer bei urgent."""
        now = time.time()
        while self.sent and now - self.sent[0] > 3600:
            self.sent.popleft()
        if not urgent and len(self.sent) >= self.max_per_hour:
            log.info("Butler: Limit von %d Meldungen pro Stunde erreicht, verworfen: %s", self.max_per_hour, text[:60])
            return
        quiet = in_quiet(self.quiet, self.ha.now())
        if quiet and not urgent and via in ("speaker", "both"):
            if not quiet_ok:
                return  # z. B. Begrüßung: nachts lieber gar nicht
            via = "push"
        self.sent.append(now)
        done = []
        if via in ("speaker", "both"):
            try:
                await self.speakers.announce(text, speaker or self.speaker, volume=volume)
                done.append("Durchsage")
            except Exception as err:  # noqa: BLE001
                log.warning("Butler-Durchsage fehlgeschlagen: %s", err)
                via = "push" if via == "speaker" else via
        if via in ("push", "both"):
            for person in self.push_persons:
                try:
                    await self.skills.notify(person, text, "Jarvis")
                    done.append(f"Push {self.people.name(person)}")
                except LookupError:
                    pass
                except Exception as err:  # noqa: BLE001
                    log.warning("Butler-Push an %s fehlgeschlagen: %s", person, err)
        log.info("Butler (%s): %s → %s", rid, text[:80], ", ".join(done) or "nicht zugestellt")
        self.recent.append({"t": int(now), "rule": rid, "text": text, "via": ", ".join(done) or "nicht zugestellt"})
        self.on_change()

    # ---------- Zeitgesteuert ----------
    async def loop(self):
        await self.ha.connected.wait()
        self.on_state("*")
        while True:
            try:
                self._watched = self.watched()
                await self._frost_check()
                if time.time() - self.baseline_at > 86400:
                    await self._learn_baseline()
            except Exception:  # noqa: BLE001
                log.exception("Butler-Prüfung fehlgeschlagen")
            await asyncio.sleep(60)

    async def _frost_check(self):
        if not self.rules.enabled("frost"):
            return
        temp = self.outdoor()
        if temp is None or temp >= FROST_BELOW:
            return
        now = self.ha.now()
        for eid in self.windows():
            st = self.ha.states.get(eid) or {}
            if st.get("state") != "on" or eid in self.frost_done:
                continue
            try:
                opened = datetime.fromisoformat(st.get("last_changed"))
            except (TypeError, ValueError):
                continue
            minutes = (now - opened).total_seconds() / 60
            if minutes >= FROST_OPEN_MIN:
                self.frost_done.add(eid)
                self._save_frost()
                await self.deliver("frost", f"{self.ha.name(eid)} ist seit {int(minutes)} Minuten offen, draußen "
                                            f"hat es {temp:.1f} Grad.", via="both")

    def _save_frost(self):
        self.frost_store.items = sorted(self.frost_done)
        self.frost_store.save()

    async def _learn_baseline(self):
        self.baseline_at = time.time()
        for eid in self.windows():
            try:
                rows = await self.ha.history(eid, BASELINE_DAYS * 24)
            except Exception as err:  # noqa: BLE001
                log.info("Verlauf von %s nicht lesbar: %s", eid, err)
                continue
            self.baseline[eid] = opening_hours(rows)
            await asyncio.sleep(1)
        log.info("Butler: Öffnungszeiten gelernt für %d Kontakte", len(self.baseline))

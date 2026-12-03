"""Baut die Daten für das HUD aus Home Assistant und dem Raspberry Pi zusammen."""
import logging
import os
import shutil
import time
from datetime import datetime, timedelta

log = logging.getLogger("jarvis.dashboard")

FAVORITE_DOMAINS = ["lock", "light", "climate", "cover", "switch", "fan"]
WEATHER_DE = {
    "clear-night": "klar", "cloudy": "bewölkt", "exceptional": "Unwetter", "fog": "Nebel", "hail": "Hagel",
    "lightning": "Gewitter", "lightning-rainy": "Gewitter mit Regen", "partlycloudy": "teils bewölkt",
    "pouring": "Starkregen", "rainy": "Regen", "snowy": "Schnee", "snowy-rainy": "Schneeregen",
    "sunny": "sonnig", "windy": "windig", "windy-variant": "windig, bewölkt",
}
STATE_DE = {
    "on": "an", "off": "aus", "locked": "abgeschlossen", "unlocked": "aufgeschlossen", "locking": "schließt ab",
    "unlocking": "schließt auf", "jammed": "blockiert", "open": "offen", "closed": "geschlossen",
    "opening": "öffnet", "closing": "schließt", "heat": "heizt", "cool": "kühlt", "auto": "automatisch",
    "unavailable": "nicht erreichbar", "unknown": "unbekannt", "playing": "spielt", "paused": "pausiert",
    "idle": "bereit",
}


class SystemStats:
    """Liest CPU, RAM, Temperatur und Laufzeit direkt vom Host-Kernel."""

    def __init__(self):
        self._last = None

    def _cpu(self):
        try:
            with open("/proc/stat") as f:
                vals = [int(x) for x in f.readline().split()[1:]]
            idle, total = vals[3] + vals[4], sum(vals)
            prev, self._last = self._last, (idle, total)
            if not prev or total == prev[1]:
                return None
            return round(100 * (1 - (idle - prev[0]) / (total - prev[1])))
        except OSError:
            return None

    @staticmethod
    def _mem():
        try:
            info = {}
            with open("/proc/meminfo") as f:
                for line in f:
                    k, v = line.split(":", 1)
                    info[k] = int(v.split()[0])
            return round(100 * (1 - info["MemAvailable"] / info["MemTotal"]))
        except (OSError, KeyError, ValueError):
            return None

    @staticmethod
    def _temp():
        try:
            with open("/sys/class/thermal/thermal_zone0/temp") as f:
                return round(int(f.read().strip()) / 1000)
        except (OSError, ValueError):
            return None

    @staticmethod
    def _uptime():
        try:
            with open("/proc/uptime") as f:
                sec = int(float(f.read().split()[0]))
            d, rest = divmod(sec, 86400)
            return f"{d} T {rest // 3600} h" if d else f"{rest // 3600} h {rest % 3600 // 60} min"
        except (OSError, ValueError):
            return None

    @staticmethod
    def _disk():
        try:
            u = shutil.disk_usage("/data" if os.path.isdir("/data") else "/")
            return round(100 * u.used / u.total)
        except OSError:
            return None

    def read(self) -> dict:
        return {"cpu": self._cpu(), "ram": self._mem(), "temp": self._temp(), "disk": self._disk(),
                "uptime": self._uptime()}


def _fmt_num(value, digits=1):
    try:
        return round(float(value), digits)
    except (TypeError, ValueError):
        return None


class Dashboard:
    def __init__(self, ha, opts: dict, widgets=None):
        self.ha = ha
        self.opts = opts
        self.widgets = widgets
        self.advisor = None
        self._hist: dict[str, dict] = {}
        self.sys = SystemStats()
        self._sys_cache = self.sys.read()
        self._cal = {"t": 0, "data": []}
        self._energy = {"t": 0, "data": None}
        self._relevant: set[str] = set()

    # Welche Entitäten das HUD gerade zeigt (für gezielte Updates)
    def is_relevant(self, entity_id: str) -> bool:
        return entity_id == "*" or entity_id in self._relevant

    def refresh_system(self):
        self._sys_cache = self.sys.read()

    def _first(self, domain: str, option: str) -> str | None:
        eid = (self.opts.get(option) or "").strip()
        if eid and eid in self.ha.states:
            return eid
        return next((e for e in sorted(self.ha.states) if e.startswith(domain + ".")), None)

    def weather(self):
        eid = self._first("weather", "weather_entity")
        if not eid:
            return None
        st = self.ha.states[eid]
        a = st.get("attributes") or {}
        self._relevant.add(eid)
        return {"condition": WEATHER_DE.get(st.get("state"), st.get("state")),
                "temperature": _fmt_num(a.get("temperature")), "unit": a.get("temperature_unit", "°C")}

    def rooms(self):
        temps, hums = {}, {}
        for eid, st in self.ha.states.items():
            if not eid.startswith("sensor."):
                continue
            a = st.get("attributes") or {}
            area = self.ha.entity_area.get(eid)
            if not area or _fmt_num(st.get("state")) is None:
                continue
            dc = a.get("device_class")
            if dc == "temperature" and area not in temps:
                temps[area] = eid
            elif dc == "humidity" and area not in hums:
                hums[area] = eid
        out = []
        for area, eid in temps.items():
            self._relevant.add(eid)
            item = {"name": self.ha.areas.get(area, area),
                    "temp": _fmt_num(self.ha.states[eid]["state"]),
                    "unit": (self.ha.states[eid].get("attributes") or {}).get("unit_of_measurement", "°C")}
            if area in hums:
                self._relevant.add(hums[area])
                item["humidity"] = _fmt_num(self.ha.states[hums[area]]["state"], 0)
            out.append(item)
        return sorted(out, key=lambda r: r["name"])[:8]

    def favorites(self):
        chosen = [e for e in (self.opts.get("favorite_entities") or []) if e in self.ha.states]
        if not chosen:
            respect = bool(self.opts.get("respect_exposed_entities", True))
            pool = [e for e in self.ha.states if self.ha.is_visible(e, respect)]
            for dom in FAVORITE_DOMAINS:
                chosen += sorted(e for e in pool if e.startswith(dom + "."))
                if len(chosen) >= 10:
                    break
            chosen = chosen[:10]
        items = []
        for eid in chosen:
            self._relevant.add(eid)
            st = self.ha.states[eid]
            dom, state = eid.split(".")[0], st.get("state")
            a = st.get("attributes") or {}
            detail = STATE_DE.get(state, state)
            if dom == "light" and state == "on":
                parts = []
                if a.get("brightness") is not None:
                    parts.append(f"{round(a['brightness'] / 2.55)} %")
                if a.get("color_temp_kelvin"):
                    parts.append(f"{a['color_temp_kelvin']} K")
                detail = " · ".join(parts) or "an"
            elif dom == "climate":
                cur, tgt = a.get("current_temperature"), a.get("temperature")
                detail = " · ".join(x for x in [f"{cur} °C".replace(".", ",") if cur is not None else "",
                                                 f"Ziel {tgt} °C".replace(".", ",") if tgt is not None else "",
                                                 STATE_DE.get(state, state)] if x)
            elif dom == "cover" and a.get("current_position") is not None:
                detail = f"{STATE_DE.get(state, state)} · {a['current_position']} %"
            on = state in ("on", "locked", "open", "heat", "cool", "auto", "heat_cool", "playing")
            items.append({"entity_id": eid, "name": self.ha.name(eid), "domain": dom, "state": state,
                          "detail": detail, "on": on, "available": state not in ("unavailable", "unknown"),
                          "needs_approval": dom in ("lock", "alarm_control_panel")})
        return items

    async def calendar(self):
        eid = self._first("calendar", "calendar_entity")
        if not eid:
            return []
        if time.time() - self._cal["t"] < 300:
            return self._cal["data"]
        now = datetime.now().astimezone()
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + timedelta(days=1)
        try:
            events = await self.ha.rest_get(f"/calendars/{eid}", {"start": start.isoformat(), "end": end.isoformat()})
            data = []
            for ev in events[:6]:
                s = ev.get("start", {})
                when = "ganztägig"
                if "dateTime" in s:
                    when = datetime.fromisoformat(s["dateTime"]).astimezone().strftime("%H:%M")
                data.append({"time": when, "title": ev.get("summary", "Termin")})
            self._cal = {"t": time.time(), "data": data}
        except Exception as err:  # noqa: BLE001
            log.info("Kalender nicht lesbar: %s", err)
            self._cal = {"t": time.time(), "data": []}
        return self._cal["data"]

    async def energy(self):
        eid = (self.opts.get("energy_entity") or "").strip()
        if not eid or eid not in self.ha.states:
            return None
        self._relevant.add(eid)
        st = self.ha.states[eid]
        unit = (st.get("attributes") or {}).get("unit_of_measurement", "")
        if time.time() - self._energy["t"] > 600:
            start = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
            hours = [None] * 24
            try:
                hist = await self.ha.rest_get(f"/history/period/{start.isoformat()}",
                                              {"filter_entity_id": eid, "minimal_response": "",
                                               "no_attributes": ""})
                for row in (hist[0] if hist else []):
                    v = _fmt_num(row.get("state"), 2)
                    ts = row.get("last_changed") or row.get("last_updated")
                    if v is None or not ts:
                        continue
                    h = datetime.fromisoformat(ts).astimezone().hour
                    hours[h] = v
            except Exception as err:  # noqa: BLE001
                log.info("Energieverlauf nicht lesbar: %s", err)
            self._energy = {"t": time.time(), "data": hours}
        return {"name": self.ha.name(eid), "value": _fmt_num(st.get("state"), 2), "unit": unit,
                "hours": self._energy["data"]}

    def satellites(self):
        out = []
        for eid in sorted(e for e in self.ha.states if e.startswith("assist_satellite.")):
            self._relevant.add(eid)
            st = self.ha.states[eid].get("state")
            out.append({"entity_id": eid, "name": self.ha.name(eid), "area": self.ha.area_name(eid), "state": st})
        return out

    def _item(self, eid: str) -> dict:
        st = self.ha.states.get(eid)
        if not st:
            return {"entity_id": eid, "name": eid, "state": "fehlt", "available": False}
        self._relevant.add(eid)
        a = st.get("attributes") or {}
        state = st.get("state")
        dom = eid.split(".")[0]
        return {"entity_id": eid, "name": self.ha.name(eid), "domain": dom, "state": state,
                "text": STATE_DE.get(state, state), "unit": a.get("unit_of_measurement", ""),
                "value": _fmt_num(state, 2), "available": state not in ("unavailable", "unknown"),
                "on": state in ("on", "locked", "open", "heat", "cool", "auto", "heat_cool", "playing"),
                "needs_approval": dom in ("lock", "alarm_control_panel")}

    async def _history(self, eid: str, hours: int) -> list:
        key = f"{eid}:{hours}"
        cached = self._hist.get(key)
        if cached and time.time() - cached["t"] < 300:
            return cached["data"]
        start = datetime.now().astimezone() - timedelta(hours=hours)
        points = []
        try:
            hist = await self.ha.rest_get(f"/history/period/{start.isoformat()}",
                                          {"filter_entity_id": eid, "minimal_response": "", "no_attributes": ""})
            for row in (hist[0] if hist else []):
                v = _fmt_num(row.get("state"), 2)
                ts = row.get("last_changed") or row.get("last_updated")
                if v is not None and ts:
                    points.append([int(datetime.fromisoformat(ts).timestamp()), v])
        except Exception as err:  # noqa: BLE001
            log.info("Verlauf für %s nicht lesbar: %s", eid, err)
        # auf höchstens 120 Punkte ausdünnen
        if len(points) > 120:
            step = len(points) / 120
            points = [points[int(i * step)] for i in range(120)] + [points[-1]]
        self._hist[key] = {"t": time.time(), "data": points}
        return points

    async def custom_widgets(self) -> list:
        if not self.widgets:
            return []
        out = []
        for w in self.widgets.items:
            items = [self._item(e) for e in w["entities"]]
            entry = {"id": w["id"], "title": w["title"], "kind": w["kind"], "items": items, "hours": w.get("hours", 24)}
            if w["kind"] == "history":
                entry["series"] = [{"name": it["name"], "unit": it.get("unit", ""),
                                    "points": await self._history(it["entity_id"], w.get("hours", 24))} for it in items]
            out.append(entry)
        return out

    async def snapshot(self, brain) -> dict:
        self._relevant = set()
        return {
            "status": {"ha": self.ha.connected.is_set(), "gemini": brain.ready, "model": brain.model,
                       "name": brain.name},
            "weather": self.weather(),
            "rooms": self.rooms(),
            "favorites": self.favorites(),
            "system": self._sys_cache,
            "calendar": await self.calendar(),
            "energy": await self.energy(),
            "satellites": self.satellites(),
            "widgets": await self.custom_widgets(),
            "memory": [],  # pro Person, ergänzt main.py (personal)
            "advisor": self.advisor.summary() if self.advisor else None,
        }

"""Wettervorhersage für beliebige Orte über Open-Meteo (kostenlos, ohne Schlüssel).

Für das Wetter zu Hause nutzt Jarvis die Wetter-Entität aus Home Assistant; dieses Modul ist für Reisen und
Ausflüge ("Wie wird das Wetter am Wochenende in Krumau?")."""
from __future__ import annotations

import logging
from datetime import date

import aiohttp

log = logging.getLogger("jarvis.weather")

GEO_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
MAX_DAYS = 16
TIMEOUT = aiohttp.ClientTimeout(total=15)

# WMO-Wettercodes, zusammengefasst
WMO = {
    0: "klar", 1: "überwiegend klar", 2: "teils bewölkt", 3: "bedeckt", 45: "Nebel", 48: "Raureifnebel",
    51: "leichter Niesel", 53: "Niesel", 55: "starker Niesel", 56: "gefrierender Niesel", 57: "gefrierender Niesel",
    61: "leichter Regen", 63: "Regen", 65: "starker Regen", 66: "gefrierender Regen", 67: "gefrierender Regen",
    71: "leichter Schneefall", 73: "Schneefall", 75: "starker Schneefall", 77: "Schneegriesel",
    80: "Regenschauer", 81: "Regenschauer", 82: "heftige Regenschauer", 85: "Schneeschauer", 86: "Schneeschauer",
    95: "Gewitter", 96: "Gewitter mit Hagel", 99: "Gewitter mit Hagel",
}
WEEKDAYS = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]


def pick_place(results: list[dict]) -> dict | None:
    """Nimmt den bevölkerungsreichsten Treffer, damit "Krumau" Český Krumlov findet und nicht ein Weiler."""
    if not results:
        return None
    return max(results, key=lambda r: r.get("population") or 0)


def summarize(daily: dict, start: date | None = None, end: date | None = None) -> list[dict]:
    """Macht aus der Open-Meteo-Antwort eine kurze Liste pro Tag, auf den gewünschten Zeitraum begrenzt."""
    out = []
    keys = ("weather_code", "temperature_2m_max", "temperature_2m_min", "precipitation_probability_max",
            "precipitation_sum", "wind_speed_10m_max")
    for i, day in enumerate(daily.get("time") or []):
        d = date.fromisoformat(day)
        if (start and d < start) or (end and d > end):
            continue
        v = {k: (daily.get(k) or [None] * (i + 1))[i] for k in keys}
        out.append({
            "tag": f"{WEEKDAYS[d.weekday()]} {d.strftime('%d.%m.')}",
            "wetter": WMO.get(v["weather_code"], "unbekannt"),
            "max_c": _r(v["temperature_2m_max"]), "min_c": _r(v["temperature_2m_min"]),
            "regen_wahrscheinlichkeit_pct": v["precipitation_probability_max"],
            "niederschlag_mm": _r(v["precipitation_sum"]), "wind_max_kmh": _r(v["wind_speed_10m_max"]),
        })
    return out


def _r(x):
    return round(x) if isinstance(x, (int, float)) else x


async def forecast(place: str, start: date | None = None, end: date | None = None,
                   session: aiohttp.ClientSession | None = None) -> dict:
    own = session is None
    session = session or aiohttp.ClientSession(timeout=TIMEOUT)
    try:
        async with session.get(GEO_URL, params={"name": place, "count": 5, "language": "de"}) as r:
            r.raise_for_status()
            hit = pick_place((await r.json()).get("results") or [])
        if not hit:
            return {"error": f"Ort {place} nicht gefunden"}
        params = {"latitude": hit["latitude"], "longitude": hit["longitude"], "timezone": "auto",
                  "forecast_days": MAX_DAYS,
                  "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,"
                           "precipitation_sum,wind_speed_10m_max"}
        async with session.get(FORECAST_URL, params=params) as r:
            r.raise_for_status()
            daily = (await r.json()).get("daily") or {}
        ort = ", ".join(x for x in (hit.get("name"), hit.get("admin1"), hit.get("country")) if x)
        return {"ort": ort, "tage": summarize(daily, start, end), "quelle": "Open-Meteo"}
    finally:
        if own:
            await session.close()

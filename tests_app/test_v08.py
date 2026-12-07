"""Tests für 0.8: Wetter an anderen Orten, Web-Suche ohne Wunschliste."""
import asyncio
from datetime import date, datetime

import skills
import weather
from skills import WEB_FALLBACK, Skills

DAILY = {"time": ["2026-12-11", "2026-12-12", "2026-12-13"],
         "weather_code": [3, 71, 99], "temperature_2m_max": [2.4, -0.6, 1.0],
         "temperature_2m_min": [-3.2, -5.5, -2.0], "precipitation_probability_max": [10, 80, 40],
         "precipitation_sum": [0.0, 4.26, 1.0], "wind_speed_10m_max": [12.3, 20.0, 8.0]}


def test_pick_place_prefers_population():
    hits = [{"name": "Krumau", "population": 0}, {"name": "Český Krumlov", "population": 13000}]
    assert weather.pick_place(hits)["name"] == "Český Krumlov"
    assert weather.pick_place([]) is None


def test_summarize_limits_range_and_translates():
    days = weather.summarize(DAILY, date(2026, 12, 12), date(2026, 12, 13))
    assert [d["tag"] for d in days] == ["Sa 12.12.", "So 13.12."]
    assert days[0] == {"tag": "Sa 12.12.", "wetter": "leichter Schneefall", "max_c": -1, "min_c": -6,
                       "regen_wahrscheinlichkeit_pct": 80, "niederschlag_mm": 4, "wind_max_kmh": 20}


class _HA:
    def now(self):
        return datetime(2026, 12, 7, 10, 0)


def _skills():
    s = Skills.__new__(Skills)
    s.ha = _HA()
    return s


def test_weather_tool(monkeypatch):
    seen = {}

    async def fake(place, start, end):
        seen.update(place=place, start=start, end=end)
        return {"ort": "Český Krumlov, Jihočeský kraj, Tschechien",
                "tage": weather.summarize(DAILY, start, end), "quelle": "Open-Meteo"}
    monkeypatch.setattr(weather, "forecast", fake)
    res = asyncio.run(_skills().t_weather_forecast({"place": "Krumau", "start": "2026-12-13",
                                                     "end": "2026-12-12"}, {}, "maier"))
    assert seen["start"] == date(2026, 12, 12) and len(res["tage"]) == 2   # vertauschte Daten korrigiert
    assert asyncio.run(_skills().t_weather_forecast({"place": "Krumau", "start": "2027-01-30"}, {}, None))["error"]
    assert asyncio.run(_skills().t_weather_forecast({"place": "Krumau", "start": "morgen"}, {}, None))["error"]
    assert asyncio.run(_skills().t_weather_forecast({}, {}, None))["error"] == "Ort fehlt"


def test_weather_tool_service_down(monkeypatch):
    async def boom(*a):
        raise OSError("kein Netz")
    monkeypatch.setattr(weather, "forecast", boom)
    res = asyncio.run(_skills().t_weather_forecast({"place": "Krumau"}, {}, None))
    assert res["error"].startswith("Der Wetterdienst")


def test_weather_declared_and_web_fallback_avoids_wishlist():
    assert "weather_forecast" in [d[0] for d in skills.DECLARATIONS]
    assert "Nicht auf die Wunschliste" in WEB_FALLBACK

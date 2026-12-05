"""Tests für 0.7: Freigaben nachladen und Gemini-Kontingent."""
import asyncio

from ha import HAClient
from quota import COOLDOWN, Quota, quota_day


# ---------- Kontingent ----------
def test_quota_counts_and_warns(tmp_path):
    q = Quota(tmp_path / "q.json", daily_limit=10)
    for _ in range(8):
        q.count()
    st = q.status()
    assert st["calls"] == 8 and st["warn"] and not st["exhausted"]
    assert Quota(tmp_path / "q.json", daily_limit=10).status()["calls"] == 8  # überlebt Neustart


def test_quota_resets_on_new_pacific_day(tmp_path):
    q = Quota(tmp_path / "q.json")
    t = 1_800_000_000.0
    q.count(now=t)
    assert q.used_today("calls", now=t) == 1
    assert quota_day(t) != quota_day(t + 86400)
    assert q.used_today("calls", now=t + 86400) == 0


def test_quota_exhausted_cooldown(tmp_path):
    q = Quota(tmp_path / "q.json")
    t = 1_800_000_000.0
    q.mark_exhausted(now=t)
    assert q.exhausted(now=t + 60)
    assert not q.exhausted(now=t + COOLDOWN + 1)


def test_quota_simulate(tmp_path):
    assert Quota(tmp_path / "q.json", simulate=True).exhausted()


# ---------- Freigaben nachladen ----------
class FakeHA(HAClient):
    def __init__(self):
        super().__init__("http://x", "t", None)
        self.exposed_list = {"light.a": {"conversation": True}}
        self.fail_expose = False

    async def command(self, payload, timeout=20):
        kind = payload["type"]
        if kind == "config/area_registry/list":
            return [{"area_id": "wz", "name": "Wohnzimmer"}]
        if kind == "config/device_registry/list":
            return []
        if kind == "config/entity_registry/list":
            return [{"entity_id": "light.a", "platform": "hue", "area_id": "wz"}]
        if kind == "homeassistant/expose_entity/list":
            if self.fail_expose:
                raise RuntimeError("kaputt")
            return {"exposed_entities": self.exposed_list}
        raise AssertionError(kind)


def test_registry_event_reloads_exposed():
    async def run():
        ha = FakeHA()
        await ha._load_registries()
        assert ha.exposed == {"light.a"}
        ha.exposed_list["light.b"] = {"conversation": True}
        reloaded = []
        ha.on_reload = lambda: reloaded.append(1)
        ha._handle({"type": "event", "id": 99, "event": {"event_type": "entity_registry_updated", "data": {}}})
        ha._handle({"type": "event", "id": 99, "event": {"event_type": "entity_registry_updated", "data": {}}})
        await asyncio.sleep(0)
        ha._reload_task.cancel()
        await ha._reload(0)
        assert ha.exposed == {"light.a", "light.b"} and reloaded == [1]
        assert ha.area_name("light.a") == "Wohnzimmer"
    asyncio.run(run())


def test_reload_keeps_exposed_on_error():
    async def run():
        ha = FakeHA()
        await ha._load_registries()
        ha.fail_expose = True
        await ha._load_registries()
        assert ha.exposed == {"light.a"}  # nicht plötzlich alles freigeben
    asyncio.run(run())


# ---------- Energie, Verträge, Termine ----------
from datetime import date, datetime, timedelta, timezone

from skills import best_window, event_times, hourly_values, search_contracts

TZ = timezone(timedelta(hours=1))


def test_hourly_values_both_formats():
    assert hourly_values({"08:00": 0.15, "12:00": "0.6"}) == {8: 0.15, 12: 0.6}
    assert hourly_values([{"hour": 3, "total_price": 30.5}, {"hour": "x"}]) == {3: 30.5}


def test_best_window_follows_sun():
    pv = {9: 0.4, 10: 0.6, 11: 0.8, 12: 0.8, 13: 0.5}
    prices = {h: 35.0 for h in range(24)}
    best = best_window(pv, prices, hours=2, load_kw=0.5, first_hour=7)
    assert best["start"] == 11 and best["pv_anteil"] == 100 and best["netz_kwh"] == 0


def test_best_window_cheap_night_without_sun():
    prices = {h: (20.0 if h in (2, 3) else 35.0) for h in range(24)}
    best = best_window({}, prices, hours=2, load_kw=1, first_hour=0)
    assert best["start"] == 2


CSV = ("﻿ID;Kategorie;Art;Anbieter;Vertragsnummer;Versicherungsnehmer;Beitrag;Zahlweise;Fälligkeit;Beginn;"
       "Laufzeit bis;Kündigungsfrist;Kündbar bis;Ordner;Suchbegriffe;Notiz\n"
       "1;Energie;Strom;Vattenfall;12345;Thomas;80 €;monatlich;;01.01.2025;;1 Monat;31.01.2027;x;vattenfall|strom;\n"
       "2;Telefon;Festnetz;Telekom;999;Thomas;45 €;monatlich;;;;3 Monate;15.12.2026;y;telekom;\n"
       "3;Versicherung;Hausrat;?;;;;;;;;;;z;hausrat;ZU PRÜFEN – fehlt\n")


def test_contracts_search_hides_private_columns():
    hits = search_contracts(CSV, "Vattenfall", date(2026, 12, 4))
    assert len(hits) == 1 and hits[0]["Kündbar bis"] == "31.01.2027"
    assert "Vertragsnummer" not in hits[0] and "Versicherungsnehmer" not in hits[0]
    assert hits[0]["tage_bis_kuendbar"] == 58


def test_contracts_without_query_lists_next_deadlines():
    hits = search_contracts(CSV, None, date(2026, 12, 4))
    assert [h["Anbieter"] for h in hits] == ["Telekom", "Vattenfall"]


def test_event_times():
    now = datetime(2026, 12, 4, 9, 0, tzinfo=TZ)
    assert event_times("2026-12-06", None, now) == {"start_date": "2026-12-06", "end_date": "2026-12-07"}
    t = event_times("2026-12-05T15:00", None, now)
    assert t["start_date_time"].startswith("2026-12-05T15:00") and t["end_date_time"].startswith("2026-12-05T16:00")
    import pytest
    with pytest.raises(ValueError):
        event_times("2026-12-01T10:00", None, now)
    with pytest.raises(ValueError):
        event_times("2026-12-05T15:00", "2026-12-05T14:00", now)


# ---------- Butler ----------
from butler import Butler, in_quiet, opening_hours, parse_quiet


def test_quiet_hours():
    q = parse_quiet("22:00-07:00")
    assert in_quiet(q, datetime(2026, 12, 4, 23, 0)) and in_quiet(q, datetime(2026, 12, 4, 6, 59))
    assert not in_quiet(q, datetime(2026, 12, 4, 7, 0))
    assert parse_quiet("") is None and parse_quiet("13-14") == (780, 840)


def test_opening_hours():
    rows = [{"state": "off", "last_changed": "2026-12-01T07:00:00+01:00"},
            {"state": "on", "last_changed": "2026-12-01T08:10:00+01:00"},
            {"state": "on", "last_changed": "2026-12-01T08:20:00+01:00"},
            {"state": "off", "last_changed": "2026-12-01T08:30:00+01:00"},
            {"state": "on", "last_changed": "2026-12-01T18:05:00+01:00"}]
    hours, count = opening_hours(rows)
    assert count == 2 and len(hours) == 2


class FakeHAB:
    def __init__(self, now):
        self._now = now
        self.states = {"binary_sensor.nina_warning_x_1": {"state": "off", "attributes": {}},
                       "binary_sensor.eingang_besucher": {"state": "off"},
                       "binary_sensor.fenster_bad": {"state": "off",
                                                     "attributes": {"device_class": "window", "friendly_name": "Bad"}},
                       "input_boolean.waschmaschine_lauft": {"state": "on"},
                       "person.maier": {"state": "not_home", "last_changed": now.isoformat(),
                                        "attributes": {"friendly_name": "Thomas"}},
                       "input_text.eingang_erkannte_person": {"state": "Unknown"}}

    def now(self):
        return self._now

    def name(self, eid):
        return (self.states.get(eid, {}).get("attributes") or {}).get("friendly_name") or eid


class FakeSpeakers:
    def __init__(self):
        self.said = []
        self.where = []

    async def announce(self, text, speaker=None, volume=None):
        self.said.append(text)
        self.where.append((speaker, volume))
        return "media_player.x"


class FakeSkills:
    def __init__(self, desc="ein Paketbote mit Paket"):
        self.pushed = []
        self.desc = desc

    async def describe_camera(self, eid, question, prompt_is_full=False):
        if isinstance(self.desc, Exception):
            raise self.desc
        return self.desc

    async def notify(self, person, text, title="Jarvis"):
        self.pushed.append((person, text))


class FakePeople:
    def persons(self):
        return {"maier": {}, "alex": {}}

    def name(self, p):
        return "Thomas"

    def match(self, t):
        return "maier" if t.lower().startswith("thomas") else None


def make_butler(tmp_path, hour=10, **opts):
    ha = FakeHAB(datetime(2026, 12, 4, hour, 0, tzinfo=TZ))
    b = Butler(ha, opts, tmp_path, FakeSpeakers(), FakeSkills(), FakePeople(), None)
    b.on_state("*")
    return b, ha


def fire(b, ha, eid, state, **attrs):
    ha.states[eid] = {**ha.states.get(eid, {}), "state": state, "last_changed": ha.now().isoformat()}
    if attrs:
        ha.states[eid]["attributes"] = attrs
    b.on_state(eid)


def test_butler_nina_loud_even_at_night(tmp_path):
    async def run():
        b, ha = make_butler(tmp_path, hour=23)
        fire(b, ha, "binary_sensor.nina_warning_x_1", "on", headline="Glätte")
        await asyncio.sleep(0.01)
        assert b.speakers.said == ["Achtung, Warnung: Glätte"] and b.skills.pushed
    asyncio.run(run())


def test_butler_washer_rule_off_by_default(tmp_path):
    async def run():
        b, ha = make_butler(tmp_path)
        fire(b, ha, "input_boolean.waschmaschine_lauft", "off")
        await asyncio.sleep(0.01)
        assert not b.speakers.said
        b.set_rule("waesche", True)
        fire(b, ha, "input_boolean.waschmaschine_lauft", "on")
        fire(b, ha, "input_boolean.waschmaschine_lauft", "off")
        await asyncio.sleep(0.01)
        assert b.speakers.said == ["Die Waschmaschine ist fertig."]
    asyncio.run(run())


def test_butler_welcome_only_when_away(tmp_path):
    async def run():
        b, ha = make_butler(tmp_path)
        fire(b, ha, "input_text.eingang_erkannte_person", "Thomas")
        await asyncio.sleep(0.01)
        assert b.speakers.said == ["Willkommen zu Hause, Thomas."]
        # schon lange zu Hause: keine Begrüßung
        b2, ha2 = make_butler(tmp_path / "b")
        ha2.states["person.maier"] = {"state": "home", "last_changed": (ha2.now() - timedelta(hours=3)).isoformat()}
        fire(b2, ha2, "input_text.eingang_erkannte_person", "Thomas")
        await asyncio.sleep(0.01)
        assert not b2.speakers.said
    asyncio.run(run())


def test_butler_quiet_hours_push_and_limit(tmp_path):
    async def run():
        b, ha = make_butler(tmp_path, hour=2, butler_max_per_hour=2)
        for i in range(3):
            await b.deliver("frost", f"Meldung {i}", via="speaker")
        assert not b.speakers.said
        assert [t for _, t in b.skills.pushed] == ["Meldung 0", "Meldung 1"]
    asyncio.run(run())


def test_butler_unusual_opening(tmp_path):
    async def run():
        b, ha = make_butler(tmp_path, hour=3)
        b.baseline["binary_sensor.fenster_bad"] = ({7, 8, 18}, 30)
        fire(b, ha, "binary_sensor.fenster_bad", "on")
        await asyncio.sleep(0.01)
        assert b.skills.pushed and "03:00" in b.skills.pushed[0][1]
    asyncio.run(run())


def test_butler_frost(tmp_path):
    async def run():
        b, ha = make_butler(tmp_path)
        ha.states["sensor.gw2000a_outdoor_temperature"] = {"state": "-4.3"}
        ha.states["binary_sensor.fenster_bad"] = {"state": "on", "attributes": {"device_class": "window"},
                                                  "last_changed": (ha.now() - timedelta(minutes=20)).isoformat()}
        await b._frost_check()
        await b._frost_check()
        assert len(b.skills.pushed) == 1 and "-4.3 Grad" in b.skills.pushed[0][1]
        quiet = in_quiet(b.quiet, ha.now())
        assert len(b.speakers.said) == (0 if quiet else 1)  # tagsüber auch Durchsage
    asyncio.run(run())


def test_butler_push_only_to_thomas(tmp_path):
    async def run():
        b, ha = make_butler(tmp_path)
        await b.deliver("frost", "Fenster offen", via="push")
        assert b.skills.pushed == [("maier", "Fenster offen")]
    asyncio.run(run())


def test_butler_doorbell_describes_immediately(tmp_path):
    async def run():
        b, ha = make_butler(tmp_path, hour=23)  # auch in der Ruhezeit laut
        fire(b, ha, "binary_sensor.eingang_besucher", "off")
        fire(b, ha, "binary_sensor.eingang_besucher", "on")
        await asyncio.sleep(0.01)
        assert b.speakers.said == ["An der Tür: ein Paketbote mit Paket."]
        assert b.speakers.where == [("media_player.kuche", 60)]
        assert not b.skills.pushed
    asyncio.run(run())


def test_butler_doorbell_fallback_without_camera(tmp_path):
    async def run():
        b, ha = make_butler(tmp_path)
        b.skills.desc = RuntimeError("Gemini weg")
        await b._doorbell()
        b.cooldown.clear()
        b.skills.desc = "Niemand zu sehen."
        await b._doorbell()
        assert b.speakers.said == ["Es klingelt an der Haustür.",
                                   "Es hat geklingelt, vor der Tür ist aber niemand zu sehen."]
    asyncio.run(run())


def test_frost_not_repeated_after_restart(tmp_path):
    async def run():
        b, ha = make_butler(tmp_path)
        ha.states["sensor.gw2000a_outdoor_temperature"] = {"state": "-4"}
        ha.states["binary_sensor.fenster_bad"] = {"state": "on", "attributes": {"device_class": "window"},
                                                  "last_changed": (ha.now() - timedelta(minutes=30)).isoformat()}
        await b._frost_check()
        b2 = Butler(ha, {}, tmp_path, FakeSpeakers(), FakeSkills(), FakePeople(), None)
        await b2._frost_check()
        assert len(b.skills.pushed) == 1 and not b2.skills.pushed
    asyncio.run(run())


def test_web_block(tmp_path):
    q = Quota(tmp_path / "q.json")
    assert not q.web_blocked()
    q.block_web()
    assert q.web_blocked() and not q.exhausted()


# ---------- 0.7.2: Wunschliste spiegeln und vorlesen ----------
def test_wishes_export_mirrors_every_change(tmp_path):
    import json
    from learning import Wishes
    out = tmp_path / "share" / "jarvis" / "wuensche.json"
    w = Wishes(tmp_path / "w.json", out)
    assert json.loads(out.read_text()) == []          # beim Start angelegt
    a = w.add("maier", "Pizza bestellen", "Lieferdienst")
    w.add("alex", "Rasenmäher starten")
    w.add("alex", "pizza bestellen")
    data = json.loads(out.read_text())
    assert [d["text"] for d in data] == ["Pizza bestellen", "Rasenmäher starten"] and data[0]["count"] == 2
    w.set_done(a["id"])
    assert json.loads(out.read_text())[0]["done"] is True
    assert [x["text"] for x in w.open_items()] == ["Rasenmäher starten"]


def test_wishes_export_failure_does_not_break(tmp_path):
    from learning import Wishes
    blocker = tmp_path / "datei"
    blocker.write_text("x")
    w = Wishes(tmp_path / "w.json", blocker / "sub" / "wuensche.json")   # Ordner nicht anlegbar
    w.add("maier", "Garage öffnen")
    assert Wishes(tmp_path / "w.json").items[0]["text"] == "Garage öffnen"


def test_list_wishes_tool(tmp_path):
    from learning import Wishes
    from skills import Skills

    class L:
        wishes = Wishes(tmp_path / "w.json")
    L.wishes.add("maier", "Garage öffnen", "Shelly am Tor")
    L.wishes.add("alex", "Garage öffnen")
    L.wishes.add("alex", "Staubsauger starten")
    s = Skills.__new__(Skills)
    s.learner = L
    res = asyncio.run(s.t_list_wishes({}, {}, "maier"))
    assert res["offen"] == 2 and res["wuensche"][0] == {"wunsch": "Garage öffnen", "idee": "Shelly am Tor",
                                                         "von": "maier", "anzahl": 2}
    L.wishes.items.clear()
    assert asyncio.run(s.t_list_wishes({}, {}, "maier"))["wuensche"] == []

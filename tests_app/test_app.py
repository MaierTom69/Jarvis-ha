"""Tests der App-Logik ohne Home Assistant und ohne Gemini (pytest -c tests_app/pytest.ini tests_app)."""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from learning import Aliases, Learner, Transcript, Usage, Wishes, looks_secret
from people import People, parse_pairs
from reminders import Reminders, daily_due, fmt_left, parse_when
from skills import format_events, resolve_by_name, summarize_history
from store import Memory

TZ = timezone(timedelta(hours=1))


# ---------- Gedächtnis pro Person ----------
def test_memory_separated_by_person(tmp_path):
    m = Memory(tmp_path / "memory.json")
    m.add("Trinkt Kaffee schwarz", person="maier")
    m.add("Mag Tee", person="alex")
    m.add("Müll raus macht Thomas", person="haushalt")
    assert {x["text"] for x in m.visible("maier")} == {"Trinkt Kaffee schwarz", "Müll raus macht Thomas"}
    assert {x["text"] for x in m.visible("alex")} == {"Mag Tee", "Müll raus macht Thomas"}
    assert "Kaffee" not in m.as_prompt("alex")
    # Alex kann Thomas' Eintrag weder finden noch löschen
    tid = m.find("Kaffee", "maier")[0]["id"]
    assert m.find("Kaffee", "alex") == []
    assert m.remove(tid, "alex") is False
    assert m.remove(tid, "maier") is True


def test_memory_migrates_old_entries(tmp_path):
    path = tmp_path / "memory.json"
    path.write_text('[{"id": "a1", "text": "Alt", "created": 1, "source": "chat"}]')
    m = Memory(path)
    assert m.items[0]["person"] == "haushalt"
    assert m.visible("alex")[0]["text"] == "Alt"


def test_memory_replace_only_visible(tmp_path):
    m = Memory(tmp_path / "memory.json")
    a = m.add("Licht abends 40 %", person="maier")
    assert m.replace(a["id"], "Licht abends 30 %", "alex") is None
    assert m.replace(a["id"], "Licht abends 30 %", "maier")["text"] == "Licht abends 30 %"


# ---------- Personen ----------
class FakeHA:
    def __init__(self, states):
        self.states = states


def people():
    ha = FakeHA({
        "person.maier": {"state": "home", "attributes": {"friendly_name": "Thomas", "user_id": "u-t",
                                                         "device_trackers": ["device_tracker.iphone_von_thomas"]}},
        "person.alex": {"state": "home", "attributes": {"friendly_name": "Alex", "user_id": "u-a",
                                                        "device_trackers": ["device_tracker.iphone_alex"]}},
    })
    return People(ha, {"device_persons": ["sat123=alex"], "notify_targets": ["alex=mobile_app_ipad_alex"]})


def test_people_resolve_and_notify():
    p = people()
    assert p.resolve(user_id="u-t") == "maier"
    assert p.resolve(user_id="u-t", device_id="SAT123") == "alex"  # festes Gerät schlägt Benutzer
    assert p.resolve(user_id="unbekannt") is None
    assert p.match("Alex") == "alex" and p.match("thom") == "maier"
    assert p.notify_service("maier", {"mobile_app_iphone_von_thomas"}) == "mobile_app_iphone_von_thomas"
    assert p.notify_service("maier", set()) is None
    assert p.notify_service("alex", set()) == "mobile_app_ipad_alex"


def test_parse_pairs():
    assert parse_pairs(["a=b", "c: d", "kaputt", "=x"]) == {"a": "b", "c": "d"}


# ---------- Timer und Erinnerungen ----------
def test_parse_when():
    now = datetime(2026, 12, 3, 20, 0, tzinfo=TZ)
    assert parse_when("21:30", now) == now.replace(hour=21, minute=30)
    assert parse_when("07:00", now) == (now + timedelta(days=1)).replace(hour=7, minute=0)
    assert parse_when("2026-12-24T18:00", now).tzinfo == TZ
    with pytest.raises(ValueError):
        parse_when("", now)


def test_reminders_due_and_persist(tmp_path):
    r = Reminders(tmp_path / "rem.json")
    r.add("timer", 1060, "Nudeln", "maier", now=1000)
    r.add("reminder", 5000, "Müll", "alex", "push", now=1000)
    assert [x["text"] for x in r.visible("maier")] == ["Nudeln"]
    assert r.pop_due(now=1100)[0]["text"] == "Nudeln"
    assert [x["text"] for x in Reminders(tmp_path / "rem.json").items] == ["Müll"]  # gespeichert
    with pytest.raises(ValueError):
        r.add("timer", 900, "zu spät", "maier", now=1000)
    assert r.cancel("müll", "maier") is None  # gehört Alex
    assert r.cancel("müll", "alex")["text"] == "Müll"


def test_daily_due():
    now = datetime(2026, 12, 4, 6, 50, tzinfo=TZ)
    assert daily_due("06:45", None, now)
    assert not daily_due("06:45", "2026-12-04", now)
    assert not daily_due("07:00", None, now)
    assert not daily_due("03:30", None, now)  # mehr als 2 h verpasst: nicht nachholen
    assert not daily_due("", None, now)
    assert fmt_left(30) == "30 s" and fmt_left(600) == "10 min"


# ---------- Werkzeug-Hilfen ----------
def test_summarize_history_numbers():
    rows = [{"state": "2.5", "last_changed": "2026-12-03T22:00:00+00:00"},
            {"state": "-1.0", "last_changed": "2026-12-04T03:00:00+00:00"},
            {"state": "unavailable", "last_changed": "2026-12-04T04:00:00+00:00"},
            {"state": "0.5", "last_changed": "2026-12-04T06:00:00+00:00"}]
    s = summarize_history(rows, "°C")
    assert s["min"] == -1.0 and s["max"] == 2.5 and s["letzter"] == 0.5 and s["messwerte"] == 3


def test_summarize_history_states():
    rows = [{"state": "off", "last_changed": "2026-12-03T22:00:00+00:00"},
            {"state": "on", "last_changed": "2026-12-03T23:00:00+00:00"}]
    s = summarize_history(rows)
    assert s["wechsel"] == 2 and s["davon_an_offen"] == 1
    assert summarize_history([]) == {"hinweis": "Keine Werte im Zeitraum"}


def test_resolve_by_name():
    lists = {"todo.einkaufsliste": "Einkaufsliste", "todo.aufgaben_aus_mails": "Aufgaben aus Mails"}
    assert resolve_by_name("Einkauf", lists) == "todo.einkaufsliste"
    assert resolve_by_name("die Mails", lists) == "todo.aufgaben_aus_mails"
    assert resolve_by_name("Garage", lists) is None
    assert resolve_by_name(None, {"todo.x": "X"}) == "todo.x"


def test_format_events_sorted():
    resp = {"calendar.abfall": {"events": [{"start": "2026-12-05", "summary": "Papier"},
                                           {"start": "2026-12-04T07:00:00+01:00", "summary": "Bio"}]}}
    ev = format_events(resp, {"calendar.abfall": "Abfall"})
    assert [e["titel"] for e in ev] == ["Bio", "Papier"] and ev[0]["kalender"] == "Abfall"


# ---------- Lernen ----------
def test_secret_filter():
    assert looks_secret("Der WLAN-Passwort ist geheim")
    assert looks_secret("PIN 1234")
    assert looks_secret("Kontonummer 12345678")
    assert not looks_secret("Mag abends warmweißes Licht mit 2700 K")


def test_aliases_and_habits(tmp_path):
    a = Aliases(tmp_path / "a.json")
    a.learn("maier", "Stehlampe", "light.wohnzimmer_steh")
    assert a.lookup("maier", "mach die stehlampe an")[0]["entity_id"] == "light.wohnzimmer_steh"
    assert a.lookup("alex", "stehlampe") == []
    u = Usage(tmp_path / "u.json")
    for _ in range(5):
        u.record("maier", "light.wz", "turn_on", {"brightness_pct": 40}, 20)
    u.record("alex", "light.wz", "turn_on", {"brightness_pct": 100}, 20)
    assert u.habits("maier") == ["light.wz abends: brightness_pct=40 (5×)"]
    assert u.habits("alex") == []


def test_learner_apply(tmp_path):
    mem = Memory(tmp_path / "memory.json")
    old = mem.add("Mag Licht hell", person="maier")
    learner = Learner(tmp_path, mem, people(), brain=None)
    res = learner.apply("maier", {"neu": [{"text": "Steht werktags um 6 Uhr auf", "fuer": "person"},
                                          {"text": "Garagencode ist 4711", "fuer": "person"},
                                          {"text": "Hund heißt Bello", "fuer": "haushalt"}],
                                  "ersetzen": [{"id": old["id"], "text": "Mag abends gedimmtes Licht"}]})
    assert res["neu"] == ["Steht werktags um 6 Uhr auf", "Hund heißt Bello"]
    assert res["ersetzt"] == ["Mag abends gedimmtes Licht"] and len(res["verworfen"]) == 1
    assert {m["text"] for m in mem.visible("alex")} == {"Hund heißt Bello"}
    assert all(m["source"] == "gelernt" for m in mem.items)


def test_transcript_and_wishes(tmp_path):
    t = Transcript(tmp_path / "t.json")
    t.add("maier", "Licht an", "Erledigt.")
    t.add("alex", "Hallo", "Hallo Alex.")
    assert t.persons() == ["alex", "maier"]
    assert len(t.take("maier")) == 1 and t.persons() == ["alex"]
    w = Wishes(tmp_path / "w.json")
    a = w.add("maier", "Pizza bestellen", "Lieferdienst-Integration")
    assert w.add("alex", "pizza bestellen")["count"] == 2
    assert w.set_done(a["id"]) and w.items[0]["done"]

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

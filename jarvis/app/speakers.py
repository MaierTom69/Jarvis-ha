"""Durchsagen: Jarvis spricht über Lautsprecher im Haus (HomePod, Sonos, WiiM … über tts.speak)."""
from __future__ import annotations

import asyncio
import logging

log = logging.getLogger("jarvis.speakers")

MAX_LEN = 400
MA_TIMEOUT = 45  # Music Assistant antwortet erst, wenn die Durchsage fertig ist (AirPlay braucht bis ~15 s Anlauf)


class Speakers:
    def __init__(self, ha, opts: dict):
        self.ha = ha
        self.tts_entity = (opts.get("tts_entity") or "tts.piper").strip()
        self.voice = (opts.get("tts_voice") or "de_DE-thorsten-medium").strip()
        self.language = (opts.get("tts_language") or "de_DE").strip()
        self.default = (opts.get("default_speaker") or "").strip() or None
        self.allowed = [e for e in (opts.get("speakers") or []) if e]

    def candidates(self) -> list[str]:
        """Erlaubte Lautsprecher. Ohne Liste: alle Medienplayer, Music Assistant bevorzugt."""
        if self.allowed:
            return [e for e in self.allowed if e in self.ha.states]
        players = [e for e, st in self.ha.states.items() if e.startswith("media_player.")
                   and st.get("state") != "unavailable"]
        return sorted(players, key=lambda e: (self.ha.entity_platform.get(e) != "music_assistant", e))

    def describe(self) -> list[dict]:
        return [{"entity_id": e, "name": self.ha.name(e), "raum": self.ha.area_name(e)} for e in self.candidates()]

    def resolve(self, wanted: str | None) -> str | None:
        cands = self.candidates()
        if not wanted:
            return self.default if self.default in self.ha.states else (cands[0] if len(cands) == 1 else None)
        w = wanted.strip().lower()
        if w in cands:
            return w
        for e in cands:  # Raumname oder Gerätename
            if w == (self.ha.area_name(e) or "").lower() or w == self.ha.name(e).lower():
                return e
        for e in cands:
            if w in (self.ha.area_name(e) or "").lower() or w in self.ha.name(e).lower():
                return e
        return None

    async def announce(self, message: str, speaker: str | None = None, volume: int | None = None) -> str:
        message = " ".join(str(message).split())[:MAX_LEN]
        if not message:
            raise ValueError("Leere Durchsage")
        eid = self.resolve(speaker)
        if not eid:
            raise ValueError("Lautsprecher nicht gefunden. Verfügbar: " +
                             ", ".join(f"{d['name']} ({d['raum'] or 'ohne Raum'})" for d in self.describe()[:10]))
        options = {"voice": self.voice} if self.voice else {}
        if self.ha.entity_platform.get(eid) == "music_assistant":
            # Direkt über Music Assistant, ohne Vorab-Gong: Ein im Player eingestellter Gong
            # (z. B. für die Einsatzalarmierung) bleibt der Alarmierung vorbehalten.
            try:
                await self._announce_ma(eid, message, options, volume)
                log.info("Durchsage auf %s (Music Assistant): %s", eid, message[:60])
                return eid
            except asyncio.TimeoutError:
                # Keine Antwort heißt nicht Fehler: Die Durchsage läuft meist schon. Kein zweiter Versuch,
                # sonst kommt sie doppelt.
                log.warning("Music Assistant hat nach %d s nicht geantwortet, Durchsage läuft vermutlich: %s",
                            MA_TIMEOUT, message[:60])
                return eid
            except Exception as err:  # noqa: BLE001
                # Kein Ausweichen auf tts.speak: Dabei spielt Music Assistant den Gong des Players,
                # und der ist der Einsatzalarmierung vorbehalten.
                log.warning("Durchsage über Music Assistant fehlgeschlagen: %s", err)
                raise RuntimeError(f"Durchsage auf {self.ha.name(eid)} fehlgeschlagen: {err}") from err
        data = {"media_player_entity_id": eid, "message": message, "language": self.language, "cache": True}
        if options:
            data["options"] = options
        await self.ha.call_service("tts", "speak", self.tts_entity, data)
        log.info("Durchsage auf %s: %s", eid, message[:60])
        return eid

    async def _announce_ma(self, eid: str, message: str, options: dict, volume: int | None = None):
        body = {"engine_id": self.tts_entity, "message": message, "language": self.language, "cache": True}
        if options:
            body["options"] = options
        res = await self.ha.rest_post("/tts_get_url", body)
        url = (res or {}).get("url")
        if not url:
            raise RuntimeError("keine TTS-Adresse erhalten")
        data = {"url": url, "use_pre_announce": False}
        if volume:
            data["announce_volume"] = max(1, min(int(volume), 100))  # nur für die Durchsage, danach wie vorher
        await self.ha.call_service("music_assistant", "play_announcement", eid, data, timeout=MA_TIMEOUT)


async def log_wake_words(ha):
    """Schreibt die verfügbaren Wake-Words ins Log (Hilfe beim Einrichten der Pipeline)."""
    await ha.connected.wait()
    for eid in sorted(e for e in ha.states if e.startswith("wake_word.")):
        try:
            res = await ha.command({"type": "wake_word/info", "entity_id": eid})
            words = [f"{w.get('id')} ({w.get('name')})" for w in (res or {}).get("wake_words", [])]
            log.info("Wake-Words von %s: %s", eid, ", ".join(words) or "keine")
        except Exception as err:  # noqa: BLE001
            log.info("Wake-Words von %s nicht lesbar: %s", eid, err)

"""Sprache im HUD: Spracherkennung (STT) und Sprachausgabe (TTS) über die Assist-Pipeline von Home Assistant."""
import asyncio
import logging
import time
import uuid

log = logging.getLogger("jarvis.voice")

SAMPLE_RATE = 16000
CHUNK = 3200  # 100 ms bei 16 kHz, 16 Bit mono
AUDIO_TTL = 300


class VoiceError(Exception):
    pass


class Voice:
    def __init__(self, ha, pipeline_name: str = ""):
        self.ha = ha
        self.pipeline_name = (pipeline_name or "").strip()
        self.audio: dict[str, dict] = {}

    async def _pipeline_id(self) -> str | None:
        if not self.pipeline_name:
            return None  # bevorzugte Pipeline von Home Assistant
        res = await self.ha.command({"type": "assist_pipeline/pipeline/list"})
        for p in res.get("pipelines", []):
            if self.pipeline_name in (p.get("id"), p.get("name")):
                return p["id"]
        raise VoiceError(f"Die Sprach-Pipeline „{self.pipeline_name}“ gibt es in Home Assistant nicht.")

    async def _events(self, queue: asyncio.Queue, until: str, timeout: float = 30):
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise VoiceError("Home Assistant hat nicht rechtzeitig geantwortet.")
            ev = await asyncio.wait_for(queue.get(), left)
            kind = ev.get("type")
            if kind == "error":
                raise VoiceError((ev.get("data") or {}).get("message", "Fehler in der Sprach-Pipeline"))
            yield ev
            if kind in (until, "run-end"):
                return

    async def transcribe(self, pcm: bytes) -> str:
        """16-kHz-PCM (16 Bit, mono) in Text umwandeln."""
        payload = {"start_stage": "stt", "end_stage": "stt", "input": {"sample_rate": SAMPLE_RATE}}
        pid = await self._pipeline_id()
        if pid:
            payload["pipeline"] = pid
        msg_id, queue = await self.ha.run_pipeline(payload)
        text = ""
        try:
            handler = None
            async for ev in self._events(queue, "run-start", 10):
                if ev.get("type") == "run-start":
                    handler = ((ev.get("data") or {}).get("runner_data") or {}).get("stt_binary_handler_id")
                    break
            if handler is None:
                raise VoiceError("Die Pipeline hat keine Spracherkennung. Bitte in Home Assistant eine STT-Engine wählen.")
            for i in range(0, len(pcm), CHUNK):
                await self.ha.send_audio(handler, pcm[i:i + CHUNK])
            await self.ha.send_audio(handler, b"")  # Ende der Aufnahme
            async for ev in self._events(queue, "stt-end"):
                if ev.get("type") == "stt-end":
                    text = (((ev.get("data") or {}).get("stt_output") or {}).get("text") or "").strip()
        finally:
            self.ha.end_pipeline(msg_id)
        return text

    async def speak(self, text: str) -> str | None:
        """Text über die TTS-Engine der Pipeline vertonen. Liefert eine Audio-ID für /api/audio/<id>."""
        payload = {"start_stage": "tts", "end_stage": "tts", "input": {"text": text}}
        pid = await self._pipeline_id()
        if pid:
            payload["pipeline"] = pid
        msg_id, queue = await self.ha.run_pipeline(payload)
        url = None
        try:
            async for ev in self._events(queue, "tts-end"):
                if ev.get("type") == "tts-end":
                    url = (((ev.get("data") or {}).get("tts_output") or {}).get("url"))
        finally:
            self.ha.end_pipeline(msg_id)
        if not url:
            return None
        data, ctype = await self.ha.fetch(url)
        self._expire()
        audio_id = uuid.uuid4().hex
        self.audio[audio_id] = {"data": data, "type": ctype, "t": time.time()}
        return audio_id

    def get_audio(self, audio_id: str) -> dict | None:
        self._expire()
        return self.audio.get(audio_id)

    def _expire(self):
        now = time.time()
        for k in [k for k, v in self.audio.items() if now - v["t"] > AUDIO_TTL]:
            self.audio.pop(k, None)

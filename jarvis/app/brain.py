"""Gemini als Gehirn: Gespräch, Werkzeuge für Home Assistant, Freigaben."""
import asyncio
import json
import logging
import time
import uuid
from datetime import datetime

from google import genai
from google.genai import types

from skills import DECLARATIONS, fail, not_exposed, unavailable_hint

log = logging.getLogger("jarvis.brain")

# Bereiche, die Jarvis überhaupt schalten darf
CONTROL_DOMAINS = {
    "light", "switch", "fan", "cover", "climate", "media_player", "scene", "script",
    "input_boolean", "humidifier", "vacuum", "lock", "alarm_control_panel", "button", "input_button",
}
# Diese Bereiche brauchen immer eine Freigabe durch einen Menschen im HUD
APPROVAL_DOMAINS = {"lock", "alarm_control_panel"}
APPROVAL_TIMEOUT = 30
MAX_HISTORY = 30
MAX_TOOL_ROUNDS = 10
CALL_TIMEOUT = 15  # Sekunden pro Gemini-Aufruf
SESSION_TTL = 600
SKIP_ATTRS = {"entity_picture", "icon", "supported_features", "supported_color_modes", "effect_list",
              "source_list", "sound_mode_list", "friendly_name"}


def _obj(props: dict, required: list | None = None) -> dict:
    return {"type": "OBJECT", "properties": props, "required": required or []}


TOOLS = [types.Tool(function_declarations=[
    types.FunctionDeclaration(
        name="list_entities",
        description="Listet Geräte und Sensoren im Haus mit aktuellem Zustand. Optional nach Bereich (Domain, z. B. light), Raumname oder Suchtext filtern.",
        parameters=_obj({
            "domain": {"type": "STRING", "description": "z. B. light, switch, sensor, climate"},
            "area": {"type": "STRING", "description": "Raumname, z. B. Wohnzimmer"},
            "query": {"type": "STRING", "description": "Suchtext im Namen oder in der entity_id"},
        })),
    types.FunctionDeclaration(
        name="get_state",
        description="Liest den genauen Zustand und die Attribute einer Entität.",
        parameters=_obj({"entity_id": {"type": "STRING"}}, ["entity_id"])),
    types.FunctionDeclaration(
        name="call_service",
        description=("Führt eine Home-Assistant-Aktion aus, z. B. light.turn_on mit brightness_pct oder "
                     "climate.set_temperature mit temperature. Schlösser und Alarmanlagen werden erst nach "
                     "Freigabe durch den Nutzer ausgeführt."),
        parameters=_obj({
            "domain": {"type": "STRING", "description": "z. B. light"},
            "service": {"type": "STRING", "description": "z. B. turn_on"},
            "entity_id": {"type": "STRING"},
            "data": {"type": "OBJECT", "description": "Zusätzliche Daten als Objekt, z. B. {\"brightness_pct\": 40}",
                     "properties": {
                         "brightness_pct": {"type": "NUMBER"},
                         "color_temp_kelvin": {"type": "NUMBER"},
                         "temperature": {"type": "NUMBER"},
                         "hvac_mode": {"type": "STRING"},
                         "position": {"type": "NUMBER"},
                         "volume_level": {"type": "NUMBER"},
                         "percentage": {"type": "NUMBER"},
                     }},
        }, ["domain", "service", "entity_id"])),
    types.FunctionDeclaration(
        name="remember",
        description=("Merkt sich dauerhaft eine Vorliebe, Gewohnheit oder einen Fakt über den Haushalt. Nur verwenden, "
                     "wenn der Nutzer ausdrücklich darum bittet (z. B. 'merk dir') oder eine klar dauerhafte Vorliebe nennt. "
                     "Keine Passwörter, Codes oder Zugangsdaten speichern."),
        parameters=_obj({"fact": {"type": "STRING", "description": "Kurzer Satz in der dritten Person, z. B. 'Mag abends warmweißes Licht (2700 K).'"},
                         "for_household": {"type": "BOOLEAN", "description": "true, wenn es für alle im Haushalt gilt ('merk dir für uns', 'wir …')"}},
                        ["fact"])),
    types.FunctionDeclaration(
        name="forget",
        description="Löscht einen Eintrag aus dem Gedächtnis. Übergib die ID in eckigen Klammern oder einen Suchtext.",
        parameters=_obj({"query": {"type": "STRING"}}, ["query"])),
    types.FunctionDeclaration(
        name="create_widget",
        description=("Legt im HUD ein eigenes Widget an oder ändert eines mit gleichem Titel. Arten: values (Liste von Werten), "
                     "bars (Zahlenwerte als Balken), toggles (schaltbare Geräte), history (Verlaufskurve von bis zu 3 Sensoren). "
                     "Suche die passenden entity_ids vorher mit list_entities."),
        parameters=_obj({
            "title": {"type": "STRING", "description": "Kurzer Titel, z. B. 'Luftqualität'"},
            "kind": {"type": "STRING", "enum": ["values", "bars", "toggles", "history"]},
            "entity_ids": {"type": "ARRAY", "items": {"type": "STRING"}},
            "hours": {"type": "INTEGER", "description": "Nur für history: Zeitraum in Stunden (1–168)"},
        }, ["title", "kind", "entity_ids"])),
    types.FunctionDeclaration(
        name="automation_advice",
        description=("Liefert die aktuellen Vorschläge des Automations-Beraters (Fehler, Doppelungen, erkannte "
                     "Gewohnheiten). Mit run=true wird vorher neu analysiert (dauert etwas). Übernehmen kann der "
                     "Nutzer Vorschläge nur selbst im HUD."),
        parameters=_obj({"run": {"type": "BOOLEAN"}})),
    types.FunctionDeclaration(
        name="announce",
        description=("Macht eine gesprochene Durchsage über einen Lautsprecher im Haus (z. B. HomePod, Küche, Garten). "
                     "Nur wenn der Nutzer das ausdrücklich möchte, z. B. 'Sag in der Küche, dass das Essen fertig ist'. "
                     "speaker ist ein Raum- oder Gerätename; leer = Standardlautsprecher."),
        parameters=_obj({"message": {"type": "STRING", "description": "Der Text, so wie er gesprochen werden soll"},
                         "speaker": {"type": "STRING"}}, ["message"])),
    types.FunctionDeclaration(
        name="delete_widget",
        description="Entfernt ein eigenes Widget aus dem HUD (per Titel).",
        parameters=_obj({"title": {"type": "STRING"}}, ["title"])),
] + [types.FunctionDeclaration(name=n, description=d, parameters=p) for n, d, p in DECLARATIONS])]


class Approvals:
    def __init__(self):
        self.items: dict[str, dict] = {}

    def add(self, description: str, action: dict) -> dict:
        self._expire()
        item = {"id": uuid.uuid4().hex[:12], "description": description, "action": action,
                "expires": time.time() + APPROVAL_TIMEOUT}
        self.items[item["id"]] = item
        return item

    def pop(self, approval_id: str) -> dict | None:
        self._expire()
        return self.items.pop(approval_id, None)

    def _expire(self):
        now = time.time()
        for k in [k for k, v in self.items.items() if v["expires"] < now]:
            self.items.pop(k, None)


def describe_action(ha, domain: str, service: str, entity_id: str) -> str:
    verbs = {"unlock": "aufschließen", "lock": "abschließen", "open": "öffnen",
             "alarm_disarm": "unscharf schalten", "alarm_arm_away": "scharf schalten (abwesend)",
             "alarm_arm_home": "scharf schalten (zu Hause)", "alarm_arm_night": "scharf schalten (Nacht)"}
    return f"{ha.name(entity_id)} {verbs.get(service, service)}"


class Brain:
    def __init__(self, ha, approvals: Approvals, opts: dict, memory=None, widgets=None, on_change=None):
        self.ha = ha
        self.approvals = approvals
        self.memory = memory
        self.widgets = widgets
        self.on_change = on_change or (lambda: None)
        self.advisor = None
        self.speakers = None
        self.skills = None
        self.learner = None
        self.people = None
        self.model = opts.get("gemini_model") or "gemini-3.8-flash"
        self.fallback_model = (opts.get("gemini_fallback_model") or "").strip() or None
        self.name = opts.get("assistant_name") or "Jarvis"
        self.respect_exposed = bool(opts.get("respect_exposed_entities", True))
        key = (opts.get("gemini_api_key") or "").strip()
        self.client = genai.Client(api_key=key) if key else None
        self.sessions: dict[str, dict] = {}
        self.quota = None  # quota.Quota, setzt main.py

    async def log_models(self):
        """Schreibt die für diesen Schlüssel verfügbaren Gemini-Modelle ins Log (Hilfe bei der Modellwahl)."""
        if not self.client:
            return
        try:
            names = []
            async for m in await self.client.aio.models.list():
                actions = getattr(m, "supported_actions", None) or []
                if not actions or "generateContent" in actions:
                    names.append((m.name or "").removeprefix("models/"))
            flash = sorted(n for n in names if "flash" in n)
            log.info("Verfügbare Gemini-Modelle (Flash): %s", ", ".join(flash) or "keine")
            log.info("Alle Gemini-Modelle: %s", ", ".join(sorted(names)))
        except Exception as err:  # noqa: BLE001
            log.info("Modellliste nicht abrufbar: %s", err)

    @property
    def ready(self) -> bool:
        return self.client is not None

    def reset(self, session: str = "hud"):
        self.sessions.pop(session, None)

    def _history(self, session: str) -> list:
        now = time.time()
        for k in [k for k, v in self.sessions.items() if now - v["t"] > SESSION_TTL and not k.startswith("hud")]:
            self.sessions.pop(k, None)
        return list(self.sessions.get(session, {}).get("history", []))

    def _system(self, area: str | None = None, voice: bool = False, person: str | None = None) -> str:
        days = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]
        dt = self.ha.now()
        now = f"{days[dt.weekday()]}, {dt.strftime('%d.%m.%Y, %H:%M')} Uhr"
        rooms = ", ".join(sorted(set(self.ha.areas.values()))) or "unbekannt"
        return (
            f"Du bist {self.name}, der persönliche Haus-Assistent dieses Zuhauses. "
            "Antworte immer auf Deutsch, höflich, knapp und mit einem leichten trockenen Butler-Humor. "
            "Deine Antworten werden später auch vorgelesen: keine Markdown-Formatierung, keine Listen, "
            "meist ein bis drei Sätze.\n"
            f"Aktuelle Zeit: {now} (ISO {dt.isoformat(timespec='minutes')}). Räume im Haus: {rooms}.\n"
            + (f"Der Nutzer spricht gerade im Raum {area}. Beziehe Befehle ohne Raumangabe auf diesen Raum.\n" if area else "")
            + ("Die Anfrage kommt per Sprache: antworte besonders kurz, in einem Satz, ohne Sonderzeichen.\n" if voice else "")
            + (f"Es spricht {self.people.name(person)}. Sprich die Person passend an.\n" if self.people and person
               and person != "haushalt" else "Wer spricht, ist nicht bekannt (gemeinsames Gerät).\n")
            + "Regeln: Nutze die Werkzeuge, um Zustände zu lesen und Geräte zu steuern. Erfinde niemals "
            "Zustände oder Messwerte. Suche entity_ids mit list_entities, bevor du etwas schaltest. "
            "Wenn eine Aktion den Status pending_approval hat, sage dem Nutzer, dass er sie im HUD "
            "bestätigen muss, und behaupte nicht, sie sei erledigt. Wenn etwas fehlschlägt, sag es ehrlich.\n"
            "Allgemeinwissen, Empfehlungen und Tipps (Restaurants, Serien, Reiseziele, Erklärungen) beantwortest du "
            "aus deinem eigenen Wissen, ohne Werkzeug und ohne Wunschliste. Bei Dingen, die sich ändern können "
            "(Öffnungszeiten, Preise, ob ein Lokal noch existiert), sag kurz dazu, dass es nicht tagesaktuell geprüft "
            "ist. Erfinde nichts über dieses Haus: Zustände und Messwerte kommen nur aus den Werkzeugen.\n"
            "Über dich, wenn danach gefragt wird: Du läufst als App auf dem Home-Assistant-Server im Haus. Einfache "
            "Befehle (Licht, Timer, Uhrzeit) erledigt Home Assistant lokal ohne Internet. Für freie Fragen, "
            "Kamerabilder und Zusammenfassungen nutzt du Google Gemini, weil es gut Deutsch versteht, Bilder auswerten "
            "kann und im kostenlosen Tarif reicht; dafür gibt es ein Tageskontingent, und Google darf Eingaben im "
            "kostenlosen Tarif auswerten. Die Google-Websuche ist in diesem Tarif nicht enthalten.\n"
            "Aufträge mit Unterlagen ('schau wegen X und mach Y', z. B. 'Zahlt eine Versicherung die Brille? Dann "
            "schreib denen'): Arbeite sie Schritt für Schritt mit Werkzeugen ab. Suche die Belege mit "
            "search_documents, prüfe Inhalte mit read_document und contracts, und handle erst dann: draft_email "
            "(nur Entwurf, mit den Dokumenten als Anhang), todo_add, set_reminder oder add_event. Behaupte nur, was in "
            "den Unterlagen steht; steht etwas nicht drin (z. B. Erstattungshöhe), sag das und formuliere die Mail als "
            "Bitte um Prüfung. Mailadressen nur aus Unterlagen, Vertragsliste oder vom Nutzer, nie raten. In Mails nie "
            "Bankverbindungen schreiben; bei Erstattungen um Überweisung auf das bekannte Konto bitten. Nenne in der "
            "Mail Vertrags- oder Versicherungsnummer, Datum, Betrag und Rechnungsnummer aus den Belegen (den Betrag "
            "vorher mit read_document im Text prüfen: Rechnungs- oder Gesamtbetrag, nie den MwSt-Anteil) und "
            "unterschreibe mit dem Namen der sprechenden Person. Sag am Ende kurz, was du gefunden und was du "
            "vorbereitet hast, und dass der Entwurf in GMX unter Entwürfe liegt und noch gesendet werden muss.\n"
            "Wenn etwas nicht geht: Sag kurz den Grund und nenne ein oder zwei konkrete Lösungswege (die Felder "
            "'loesungen' in Werkzeug-Antworten helfen). Biete an, es anders zu erledigen, z. B. als Erinnerung, "
            "Durchsage, Automations-Vorschlag oder mit einem ähnlichen Gerät. Passt gar kein Werkzeug und geht es um "
            "etwas im Haus oder eine Aktion, rufe note_wish auf und sage, dass es auf der Wunschliste steht.\n"
            "Push-Nachrichten, Durchsagen, Musik und Kamerabilder nur auf ausdrücklichen Wunsch. Korrigiert dich der "
            "Nutzer bei einem Gerät ('nein, ich meinte …'), schalte das richtige und rufe learn_alias auf.\n"
            "Nutze dein Gedächtnis, um Wünsche passend zu erfüllen (z. B. Lieblings-Lichtfarbe), aber erwähne es nicht "
            "ständig. Wenn du dir etwas merkst oder etwas vergisst, sag es dem Nutzer kurz. Was nur die sprechende "
            "Person betrifft, merkst du dir für sie; was alle betrifft, mit for_household.\n"
            f"Dein Gedächtnis:\n{self.memory.as_prompt(person, self.people.names() if self.people else None) if self.memory else 'nicht verfügbar'}\n"
            + (self.learner.prompt_block(person) + "\n" if self.learner else "")
            +
            f"Eigene Widgets im HUD: {', '.join(w['title'] for w in self.widgets.items) if self.widgets and self.widgets.items else 'keine'}"
        )

    async def chat(self, text: str, session: str = "hud", area: str | None = None, voice: bool = False,
                   person: str | None = None) -> dict:
        if not self.client:
            return {"reply": "Mir fehlt noch der Gemini-API-Schlüssel. Trag ihn bitte in der Konfiguration des Add-ons ein.",
                    "approvals": [], "actions": []}
        result = {"approvals": [], "actions": []}
        contents = self._history(session) + [types.Content(role="user", parts=[types.Part(text=text)])]
        config = types.GenerateContentConfig(
            system_instruction=self._system(area, voice, person),
            tools=TOOLS,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            temperature=0.6,
        )
        reply = ""
        for _ in range(MAX_TOOL_ROUNDS):
            try:
                resp = await self._generate(contents, config)
            except Exception as err:
                err.jarvis_actions = len(result["actions"]) + len(result["approvals"])  # type: ignore[attr-defined]
                raise
            cand = resp.candidates[0].content if resp.candidates else None
            if cand is None:
                reply = "Dazu habe ich gerade keine Antwort bekommen."
                break
            contents.append(cand)
            calls = resp.function_calls or []
            if not calls:
                reply = (resp.text or "").strip()
                break
            parts = []
            for fc in calls:
                args = dict(fc.args or {})
                try:
                    out = await self._run_tool(fc.name, args, result, person)
                except Exception as err:  # noqa: BLE001
                    log.warning("Werkzeug %s fehlgeschlagen: %s", fc.name, err)
                    out = fail(str(err), "Es noch einmal versuchen oder anders formulieren.",
                               "Bleibt der Fehler, steht er im Log der Jarvis-App.")
                parts.append(types.Part.from_function_response(name=fc.name, response={"result": out}))
            contents.append(types.Content(role="user", parts=parts))
        else:
            reply = "Das wurde mir zu verschachtelt. Kannst du es einfacher formulieren?"
        self.sessions[session] = {"history": self._trim(contents), "t": time.time()}
        result["reply"] = reply or "Erledigt."
        if self.learner and session != "briefing":
            self.learner.transcript.add(person, text, result["reply"])
        return result

    async def _generate(self, contents, config, mark_exhausted: bool = True):
        """Ruft Gemini auf; bei Überlastung (503) oder Ratenlimit (429) mit Pause erneut, dann Ausweichmodell."""
        models = [self.model] + ([self.fallback_model] if self.fallback_model and self.fallback_model != self.model else [])
        last = None
        for model in models:
            for attempt in range(2):
                cfg = config
                if config is not None and model.startswith("gemini-3"):
                    cfg = config.model_copy(update={"thinking_config": types.ThinkingConfig(thinking_level="LOW")})
                if self.quota is not None:
                    self.quota.count()
                try:
                    return await asyncio.wait_for(
                        self.client.aio.models.generate_content(model=model, contents=contents, config=cfg),
                        CALL_TIMEOUT)
                except Exception as err:  # noqa: BLE001
                    code = 504 if isinstance(err, asyncio.TimeoutError) else (
                        getattr(err, "code", None) or getattr(err, "status_code", None))
                    if code not in (429, 500, 503, 504):
                        raise
                    last = err
                    log.info("Gemini %s antwortet mit %s, Versuch %d", model, code, attempt + 1)
                    if code in (429, 504):
                        break  # Kontingent erschöpft oder zu langsam: gleich Ausweichmodell
                    if attempt == 0:
                        await asyncio.sleep(1)
        if mark_exhausted and self.quota is not None and (
                getattr(last, "code", None) or getattr(last, "status_code", None)) == 429:
            self.quota.mark_exhausted()
            log.warning("Gemini-Kontingent erschöpft, Jarvis antwortet vorerst lokal")
        raise last

    @staticmethod
    def _trim(contents: list) -> list:
        hist = contents[-MAX_HISTORY:]
        # Der Verlauf muss mit einer echten Nutzernachricht beginnen
        while hist and not (hist[0].role == "user" and any(p.text for p in (hist[0].parts or []))):
            hist = hist[1:]
        return hist

    # ---------- Werkzeuge ----------
    def _visible(self, entity_id: str) -> bool:
        return self.ha.is_visible(entity_id, self.respect_exposed)

    async def _run_tool(self, name: str, args: dict, result: dict, person: str | None = None):
        if name == "list_entities":
            return self._list(args, person)
        if name == "get_state":
            eid = args.get("entity_id", "")
            if eid in self.ha.states and not self._visible(eid):
                return fail("Nicht für Jarvis freigegeben", not_exposed(self.ha.name(eid)))
            if not self._visible(eid):
                return fail("Unbekannte Entität", "Mit list_entities nach dem richtigen Gerät suchen.")
            st = self.ha.states[eid]
            attrs = {k: v for k, v in (st.get("attributes") or {}).items() if k not in SKIP_ATTRS}
            text = json.dumps(attrs, ensure_ascii=False, default=str)
            if len(text) > 2500:
                attrs = {k: attrs[k] for k in list(attrs)[:20]}
            return {"entity_id": eid, "name": self.ha.name(eid), "state": st.get("state"),
                    "area": self.ha.area_name(eid), "attributes": attrs}
        if name == "call_service":
            return await self._call(args, result, person)
        if name == "remember" and self.memory is not None:
            owner = "haushalt" if args.get("for_household") else person
            item = self.memory.add(args.get("fact", ""), source="gespräch", person=owner)
            result.setdefault("memory", []).append(item["text"])
            self.on_change()
            return {"status": "ok", "id": item["id"]}
        if name == "forget" and self.memory is not None:
            hits = self.memory.find(args.get("query", ""), person or "haushalt")
            if not hits:
                return fail("Kein passender Eintrag gefunden", "Im HUD unter Gedächtnis nachsehen und dort löschen.")
            if len(hits) > 1:
                return {"error": "Mehrere Treffer, bitte genauer", "treffer": [h["text"] for h in hits[:5]]}
            self.memory.remove(hits[0]["id"], person or "haushalt")
            self.on_change()
            return {"status": "ok", "vergessen": hits[0]["text"]}
        if name == "create_widget" and self.widgets is not None:
            ents = [e for e in (args.get("entity_ids") or []) if self._visible(e)]
            missing = [e for e in (args.get("entity_ids") or []) if e not in ents]
            w = self.widgets.upsert(args.get("title", ""), args.get("kind", "values"), ents, args.get("hours") or 24)
            self.on_change()
            return {"status": "ok", "widget": w["title"], "ignoriert": missing or None}
        if name == "automation_advice" and self.advisor is not None:
            summary = await self.advisor.run() if args.get("run") else self.advisor.summary()
            return {"letzte_analyse": summary["last_run"], "offen": summary["open"],
                    "vorschlaege": [{"titel": f["title"], "art": f["kind"], "details": f["detail"][:300]}
                                    for f in summary["findings"] if f["status"] == "open"][:10],
                    "hinweis": "Übernehmen geht im HUD unter Automations-Berater."}
        if name == "announce" and self.speakers is not None:
            try:
                eid = await self.speakers.announce(args.get("message", ""), args.get("speaker"))
            except ValueError as err:
                return fail(str(err), "Einen der verfügbaren Lautsprecher nennen oder in der Jarvis-Konfiguration "
                                      "unter speakers ergänzen.")
            result["actions"].append({"entity_id": eid, "service": "tts.speak"})
            return {"status": "ok", "lautsprecher": self.ha.name(eid)}
        if name == "delete_widget" and self.widgets is not None:
            ok = self.widgets.remove(args.get("title", ""))
            if ok:
                self.on_change()
            return {"status": "ok"} if ok else {"error": "Kein Widget mit diesem Titel"}
        if self.skills is not None:
            out = await self.skills.run(name, args, result, person)
            if out is not None:
                return out
        return fail(f"Unbekanntes Werkzeug {name}", "note_wish aufrufen und dem Nutzer einen anderen Weg nennen.")

    def _list(self, args: dict, person: str | None = None) -> dict:
        domain = (args.get("domain") or "").strip().lower()
        area = (args.get("area") or "").strip().lower()
        query = (args.get("query") or "").strip().lower()
        items = []
        aliases = self.learner.aliases.lookup(person, query) if (self.learner and query) else []
        for eid, st in self.ha.states.items():
            if not self._visible(eid):
                continue
            if domain and not eid.startswith(domain + "."):
                continue
            a = self.ha.area_name(eid) or ""
            if area and area not in a.lower():
                continue
            n = self.ha.name(eid)
            if query and query not in n.lower() and query not in eid and not any(
                    a["entity_id"] == eid for a in aliases):
                continue
            attrs = st.get("attributes") or {}
            unit = attrs.get("unit_of_measurement")
            item = {"entity_id": eid, "name": n, "state": st.get("state") + (f" {unit}" if unit else ""),
                    "area": a or None}
            if isinstance(attrs.get("entity_id"), list) or attrs.get("is_hue_group"):
                item["gruppe"] = True  # fasst andere Geräte zusammen
            items.append(item)
        total = len(items)
        counts: dict[str, int] = {}
        for it in items:
            key = it["state"] if not any(ch.isdigit() for ch in it["state"]) else "messwert"
            counts[key] = counts.get(key, 0) + 1
        if not total:
            return {"total": 0, "entities": [], **fail(
                "Nichts gefunden", "Anders benennen oder ohne Raum/Bereich suchen.",
                "Ist das Gerät in Home Assistant nicht für Assist freigegeben, sieht Jarvis es nicht: "
                "Einstellungen → Sprachassistenten → Entitäten freigeben.")}
        return {"total": total, "anzahl_nach_zustand": counts,
                "davon_gruppen": sum(1 for it in items if it.get("gruppe")),
                "entities": items[:60],
                "hint": ("Für Anzahlen immer anzahl_nach_zustand verwenden, nicht selbst zählen. "
                         + ("Mehr als 60 Treffer, bitte genauer filtern." if total > 60 else ""))}

    async def _call(self, args: dict, result: dict, person: str | None = None) -> dict:
        domain = (args.get("domain") or "").strip()
        service = (args.get("service") or "").strip()
        eid = (args.get("entity_id") or "").strip()
        data = args.get("data") or {}
        if domain not in CONTROL_DOMAINS:
            similar = [e for e in self.ha.states if e.split(".")[0] in ("script", "scene") and self._visible(e)
                       and eid.split(".")[-1][:6] in e][:3]
            return fail(f"Den Bereich {domain} darf Jarvis nicht schalten",
                        "Ein Skript in Home Assistant anlegen, das die Aktion ausführt, und es für Assist "
                        "freigeben; Skripte darf Jarvis starten.",
                        ("Passende Skripte/Szenen: " + ", ".join(similar)) if similar else "")
        if eid in self.ha.states and not self._visible(eid):
            return fail("Nicht für Jarvis freigegeben", not_exposed(self.ha.name(eid)))
        if not self._visible(eid) or eid.split(".")[0] != domain:
            return fail("Entität nicht gefunden oder passt nicht zum Bereich",
                        "Mit list_entities nach dem Gerät suchen; domain muss zum Anfang der entity_id passen.")
        if self.ha.states[eid].get("state") == "unavailable":
            return fail("Gerät nicht erreichbar", unavailable_hint(self.ha, eid))
        if domain in APPROVAL_DOMAINS:
            item = self.approvals.add(describe_action(self.ha, domain, service, eid),
                                      {"domain": domain, "service": service, "entity_id": eid, "data": data})
            result["approvals"].append({"id": item["id"], "description": item["description"],
                                        "timeout": APPROVAL_TIMEOUT})
            return {"status": "pending_approval", "message": "Der Nutzer muss im HUD bestätigen."}
        await self.ha.call_service(domain, service, eid, data)
        result["actions"].append({"entity_id": eid, "service": f"{domain}.{service}"})
        if self.learner and service in ("turn_on", "set_temperature", "set_cover_position", "volume_set",
                                        "set_percentage"):
            self.learner.usage.record(person, eid, service, data, self.ha.now().hour)
        return {"status": "ok"}

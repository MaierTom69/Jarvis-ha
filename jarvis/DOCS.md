# Jarvis

Jarvis ist ein persönlicher Haus-Assistent mit eigenem HUD-Dashboard. Er nutzt Google Gemini
als Gehirn und liest und steuert dein Zuhause über Home Assistant.

## Konfiguration

| Option | Bedeutung |
|---|---|
| `gemini_api_key` | Dein Schlüssel aus Google AI Studio (aistudio.google.com). Ohne Schlüssel läuft nur das Dashboard. |
| `gemini_fallback_model` | Optional: Ausweichmodell, wenn das Hauptmodell überlastet ist. |
| `gemini_model` | Modellname, z. B. `gemini-3.8-flash`. Wenn Jarvis meldet, dass das Modell nicht existiert, trag ein aktuelles Flash-Modell aus AI Studio ein. |
| `assistant_name` | Name und Anrede, Standard „Jarvis“. |
| `respect_exposed_entities` | `true` (empfohlen): Jarvis sieht und schaltet nur Entitäten, die unter *Einstellungen → Sprachassistenten → Entitäten freigeben* für Assist freigegeben sind. |
| `favorite_entities` | Liste der Geräte für die Geräte-Karte, z. B. `light.wohnzimmer`. Leer = automatische Auswahl. |
| `weather_entity` | Wetter-Entität, leer = erste gefundene. |
| `calendar_entity` | Kalender für „Heute“, leer = erster gefundener. |
| `energy_entity` | Optional: Sensor mit dem Tagesverbrauch in kWh, z. B. aus dem Stromzähler. |
| `voice_pipeline` | Name der Sprach-Pipeline für das Mikrofon im HUD (Spracherkennung und -ausgabe). Leer = bevorzugte Pipeline. |
| `default_speaker` | Lautsprecher für Durchsagen ohne Raumangabe, z. B. `media_player.wohnzimmer_2` (HomePod über Music Assistant). |
| `speakers` | Optional: nur diese Lautsprecher für Durchsagen erlauben. Leer = alle Medienplayer. |
| `hud_reply_speaker` | Optional: Antworten aufs Sprechen im HUD auf diesem Lautsprecher statt im Browser abspielen (z. B. Wandtablet ohne Lautsprecher). |
| `tts_entity` / `tts_voice` | Sprachausgabe für Durchsagen, Standard Piper mit der Stimme `de_DE-thorsten-medium`. |
| `show_in_sidebar` | Jarvis-HUD in der Seitenleiste von Home Assistant anzeigen (Standard: an). |
| `install_integration` | Kopiert die Integration „Jarvis“ nach `custom_components` (danach HA neu starten). |

## Sicherheit

- Die Integration spricht das Add-on mit einem zufälligen Schlüssel an (gespeichert im Add-on, sichtbar im HUD unter „Einrichtung“).
- Will jemand per Sprachgerät ein Schloss öffnen, muss das im HUD bestätigt werden. Ist kein HUD offen, verfällt die Anfrage nach 30 Sekunden.
- Das HUD ist nur über Home Assistant (Ingress) erreichbar, also nur für angemeldete Nutzer.
- Schlösser und Alarmanlagen schaltet Jarvis nie selbst: Es erscheint immer ein Bestätigungsdialog.
  Ohne Antwort innerhalb von 30 Sekunden gilt das als abgelehnt.
- Jarvis darf nur diese Bereiche schalten: Licht, Schalter, Lüfter, Rollläden, Klima, Medien, Szenen,
  Skripte, Helfer-Schalter, Luftbefeuchter, Saugroboter, Taster, Schlösser (mit Freigabe).
- Gesprächsinhalte und die Namen und Zustände der abgefragten Geräte werden an Google Gemini gesendet.
  Im kostenlosen Tarif darf Google Eingaben zur Verbesserung seiner Dienste verwenden.

## Gedächtnis und Datenschutz

- Gemerkte Einträge liegen im Datenordner des Add-ons (`memory.json`) und sind in Backups des Add-ons enthalten.
- Bei jeder Anfrage werden alle Einträge als Kontext an Gemini geschickt. Speichere dort keine Passwörter oder Codes.
- Höchstens 100 Einträge à 300 Zeichen. Löschen jederzeit im HUD oder per Sprache.

## Automations-Berater

- Liest Automationen, deren letzte Abläufe und das Logbuch (21 Tage) von Licht, Schaltern, Lüftern, Rollläden und Medienplayern.
- Als „von Hand“ zählt jede Schaltung, die nicht von einer Automation, einem Skript oder einer Szene ausgelöst wurde.
- „Übernehmen“ legt eine neue Automation mit dem Präfix „Jarvis:“ an. Sie lässt sich wie jede andere bearbeiten oder löschen.
- Für die KI-Hinweise werden die Konfigurationen der aktiven Automationen (gekürzt) an Gemini geschickt.
- „Ablehnen“ blendet einen Vorschlag dauerhaft aus, „Später“ bis zur nächsten Analyse.

## Durchsagen und Wake-Word

- „Jarvis, sag in der Küche, dass das Essen fertig ist“ spricht den Satz auf dem Lautsprecher in der Küche.
  Über Music Assistant wird laufende Musik dabei kurz leiser und läuft danach weiter.
- Beim Start schreibt Jarvis die verfügbaren Wake-Words (openWakeWord) ins Log, z. B. für „Hey Jarvis“.
- Ein HomePod kann nicht zuhören, nur sprechen. Für „Hey Jarvis“ braucht es einen Voice-Satelliten
  (z. B. Home Assistant Voice Preview Edition). Dort „Hey Jarvis“ als Aktivierungswort und den Assistenten „Jarvis“ wählen.

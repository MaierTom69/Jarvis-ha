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
| `camera_entity` | Kamera für „Wer steht vor der Tür?“, Standard `camera.eingang`. |
| `notify_targets` | Optional: Push-Ziel je Person, z. B. `alex=mobile_app_iphone_von_alex`. Leer = automatisch über die Handys, die der Person in HA zugeordnet sind. |
| `device_persons` | Optional: Sprachgerät fest einer Person zuordnen, z. B. `<device_id>=maier` (für Voice-Geräte ohne Benutzer). |
| `briefing_time` | Uhrzeit für das tägliche Morgen-Briefing, z. B. `06:45`. Leer = aus. |
| `briefing_via` | `speaker` (Durchsage), `push` (an alle Personen mit Handy) oder `both`. |
| `briefing_speaker` | Lautsprecher für das Briefing, leer = `default_speaker`. |
| `briefing_entities` | Optional: Sensoren für das Briefing. Leer = PV-Prognose, Strompreis und Hausverbrauch, sofern vorhanden. |
| `learning_time` | Uhrzeit des nächtlichen Lernlaufs, Standard `03:30`. Leer = aus (Lernen per Knopf im HUD geht weiter). |
| `gemini_daily_limit` | Tageskontingent von Gemini (Aufrufe). Das HUD zeigt den Zähler und wird ab 80 % gelb. Der Tag zählt ab Mitternacht Pazifikzeit (9 Uhr bei uns), wie bei Google. Standard 250. |
| `quiet_hours` | Ruhezeit des Butlers, z. B. `22:00-07:00`. Dann nur Push, Warnungen bleiben laut. Leer = keine Ruhezeit. |
| `butler_max_per_hour` | Höchstens so viele Butler-Meldungen pro Stunde (Warnungen zählen nicht mit). Standard 6. |
| `butler_speaker` | Lautsprecher für Butler-Durchsagen, leer = `default_speaker`. |
| `butler_push_persons` | Wer Butler-Pushs bekommt, Standard nur `maier` (Thomas). |
| `butler_doorbell_speaker` / `butler_doorbell_volume` | Lautsprecher und Lautstärke (%) für die Klingel-Durchsage, Standard Küche mit 60 %. |
| `butler_windows` | Fenster- und Türkontakte für Frost und Ungewöhnliches. Leer = alle Kontakte mit Geräteklasse Fenster oder „Fenster“ im Namen. |
| `outdoor_temp_entity` | Außentemperatur für die Frost-Regel, leer = Wetterstation GW2000A. |
| `family_calendar` | Kalender für „Trag … ein“, Standard `calendar.family`. |
| `contracts_file` | Vertragsliste (CSV mit `;`), Standard `/share/vertraege/vertragsliste.csv`. Jarvis liest `share` nur. Vertragsnummern und Namen gibt Jarvis nicht weiter. |
| `web_search_per_day` | Höchstens so viele Web-Suchen am Tag, Standard 20. |
| `simulate_quota` | Nur zum Testen: Gemini gilt als erschöpft, es antwortet der lokale Agent. |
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

## Personen, Lernen und Wunschliste (ab 0.6)

- **Wer spricht:**
  - Im HUD erkennt Jarvis den angemeldeten Home-Assistant-Benutzer.
  - Bei Assist (App, Siri, Uhr) übernimmt das die Integration.
  - Der Benutzer muss in HA mit einer Person (`person.*`) verknüpft sein. Unbekannte Sprecher zählen als „Haushalt“.
- **Gedächtnis:**
  - Jeder Eintrag gehört einer Person oder dem Haushalt.
  - Eine Person sieht und nutzt nur ihre eigenen Einträge und die des Haushalts.
  - Einträge aus Version 0.5 gehören dem Haushalt.
- **Lernen:**
  - Eigene Begriffe (`aliases.json`) und Gewohnheiten (`usage.json`) entstehen ohne zusätzliche Gemini-Aufrufe.
  - Der nächtliche Lernlauf schickt die Gespräche des Tages (`transcript.json`, danach geleert) einmal pro Person
    an Gemini.
  - Gelernte Einträge sind im HUD markiert. Ein Filter verwirft alles, was nach Passwort, PIN oder Code aussieht.
- **Wunschliste** (`wishes.json`): Anfragen, für die Jarvis kein Werkzeug hat. Im HUD abhaken oder verwerfen.
  - Ab 0.7.2 liegt nach jeder Änderung eine Kopie unter `/share/jarvis/wuensche.json` (Option `wishes_export`,
    leer = aus). Dafür ist `share` jetzt beschreibbar; Jarvis schreibt dort nur in `jarvis/`.
  - „Was steht auf deiner Wunschliste?“ liest die offenen Wünsche vor (Werkzeug `list_wishes`).
- **Datenschutz:**
  - Kamerabilder (nur auf Nachfrage), Kalendertermine, To-do-Einträge und die Gespräche für den Lernlauf gehen
    an Google Gemini.
  - Im kostenlosen Tarif darf Google Eingaben zur Verbesserung seiner Dienste verwenden.
- **Timer und Erinnerungen** (`reminders.json`):
  - Sie überstehen einen Neustart; höchstens 20 sind gleichzeitig offen.
  - Ohne erreichbaren Lautsprecher kommt die Erinnerung als Push.

## Butler (ab 0.7)

Jarvis meldet sich selbst. Die Regeln lassen sich im HUD (Karte „Butler“) oder per Sprache („Schalte die Begrüßung aus“) an- und abschalten:

- **Klingel:** sagt beim Klingeln sofort, wer vor der Tür steht („An der Tür: ein Paketbote mit Paket“), auf `butler_doorbell_speaker` (Standard Küche) mit `butler_doorbell_volume` (Standard 60 %), auch in der Ruhezeit. Nur wenn das Kamerabild nicht auswertbar ist (Kontingent, Fehler), kommt „Es klingelt an der Haustür“. Die Ansage in der Automation „Türklingel Eingang“ entfällt dafür.
- **Begrüßung:** erkennt die Gesichtserkennung am Eingang eine Person, die vorher weg war, sagt Jarvis „Willkommen zu Hause“. Nicht in der Ruhezeit.
- **NINA-Warnungen:** Durchsage und Push, auch nachts.
- **Frost:** Durchsage (ab 0.7.3, außer in der Ruhezeit) und Push, wenn ein Fenster oder eine Tür 15 Minuten offen ist und es draußen unter 2 Grad hat.
- **Ungewöhnliches:** Push, wenn ein Kontakt zu einer Stunde öffnet, in der er in den letzten 21 Tagen nie geöffnet wurde.
- **Wäsche:** standardmäßig aus, weil die Automationen „Waschmaschine/Trockner fertig“ das schon melden.

## Ausfallsicherheit

Ist das Gemini-Kontingent erschöpft oder Gemini nicht erreichbar, antwortet der eingebaute Agent von Home Assistant. Grundbefehle wie „Licht im Wohnzimmer an“ gehen also weiter. Nach einem erschöpften Kontingent fragt Jarvis 15 Minuten lang gar nicht erst bei Gemini. Ist die App selbst nicht erreichbar, leitet die Integration den Satz ebenfalls an den lokalen Agenten weiter (Integration 0.5.0, danach Home Assistant neu starten).

## Wissen und Wetter (ab 0.8)

- Empfehlungen und Allgemeinwissen (Restaurants, Serien, Erklärungen) beantwortet Jarvis aus dem Wissen von Gemini, mit dem Hinweis „nicht tagesaktuell geprüft“, wenn sich etwas ändern kann. Solche Fragen landen nicht mehr auf der Wunschliste.
- Die Google-Websuche gibt es im kostenlosen Gemini-Tarif nicht. Scheitert sie, antwortet Jarvis trotzdem.
- Werkzeug `weather_forecast`: Vorhersage für jeden Ort bis 16 Tage über Open-Meteo (kostenlos, ohne Schlüssel). An Open-Meteo gehen nur Ortsname und Koordinaten.

## Unterlagen und Aufträge (ab 0.9)

Ein Mac-Programm (`dokumente_index`, im Repo claude-ha unter `mail/mac/`) spiegelt die Ablage
„Dokumente/NN …“ aus der iCloud nach `/share/jarvis/dokumente/dateien/` und schreibt
`/share/jarvis/dokumente/index.json` mit dem Text jedes Dokuments. Eingescannte Briefe werden dabei per
Texterkennung von macOS gelesen (einmal je Datei).

Werkzeuge:
- `search_documents`: unscharfe Suche, auch bei Hörfehlern in Namen.
  Liefert Pfad, Datum, erkannte Beträge, Mailadressen und einen Auszug.
- `read_document`: Text abschnittsweise lesen. IBAN, BIC, Kontonummern, Steuer-ID und Kartennummern werden
  vorher geschwärzt.
- `draft_email`: neue Mail als Entwurf in GMX (Ordner Entwürfe), mit Dokumenten als Anhang. Jarvis sendet nie.
  Empfänger müssen in den Unterlagen oder der Vertragsliste stehen oder vom Nutzer bestätigt sein.

Damit erledigt Jarvis Aufträge wie „Schau, ob eine Versicherung die Brille zahlt, und schreib denen“:
suchen, prüfen, Entwurf mit Rechnung anlegen. Optionen: `documents_dir`, `drafts_dir`.

Hinweis Datenschutz: An Gemini gehen nur die Auszüge und Abschnitte, die Jarvis für die Frage liest. Im
kostenlosen Gemini-Tarif darf Google Eingaben auswerten.


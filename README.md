# Jarvis für Home Assistant

Eigenes Home-Assistant-Add-on: HUD-Dashboard und Haus-Assistent mit Google Gemini,
gebaut für den Raspberry Pi 5.

## Stand: Etappe 4

- HUD mit animiertem Kern, Räumen (Temperatur, Luftfeuchte), Geräten mit Schaltern,
  Systemstatus des Pi, Wetter, Kalender und optionalem Stromverbrauch, alles live
- Text-Chat mit Gemini, der Zustände liest und Geräte schaltet
- Schlösser nur nach Bestätigung im HUD
- **Neu:** Integration „Jarvis“ für Home Assistant: Jarvis wird zum Gesprächsagenten für Assist.
  Voice-Satelliten („Hey Jarvis“), die Home-Assistant-App auf iPhone/iPad/Apple Watch und Siri-Kurzbefehle
  sprechen damit alle mit demselben Jarvis. Der Raum des Sprachgeräts wird mitgegeben
  („Licht an“ schaltet das Licht im Raum des Geräts).
- **Neu:** Sprechen direkt im HUD (Kern antippen), Antworten werden vorgelesen. Braucht HTTPS.
- **Neu:** Das HUD zeigt Sprachgeräte, spiegelt deren Zustand im Kern und zeigt deren Gespräche.
  Will jemand per Sprache die Tür öffnen, fragt das HUD nach.

- **Neu (Etappe 3):** Gedächtnis. „Merk dir: …“ speichert Vorlieben und Fakten dauerhaft. Jarvis nutzt sie
  in jedem Gespräch, im HUD kannst du alles sehen, ergänzen und löschen („Vergiss …“ geht auch per Sprache).
- **Neu (Etappe 3):** Eigene Widgets per Sprache: Werte, Balken, Schalter oder Verlaufskurven,
  z. B. „Zeig mir die Temperaturen aller Räume als Balken“. Entfernen per × oder „Lösch das Widget …“.

- **Neu (Etappe 4):** Automations-Berater. Läuft sonntags gegen 3 Uhr (und auf Knopfdruck) und findet:
  Automationen, die nicht laden oder mit Fehler abbrechen, Verweise auf nicht mehr vorhandene Geräte,
  Überschneidungen, Modus „single“ bei Bewegungslicht, Geräte-IDs statt Entitäten, nie oder lange nicht
  gelaufene Automationen sowie wiederkehrende Handgriffe aus dem Logbuch der letzten 21 Tage
  (z. B. „Küchenlicht werktags gegen 18:30 von Hand an“). Dazu bis zu 5 KI-Hinweise von Gemini.
  Gewohnheiten lassen sich per Klick als **neue** Automation übernehmen. Bestehende Automationen
  verändert Jarvis nie, dafür gibt es „In HA öffnen“. Neue Vorschläge melden sich als Benachrichtigung.
- **Neu (0.5):** Durchsagen auf Lautsprechern im Haus (HomePod, Küche, Garten) per Sprache:
  „Sag in der Küche, dass das Essen fertig ist“.

- **Neu (Etappe 5, 0.6):** Neue Werkzeuge:
  - Kalender lesen, To-do-Listen lesen, ergänzen und abhaken
  - Verlauf („Wie kalt war es heute Nacht?“)
  - Push aufs Handy einer Person
  - Timer und Erinnerungen als Durchsage oder Push; sie überstehen einen Neustart
  - Kamerabild deuten („Wer steht vor der Tür?“)
  - Morgen-Briefing, auf Wunsch täglich zu einer festen Uhrzeit
  - Musik über Music Assistant
- **Neu (0.6):** **Getrenntes Gedächtnis pro Person.**
  - Jarvis erkennt, wer spricht: im HUD am angemeldeten HA-Benutzer, bei Assist über die Integration.
  - Jede Person sieht nur ihre eigenen Einträge und die des Haushalts.
  - Gesprächsverlauf, Timer und Erinnerungen sind ebenfalls getrennt.
- **Neu (0.6):** **Jarvis lernt dazu.**
  - Eigene Begriffe nach Korrekturen („nein, ich meinte die Stehlampe“)
  - Gewohnheiten beim Schalten: Helligkeit, Farbtemperatur und Temperatur je Tageszeit
  - Nächtlicher Lernlauf: pro Person ein Gemini-Aufruf über die Gespräche des Tages. Die gelernten Einträge
    sind im HUD markiert und lassen sich löschen.
- **Neu (0.6):** **Lösungsvorschläge.**
  - Geht etwas nicht, nennt Jarvis den Grund und konkrete Wege, z. B. die Entität freigeben, die Batterie
    prüfen oder ein Skript anlegen.
  - Anfragen ohne passendes Werkzeug landen auf der Wunschliste „Was Jarvis noch nicht kann“ im HUD.

- **Neu (0.7):** **Proaktiver Butler** (Klingel mit Kamerabeschreibung, Begrüßung an der Tür, NINA, Frost bei
  offenem Fenster, ungewöhnliche Öffnungszeiten) mit Ruhezeiten und Limit, im HUD schaltbar.
- **Neu (0.7):** Termine in den Familienkalender eintragen, Energie-Berater („Wann soll ich waschen?“), Web-Suche
  über Google, Fragen an die Vertragsliste, GMX-Statistik.
- **Neu (0.7):** Freigaben werden live nachgeladen. Gemini-Zähler im HUD; ohne Gemini antwortet der lokale Agent.

- **Neu (0.7.4):** Durchsagen über Music Assistant kommen nicht mehr doppelt, wenn AirPlay lange zum Anlaufen braucht, und nie mit Gong (der bleibt der Alarmierung vorbehalten).
- **Neu (0.7.3):** Die Frost-Regel sagt ein offenes Fenster zusätzlich über den Lautsprecher an.
- **Neu (0.7.2):** Die Wunschliste wird nach `/share/jarvis/wuensche.json` gespiegelt und lässt sich per Sprache abfragen.

- **Neu (0.9.1):** Betragserkennung in Scans robuster (MwSt-Zeilen zählen nicht, Datumsangaben sind keine Beträge); Jarvis prüft Beträge vor einer Mail im Dokumenttext.
- **Neu (0.9):** Unterlagen: Jarvis durchsucht die gespiegelte iCloud-Ablage (auch Scans per Texterkennung), liest Dokumente und erledigt Aufträge wie „Zahlt eine Versicherung die Brille? Dann schreib denen“ als GMX-Entwurf mit Anhang. Er sendet nie selbst.
- **Neu (0.8):** Wettervorhersage für beliebige Orte (Open-Meteo, ohne Schlüssel). Empfehlungen und Allgemeinwissen beantwortet Jarvis aus eigenem Wissen statt über die Web-Suche, und er kann erklären, wie er aufgebaut ist.

## Installation auf dem Raspberry Pi (lokales Add-on)

1. In Home Assistant das Add-on **Samba share** oder **Advanced SSH & Web Terminal** installieren.
2. Den Ordner `jarvis` (aus diesem Projekt) nach `/addons/jarvis` auf den Pi kopieren.
3. *Einstellungen → Add-ons → Add-on Store* → Menü oben rechts (⋮) → **Nach Updates suchen**.
   Unter „Lokale Add-ons“ erscheint **Jarvis**.
4. Installieren. Das erste Bauen dauert auf dem Pi einige Minuten.
5. Im Reiter **Konfiguration** den Gemini-API-Schlüssel eintragen, speichern, Add-on starten.
6. **In Seitenleiste anzeigen** aktivieren. Jarvis erscheint dann links im Menü.
7. Unter *Einstellungen → Sprachassistenten → Entitäten freigeben* festlegen, was Jarvis sehen darf.
8. Home Assistant einmal neu starten: Das Add-on hat die Integration „Jarvis“ nach
   `custom_components` kopiert. Danach unter *Geräte & Dienste* „Jarvis gefunden“ bestätigen.
   Erscheint nichts: *Integration hinzufügen → Jarvis*, Adresse (bei Installation aus diesem Repository `http://12cc1831-jarvis:8099`) und Schlüssel stehen im HUD unter „Einrichtung“.
9. *Einstellungen → Sprachassistenten → Assistent hinzufügen*: Gesprächsagent **Jarvis**,
   dazu Spracherkennung (z. B. Whisper-Add-on oder Home Assistant Cloud) und Sprachausgabe
   (z. B. Piper-Add-on mit deutscher Stimme). Als bevorzugt markieren.
10. Voice-Satellit: Wake-Word „Hey Jarvis“ wählen. iPhone/iPad: in der App bei Assist „Jarvis“ wählen.

### Was nicht geht

- **HomePod:** Apple lässt kein fremdes Wake-Word und keinen Mikrofonzugriff zu. Er kann Antworten
  als AirPlay-Lautsprecher abspielen. Per Siri kannst du einen Kurzbefehl der Home-Assistant-App starten.
- **Mikrofon im HUD ohne HTTPS:** Browser erlauben das Mikrofon nur über HTTPS
  (z. B. Home Assistant Cloud oder eigenes Zertifikat). Ohne HTTPS bitte Assist in der App nutzen.

Alternativ als Add-on-Repository über GitHub: Projekt in ein eigenes Repository legen,
in `repository.yaml` und `jarvis/config.yaml` die URL eintragen und das Repository im Add-on Store hinzufügen.

## Entwicklung ohne Add-on

```bash
pip install -r jarvis/requirements.txt
cd jarvis/app
HA_URL=http://homeassistant.local:8123 HA_TOKEN=<langlebiges Token> GEMINI_API_KEY=<Schlüssel> python3 main.py
# dann http://localhost:8099 öffnen
```

## Aufbau

```
jarvis/
  config.yaml, build.yaml, Dockerfile   Add-on-Definition
  app/main.py        Webserver, API, Live-Updates per WebSocket
  app/ha.py          Verbindung zu Home Assistant
  app/brain.py       Gemini mit Werkzeugen und Freigaben
  app/dashboard.py   Daten für das HUD, Systemwerte des Pi
  app/voice.py       Spracherkennung und Sprachausgabe über die Assist-Pipeline
  app/bootstrap.py   Schlüssel, Installation der Integration, Discovery
  app/store.py       Gedächtnis und eigene Widgets (JSON im Add-on-Datenordner)
  app/advisor.py     Automations-Berater (Prüfungen, Gewohnheiten, KI-Hinweise)
  app/integration/jarvis/   Home-Assistant-Integration (Gesprächsagent)
  app/static/        HUD (HTML, CSS, JavaScript)
tests/               Tests der Integration (pytest-homeassistant-custom-component)
```

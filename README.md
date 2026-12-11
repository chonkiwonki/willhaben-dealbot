# willhaben-dealbot

Überwacht willhaben.at-Suchen und schickt dir eine **Telegram-Nachricht**, sobald eine **neue Anzeige** erscheint oder der **Preis einer beobachteten Anzeige sinkt**.

Alles läuft lokal auf deinem Computer. Keine Programmierkenntnisse nötig: exe doppelklicken, `config.ini` ausfüllen, fertig.

## Wie es funktioniert

- Die JSON-Endpunkte der willhaben-Weboberfläche werden abgefragt (Suche mit Keyword, Kategorie, Preisbereich, Bundesland; Anzeigen-Details über `publicapi.willhaben.at`).
- Der User-Agent kennzeichnet das Tool eindeutig (`willhaben-dealbot/1.0 ...`).
- Pro Suchprofil **maximal 1 Abfrage alle 3 Minuten** (`min_interval_seconds` in der config.ini). Bei Fehlern wird mit **Exponential-Backoff** automatisch wiederholt (5 s, 10 s, 20 s, ... bis max. 120 s).
- Gesehene Anzeigen werden in einer lokalen **SQLite-Datenbank** gespeichert (ID, Titel, Preis, Erstellt-Datum, zuletzt gesehener Preis).
- Erkannt werden: (a) neue Anzeigen, (b) Preissenkungen.
- **Deal-Bewertung:** Pro Suchprofil wird der gleitende Median-Preis aller beobachteten Anzeigen in der Tabelle `price_stats` geführt. Der Deal-Score einer Anzeige ist die Ersparnis gegenüber diesem Median in Prozent. Eine neue Anzeige wird nur per Telegram gemeldet, wenn der Deal-Score die pro Profil einstellbare Schwelle erreicht (`deal_threshold_percent`, Default 35 %); Preissenkungen werden immer gemeldet. Dieselbe Anzeige löst innerhalb von 24 h keinen Wiederholungsalarm aus.
- **Ausschlussfilter:** Anzeigen deren Titel oder Beschreibung Wörter aus `default_exclude_keywords` (Default: `defekt, ersatzteil, tausch, bastler`) oder die pro Profil in `exclude_keywords` enthalten, werden nicht gemeldet.
- Zwischen den Abfragen wird ein **Zufalls-Jitter von 0–60 Sekunden** eingelegt (zusätzlich zum 3-Minuten-Takt), damit das Abrufmuster menschlich wirkt.
- Bei Treffer geht eine Telegram-Nachricht mit **Titel, Preis, Link, Minuten seit Einstellung, Deal-Score und Median-Preis** raus.

## Voraussetzungen

- Windows 10/11 (geht auch mit macOS/Linux) mit installiertem **Python 3.10+** – beim Installieren den Haken **„Add Python to PATH"** setzen.
- Einen **Telegram-Bot** (kostenlos, siehe unten).

## Schritt-für-Schritt-Setup

### 1. Telegram-Bot anlegen (2 Minuten)

1. In Telegram nach **@BotFather** suchen und `/newbot` senden.
2. Namen vergeben, z. B. `Mein Dealbot` → BotFather schickt dir den **Token** (sieht aus wie `123456789:ABCdef...`). Token kopieren.
3. Deinen Bot starten (`/start`) und nach **@userinfobot** suchen → der schickt dir deine **Chat-ID** (eine Zahl). Chat-ID kopieren.

### 2. Programm vorbereiten

1. Diesen Ordner auf deinen PC kopieren (z. B. `C:\willhaben-dealbot`).
2. `config.ini.example` nach **`config.ini`** umbenennen (Doppelklick → „Umbenennen", Dateiendung `.ini` behalten).
3. `config.ini` mit einem Texteditor öffnen (Rechtsklick → „Öffnen mit“ → Editor) und ausfüllen:

```ini
[DEFAULT]
telegram_bot_token = 123456789:ABCdef...   ; Token von @BotFather
telegram_chat_id = 123456789                ; deine Chat-ID
min_interval_seconds = 180                  ; max. 1 Suche alle 3 Minuten
db_path = dealbot.db

[search:iphone]
keywords = iphone 14
category_id =                               ; leer = alle Kategorien
price_min =
price_max = 800
exclude_keywords = defekt, gesperrt, tauschen
bundesland = wien                           ; leer = ganz Österreich
```

Beliebig viele solcher `[search:...]`-Abschnitte sind möglich. Erklärungen zu jedem Feld stehen direkt in der Datei als Kommentare.

4. Telegram-Verbindung testen:

```
python dealbot.py test-telegram
```

Du bekommst sofort „✅ willhaben-dealbot: Telegram-Verbindung funktioniert!".

### 3. exe bauen (damit „Doppelklick" funktioniert)

Im Ordner des Projekts in der Eingabeaufforderung (`cmd`) ausführen:

```
pip install pyinstaller
pyinstaller --onefile --name willhaben-dealbot dealbot.py
```

Danach liegt im Unterordner `dist` die Datei **`willhaben-dealbot.exe`**. Diese zusammen mit der ausgefüllten `config.ini` in **einen gemeinsamen Ordner** legen und die exe **doppelklicken**. Die Datenbank `dealbot.db` wird automatisch daneben angelegt.

### 4. Dealbot laufen lassen

- Doppelklick auf die exe (oder `python dealbot.py run`) startet die Dauerüberwachung. Alle 3 Minuten wird jedes Suchprofil einmal abgefragt. Beenden mit `Strg+C` im Konsolenfenster.
- Einmalig testen: `python dealbot.py run --once` bzw. `willhaben-dealbot.exe run --once`.
- Übersicht aller gespeicherten Anzeigen: `python dealbot.py list`.

**Tipp Autostart:** Die exe (mit `config.ini` daneben) in den Windows-Autostart-Ordner legen (`Win+R` → `shell:startup`).

## Befehle

| Befehl | Bedeutung |
|---|---|
| `run` | Dauerüberwachung (alle Profile im konfigurierten Abstand) |
| `run --once` | genau ein Prüfdurchlauf |
| `test-telegram` | Testnachricht an Telegram |
| `list` | alle gespeicherten Anzeigen anzeigen |

Optionen: `--config PFAD` (andere config.ini), `--db PFAD` (andere Datenbank), `-v` (mehr Log-Ausgabe).

## Datenbank

SQLite-Datei `dealbot.db` im Programmordner:

- `ads`: Anzeigen-ID, Profil, Titel, aktueller Preis, Erstellt-Datum, zuletzt gesehener Preis, Zeitpunkt des letzten Alarms, Zeitpunkte
- `price_stats`: gleitender Median-Preis und Anzahl der berücksichtigten Anzeigen pro Suchprofil
- `events`: Protokoll aller Treffer (neu / Preissenkung)
- `state`: letzter Lauf pro Suchprofil (für das 3-Minuten-Limit)

## Tests entwickeln

```
pip install -r requirements.txt
pytest
```

Alle 44 Tests laufen mit gemockten API-Antworten – es wird kein echtes Netzwerk angefragt.

## Hinweise

- Das Tool nutzt die öffentlichen JSON-Endpunkte der willhaben-Weboberfläche. Die genauen Endpunkt-Adressen und Parameter stehen als Konstanten oben in `willhaben_dealbot/api.py` und können bei Änderungen durch willhaben dort angepasst werden.
- Bitte die Nutzungsbedingungen von willhaben.at beachten; durch das 3-Minuten-Limit und Backoff wird die Seite geschont.
- Token und Chat-ID nie weitergeben – die `config.ini` liegt nur lokal auf deinem Rechner.

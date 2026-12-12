# willhaben-dealbot

Überwacht willhaben.at-Suchen und meldet **neue Anzeigen** sowie **Preissenkungen** — als Windows-Toast (mit Sound, Klick öffnet die Anzeige) und/oder als Push über **ntfy.sh** aufs Handy.

Alles läuft lokal auf deinem Computer. Keine Programmierkenntnisse nötig: exe doppelklicken, `config.ini` ausfüllen, fertig.

## Bedienung: alles über die GUI

Die exe **WillhabenDealbot.exe** (aus den Releases, siehe unten) startet eine grafische Oberfläche (dunkles Theme, 1100x700) — es ist kein Konsolenfenster nötig:

- **Start/Stop-Button** oben links startet/beendet die Überwachung; daneben siehst du den Status („läuft“) und „nächste Abfrage in X Sekunden“. Das Monitoring läuft in einem Hintergrund-Thread, die GUI bleibt immer bedienbar; Stop beendet sauber.
- **Tab „Deals“:** Live-Tabelle aller Deals mit **Profil- und Feedback-Spalte**, Spalten-Sortierung per Klick auf den Kopf, Filter (Profil, Score ab X, Textsuche im Titel), **Rechtsklick auf eine Zeile** → „✅ Echter Deal / ❌ Fehlalarm / 💰 Gekauft (Preis)“ (wird in `deal_feedback` gespeichert und als Symbol in der Zeile markiert), **📄 CSV-Export** (Standard: Downloads). **Doppelklick** öffnet die Anzeige im Browser. Darunter ein Log (max. 200 Zeilen).
- **Tab „Suchprofile“:** alle Profile aus der `config.ini` werden angezeigt und können **hinzugefügt, bearbeitet und gelöscht** werden. „💾 In config.ini speichern“ schreibt die Änderungen zurück in die Datei — die exe funktioniert danach auch ohne GUI weiter.
- **Tab „Statistik“:** Median-Preisverlauf als Diagramm, Zähler „Deals heute“/„aktive Profile“ sowie **Kalibrierungs-Vorschau** (Trefferquote echte Deals der letzten 30 Tage je Profil mit Hinweis zur Schwelle).
- **Erststart ohne config.ini:** geführter Einrichtungsdialog fragt ntfy-Topic, Suchbegriff und Preisbereich ab und legt automatisch ein Profil an.
- **Akustik-Alert + Fensterblinken** bei jedem Deal (in den Einstellungen mit Lautstärke-Regler ein-/ausschaltbar).
- **Stille-Fehler-Erkennung:** liefert ein Profil über 2 Stunden null Ergebnisse, obwohl ein Median bekannt ist, erscheint die Warnung „Profil X liefert seit über 2h keine Daten – API prüfen“ im Log und in der Statusanzeige.
- **„📋 Diagnose kopieren“** legt die letzten 100 Log-Zeilen in die Zwischenablage.
- **Selbsttest beim Start** prüft config, willhaben-API und ntfy und zeigt das Ergebnis als Ampel-Statuszeile (🟢/🔴) im Hauptfenster.
- **Systray:** Fenster schließen minimiert in den Systray (Tray-Icon mit Menü: Öffnen / Monitoring Start/Stopp / Beenden). Toast-Benachrichtigungen laufen im Tray-Modus weiter.

Die `config.ini` bleibt als **optionale Feinjustierung** (z. B. Kategorie-IDs, Deal-Schwellen, globale Ausschlussliste) — alles Wesentliche geht aber über die GUI.

## Erster Tag – was beim ersten Start passiert

1. **Einrichtung:** ohne `config.ini` öffnet die GUI einen Assistenten: ntfy-Topic eintragen und die vorgefertigten Profile per Häkchen übernehmen (thermomix, skitouren, dewalt_set, iphone13 sind vorausgewählt). Danach liegt eine fertige `config.ini` vor.
2. **Warm-up (sofort, ohne Wartezeit):** Beim ersten Start eines Profils liest der Dealbot die **300 neuesten Anzeigen** der Suche (Fortschritt im GUI-Log: „Profil X: Warm-up läuft... 123/300") und berechnet daraus den Median-Preis. Danach ist der Deal-Score sofort einsatzbereit. Ein Warm-up wird **nie wiederholt**, solange `price_stats` Daten hat.
3. **Bestätigung:** nach dem Warm-up kommt eine Zusammenfassung als Windows-Toast und im GUI-Log: „X Profile überwacht, Y Median-Preise bereit, Z Anzeigen im Blick – los geht's!". Über die Test-Buttons („🪟 Toast-Test“, „📣 ntfy-Test“) lässt sich die Benachrichtigungs-Kette sofort verifizieren.
4. **Wann kommt der erste Deal-Alert?** In aktiven Kategorien (iPhone, LEGO Technic, PS5) realistisch **innerhalb von Stunden**. Manche Profile melden tagelang nichts — das ist normal, wenn der Markt gerade keine Ausreißer hat.
5. **Kette testweise prüfen:** Schwelle eines Profils in der GUI oder `config.ini` vorübergehend senken (z. B. auf 5 %), dann erscheinen auch durchschnittliche Angebote als Deal — danach wieder zurückstellen.

## Warum sehe ich keine Zubehör-Treffer mehr?

Die Relevanz-Regeln greifen auf vier Ebenen:
1. **Kategorie serverseitig:** jedes Profil hat `category_path` (z. B. `smartphones-handys-2722`) — die Suche läuft direkt in dieser Kategorie, Zubehör-Kategorien (z. B. `zubehoer-handy-telefonie-2750`) kommen gar nicht erst zurück.
2. **Preis serverseitig + clientseitig:** `price_from`/`price_to` in der Such-URL; zusätzlich strikter Client-Filter nach dem Parsen (im Log vermerkt, falls der Serverfilter nicht wirkt).
3. **Ausschlusswörter:** global `default_exclude_keywords` (inkl. huelle/huelse/case/panzerglas/etui/zu verschenken ...) + pro Profil; Matching case-insensitiv mit Umlaut-Normalisierung (hülle = huelle).
4. **Keyword im Titel:** das Such-Keyword muss im **Titel** stehen — „Zubehör Set … passend für iPhone 13“ (nur Beschreibung) fällt raus. Gratis/0 € und „zu verschenken“ sind generell kein Preis (kein Alert, kein Deal-Score, kein Median-Einfluss).

Alte Mediane ggf. neu berechnen: `python dealbot.py recalc-medians` (zeigt Vorher/Nachher je Profil).

## Wie es funktioniert

- Die JSON-Endpunkte der willhaben-Weboberfläche werden abgefragt (Suche mit Keyword, Kategorie, Preisbereich, Bundesland; Anzeigen-Details über `publicapi.willhaben.at`).
- Der User-Agent kennzeichnet das Tool eindeutig (`willhaben-dealbot/1.0 ...`).
- Pro Suchprofil ein konfigurierbares Mindestintervall zwischen zwei Abfragen (`min_interval_seconds`, Default 60 s + Jitter). Bei Fehlern wird mit **Exponential-Backoff** automatisch wiederholt (5 s, 10 s, 20 s, ... bis max. 120 s).
- Gesehene Anzeigen werden in einer lokalen **SQLite-Datenbank** gespeichert (ID, Titel, Preis, Erstellt-Datum, zuletzt gesehener Preis).
- Erkannt werden: (a) neue Anzeigen, (b) Preissenkungen.
- **Deal-Bewertung:** Pro Suchprofil wird der gleitende Median-Preis aller beobachteten Anzeigen in der Tabelle `price_stats` geführt. Der Deal-Score einer Anzeige ist die Ersparnis gegenüber diesem Median in Prozent. Eine neue Anzeige wird nur gemeldet, wenn der Deal-Score die pro Profil einstellbare Schwelle erreicht (`deal_threshold_percent`, Default 35 %); Preissenkungen werden immer gemeldet. Dieselbe Anzeige löst innerhalb von 24 h keinen Wiederholungsalarm aus.
- **Ausschlussfilter:** Anzeigen deren Titel oder Beschreibung Wörter aus `default_exclude_keywords` (Default: `defekt, ersatzteil, tausch, bastler`) oder die pro Profil in `exclude_keywords` enthalten, werden nicht gemeldet.
- Zwischen den Abfragen wird ein **Zufalls-Jitter von 0–60 Sekunden** eingelegt (zusätzlich zum 3-Minuten-Takt), damit das Abrufmuster menschlich wirkt.
- Bei Treffer: **Windows-Toast** mit Titel `Deal: {Artikel} {Preis} EUR (-{Score}%)` (Klick öffnet die Anzeige im Browser) und **ntfy.sh-Push** (Titel + Link in der Nachricht), dazu Akustik-Alert und Fensterblinken.

## Voraussetzungen

- Windows 10/11 (geht auch mit macOS/Linux) mit installiertem **Python 3.10+** – beim Installieren den Haken **„Add Python to PATH"** setzen.
- Einen **ntfy.sh-Topic** (kostenlos, siehe unten). Für Windows-Toasts brauchst du nichts weiter.

## Schritt-für-Schritt-Setup

### 1. ntfy.sh-Topic anlegen (2 Minuten)

1. [ntfy.sh](https://ntfy.sh) öffnen (oder die ntfy-App installieren) und ein **Topic** anlegen, z. B. `willhaben-dana-x7k2p` — das ist wie ein geheimer Kanalname.
2. Topic notieren. In der App das Topic abonnieren, dann kommen Pushs direkt aufs Handy.

### 2. Programm vorbereiten

1. Diesen Ordner auf deinen PC kopieren (z. B. `C:\willhaben-dealbot`).
2. `config.ini.example` nach **`config.ini`** umbenennen (Doppelklick → „Umbenennen", Dateiendung `.ini` behalten).
3. `config.ini` mit einem Texteditor öffnen (Rechtsklick → „Öffnen mit“ → Editor) und ausfüllen:

```ini
[DEFAULT]
ntfy_topic = willhaben-dana-x7k2p           ; dein ntfy.sh-Topic (leer = Kanal aus)
sound_enabled = ja                          ; Akustik-Alert bei Deals
sound_volume = 80                          ; Lautstärke 0-100
min_interval_seconds = 60                   ; Mindestabstand zwischen zwei Suchen pro Profil
db_path = data/dealbot.db

[search:iphone]
keywords = iphone 14
category_id =                               ; leer = alle Kategorien
price_min =
price_max = 800
exclude_keywords = defekt, gesperrt, tauschen
bundesland = wien                           ; leer = ganz Österreich
```

Beliebig viele solcher `[search:...]`-Abschnitte sind möglich. Erklärungen zu jedem Feld stehen direkt in der Datei als Kommentare.

4. Benachrichtigung testen (in der GUI genügen die Buttons „🪟 Toast-Test“ / „📣 ntfy-Test“):

```
python dealbot.py test-notify
```

### 3. exe herunterladen (damit „Doppelklick" funktioniert)

Die GUI-exe wird automatisch gebaut und als Release veröffentlicht, sobald ein Tag `v*` gepusht wird (Workflow `.github/workflows/build-exe.yml`, baut mit `pyinstaller --onefile --windowed --icon icon.ico` — also **ohne schwarzes Konsolenfenster**):

Die fertige exe wird automatisch gebaut und als Release veröffentlicht, sobald ein Tag `v*` gepusht wird (Workflow `.github/workflows/build-exe.yml`):

1. Auf der GitHub-Seite des Repos zu **Releases** gehen.
2. Beim neuesten Release die Datei **`WillhabenDealbot.exe`** herunterladen.
3. Die exe in einen **eigenen Ordner** legen (z. B. `C:\willhaben-dealbot`) und die Datei `config.ini.example` aus dem Repo daneben kopieren und in **`config.ini`** umbenennen.
4. `config.ini` mit einem Texteditor öffnen (Rechtsklick → „Öffnen mit“ → Editor), ntfy-Topic eintragen und die Suchprofile anpassen.
5. **`WillhabenDealbot.exe` doppelklicken** – die Datenbank wird automatisch im Ordner `data/` daneben angelegt.

Zum Selbstbauen: `pip install -r requirements.txt pyinstaller` und `pyinstaller --onefile --windowed --name WillhabenDealbot --icon icon.ico --collect-all tzdata --add-data "config.example.ini;." --add-data "icon.ico;." dealbot_gui.py` (Ergebnis in `dist/`; `--collect-all tzdata` für die Zeitzone Europe/Vienna, `--add-data` damit Beispiel-config und Icon in der exe liegen. Die exe erwartet `config.ini` **neben der exe**, nicht im Temp-Ordner). Die reine Konsolen-Version bleibt verfügbar: `python dealbot.py run`.

### 4. Dealbot laufen lassen

- Doppelklick auf die exe (oder `python dealbot.py run`) startet die Dauerüberwachung. Im konfigurierten Intervall (Default 60 s + Jitter) wird jedes Suchprofil abgefragt. Beenden mit `Strg+C` im Konsolenfenster.
- Einmalig testen / Diagnose: `python dealbot.py run --once` bzw. `willhaben-dealbot.exe run --once` (ein einzelner Prüfdurchlauf, ohne Dauer-Loop).
- Übersicht aller gespeicherten Anzeigen: `python dealbot.py list`.

**Tipp Autostart:** Die exe (mit `config.ini` daneben) in den Windows-Autostart-Ordner legen (`Win+R` → `shell:startup`).

## Befehle

| Befehl | Bedeutung |
|---|---|
| `run` | Dauerüberwachung (alle Profile im konfigurierten Abstand) |
| `run --once` | genau ein Prüfdurchlauf |
| `test-notify` | Testnachricht über alle aktiven Kanäle (Toast + ntfy) |
| `list` | alle gespeicherten Anzeigen anzeigen |

Optionen: `--config PFAD` (andere config.ini), `--db PFAD` (andere Datenbank), `-v` (mehr Log-Ausgabe).

## Datenbank

SQLite-Datei `data/dealbot.db` neben der exe (Ordner `data/` enthält auch `dealbot.db-wal`/`-shm` und das rotierende Log `dealbot.log`):

- `ads`: Anzeigen-ID, Profil, Titel, aktueller Preis, Erstellt-Datum, zuletzt gesehener Preis, Zeitpunkt des letzten Alarms, Zeitpunkte
- `price_stats`: gleitender Median-Preis und Anzahl der berücksichtigten Anzeigen pro Suchprofil
- `events`: Protokoll aller Treffer (neu / Preissenkung)
- `state`: letzter Lauf pro Suchprofil (für das Intervall-Limit)

## Tests entwickeln

```
pip install -r requirements.txt
pytest
```

Alle 70 Tests laufen mit gemockten API-Antworten – es wird kein echtes Netzwerk angefragt (inkl. Integrations-Smoke-Test und Warm-up-/Profil-Import-Tests).

## Robustheit (QA)

- **API-Bruch-Erkennung:** jede Antwort wird auf das erwartete JSON-Schema geprüft; bei unerwarteter Struktur sofort Warnung + Profil-Pause (statt stiller 0-Treffer).
- **Preis-Parsing:** österreichische Formate (`EUR 1.234,-`, `1.234 €`, `1.234,56 €`); `Vb` / `auf Anfrage` / `gratis` = kein Preis (kein Median-Einfluss).
- **SQLite:** WAL-Modus + `busy_timeout=30s` — GUI- und Worker-Thread können parallel schreiben, keine „database is locked“-Fehler.
- **Retry:** Exponential-Backoff (5 s → 10 s), maximal 3 Versuche; danach Profil-Pause (30 Min) + Warnung.
- **Zeitzone:** Anzeige „Minuten seit Einstellung“ und Log-Zeitstempel in Europe/Vienna.
- **Log-Datei:** `data/dealbot.log`, rotierend (max. 5 MB, 3 Backups). Ist der Programmordner nicht beschreibbar (z. B. unter `C:\Programme`), weicht das Tool nach `%LOCALAPPDATA%\WillhabenDealbot\data` aus und meldet das im Log.
- **Sauberes Beenden:** Stop/Strg+C beendet den Worker-Thread sauber (Daemon-Thread + stop_event, auch mitten in einer HTTP-Anfrage durch Timeout)."

## Hinweise

- Das Tool nutzt die öffentlichen JSON-Endpunkte der willhaben-Weboberfläche. Die genauen Endpunkt-Adressen und Parameter stehen als Konstanten oben in `willhaben_dealbot/api.py` und können bei Änderungen durch willhaben dort angepasst werden.
- Bitte die Nutzungsbedingungen von willhaben.at beachten; durch das Intervall-Limit, Backoff und Jitter wird die Seite geschont.
- Das ntfy-Topic ist ein Geheimnis (darüber kann jeder pushen/lesen) – nicht committen, lokal in der `config.ini` lassen.

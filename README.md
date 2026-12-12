# willhaben-dealbot

Überwacht willhaben.at-Suchen und meldet neue Anzeigen und Preissenkungen sofort — als Windows-Toast (Klick öffnet die Anzeige) und/oder als Push über [ntfy.sh](https://ntfy.sh). Jeder Treffer wird gegen den gleitenden Median-Preis seines Profils bewertet (Deal-Score in %).

## Schnellstart

1. Letztes Release auf GitHub öffnen, **`WillhabenDealbot.exe` herunterladen** und in einen eigenen Ordner legen.
2. **exe doppelklicken** — ohne `config.ini` legt die App automatisch eine an: alle **8 vorgefertigten Profile** (iPhone, PS5, Thermomix, DeWalt/Milwaukee, Skitouren, LEGO Technic) sind sofort im Suchprofile-Tab sichtbar, aber **deaktiviert**. Kein Dialog, keine Interaktion nötig.
3. Im Tab **Suchprofile** die gewünschten Profile per Toggle **aktivieren** (Zähler „x/8 aktiv"), optional ntfy-Topic in den **Einstellungen** eintragen (sonst nur Windows-Toast).
4. Optional globale Filter in den **Einstellungen** setzen: **Bundesland** (z. B. Wien) und **PayLivery** (egal/mit/ohne) — gelten ab dem nächsten Scan für alle Profile; die aktive Filterung wird oben im Deals-Tab angezeigt.
5. In der GUI auf **▶ Start** klicken. Fertig.

Alternative ohne exe: `pip install -r requirements.txt` und `python dealbot_gui.py` (bzw. `python dealbot.py run` für die reine Konsole).

## Die App

- **Deals:** Live-Tabelle mit Zeit, Titel, Profil, Preis, Deal-Score, **Bundesland**, **PayLivery** und Feedback. Doppelklick öffnet die Anzeige, Rechtsklick bewertet sie (✅ echter Deal / ❌ Fehlalarm / 💰 gekauft). Spalten sortierbar, Filter nach Profil/Score/Titel, CSV-Export.
- **Suchprofile:** direkt in der App pflegen (inkl. an/aus-Toggle) — Änderungen landen zurück in der `config.ini`.
- **Statistik:** Median-Preisverlauf pro Profil, Zähler, Kalibrierungs-Hinweis zur Schwelle.
- **Einstellungen:** Akustik-Alert (Windows-Systemsound), Benachrichtigungs-Schalter, ntfy-Topic-Feld, globale Filter (Bundesland/PayLivery), Toast-/ntfy-Test, Diagnose kopieren.
- Schließen bei laufendem Monitoring → Systray (Klick auf das Tray-Icon holt das Fenster zurück); gestoppt → App beendet. Selbsttest (config/API/ntfy) als Ampel in der Statusleiste.

## Konfiguration (`config.ini`)

```ini
[DEFAULT]
ntfy_topic = willhaben-dana-x7k2p   ; ntfy.sh-Topic, leer = nur Toast
sound_enabled = ja
min_interval_seconds = 60           ; Mindestabstand pro Profil + Jitter
db_path = data/dealbot.db
default_exclude_keywords = defekt, ersatzteil, huelle, case, panzerglas, zu verschenken, ...

[search:iphone14]
keywords = iPhone 14
category_path = smartphones-handys-2722   ; Kategorie als URL-Pfad, live verifiziert
price_min = 150
price_max = 550
exclude_keywords = defekt, Display kaputt, iCloud
deal_threshold_percent = 30
```

`config.example.ini` enthält 8 kalibrierte Profile (iPhone, PS5, Thermomix, DeWalt/Milwaukee, Skitouren, LEGO Technic). Beim Erststart werden sie automatisch als `config.ini` übernommen — alle mit `enabled = nein`; fehlendes `enabled` in alten configs bedeutet `ja`. Zusätzliche [DEFAULT]-Optionen: `filter_bundesland` (Alle + 9 Bundesländer), `filter_paylivery` (egal/mit/ohne), `notify_enabled` (ja/nein).

## Wie der Euro-Gewinn berechnet wird

Neben dem Deal-Score (Prozent unter Median) rechnet der Bot einen **erwarteten Netto-Gewinn in EUR**:
`erwarteter Verkaufspreis = Median × (1 − Verhandlungsrabatt/100)` (Default 10 %), `Netto = Verkaufspreis − Kaufpreis − Fahrtpauschale` (Default 5 EUR). Ein Deal-Toast kommt, wenn **Score ≥ Schwelle UND mind. 20 gültige Anzeigen** ODER **Netto ≥ min_expected_profit_eur** (Default 30 EUR). Die Top-5-Alarme pro Runde werden nach Netto (EUR) sortiert. Alle drei Werte sind in den **Einstellungen** einstellbar und in `config.ini` unter `[DEFAULT]` gespeichert.

## Portfolio

Im Deals-Tab per Rechtsklick: **Gekauft** (mit Preis), dann **Verkauft (Preis, Datum, Gebühren)** oder **Eingestellt (Datum)**. Der Tab **💰 Portfolio** zeigt alle gekauften Deals mit Status, Netto-Gewinn (Verkauf − Kauf − Gebühren, grün/rot), Haltedauer in Tagen, Gesamtnetto, gebundenes Kapital und Top-Profile — inkl. CSV-Export.

## Scam-/Risiko-Warnung

Jede Anzeige bekommt eine Risikostufe 0–3 (`scam_check_enabled`): +1 bei Preis ≤ 60 % unter Median (ab 20 gültigen Anzeigen), +1 bei Zahlungs-/Versand-Rotflaggen in der Beschreibung bei Unterpreisigkeit (Vorkasse, PayPal Freunde, Western Union, nur Versand), +1 bei keinem Preis/stark unter Median mit sehr kurzer Beschreibung (< 40 Zeichen). Ab Stufe 2: **ACHTUNG**-Anhang im Toast und rote Markierung in der Deals-Tabelle. Gute Schnäppchen ohne weitere Flags werden nicht gewarnt.

## Dateien

Neben der exe: `config.ini` (Konfiguration). Im Ordner `data/` (wird automatisch angelegt, bei Schreibschutz alternativ `%LOCALAPPDATA%\WillhabenDealbot\data`): `dealbot.db` (SQLite) und `dealbot.log` (rotierend, 5 MB).

## Technik

- Datenquelle: öffentliche Suchseite `willhaben.at/iad/...?keyword=...&price_from=...&price_to=...`, Anzeigen aus dem eingebetteten `__NEXT_DATA__` (`advertSummaryList`), mit Fallbacks für ältere JSON-Strukturen. Klarer User-Agent, Backoff (max. 3 Versuche), Profil-Pause bei Fehlern.
- Relevanz: Kategorie serverseitig via Pfad, Preis server- + clientseitig, Ausschlusswörter (Umlaut-sicher), Keyword muss im Titel stehen, 0 €/„zu verschenken“ = kein Preis.
- `diagnose_endpoints.py` prüft die Endpunkte live.

## Entwicklung

```
pip install -r requirements.txt
pytest            # 107 Tests, gemockt
python make_icon.py
```

Release-exe automatisch bei Tag-Push `v*`: `pyinstaller --onefile --windowed --name WillhabenDealbot --icon icon.ico --collect-all tzdata --add-data "config.example.ini;." --add-data "icon.ico;." dealbot_gui.py`

Hinweis: öffentliche Endpunkte ohne Login; Nutzungsbedingungen von willhaben.at beachten (Intervall + Jitter + Backoff schonen die Seite).

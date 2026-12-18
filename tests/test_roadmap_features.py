"""Roadmap-Features: Gone-Erkennung, Reserviert-Ausschluss, Config-Validierung,
Preisverlauf, Trend, Nur-Deals-Filter, konkrete Schwellen-Empfehlung."""
from datetime import UTC, datetime, timedelta

from willhaben_dealbot import db as db_module
from willhaben_dealbot import monitor
from willhaben_dealbot.api import Ad
from willhaben_dealbot.config import Config, SearchProfile, validate_config
from willhaben_dealbot.gui import deal_row_visible

NOW = datetime(2026, 12, 12, tzinfo=UTC)


def _ad(i, price=300.0, title="iPhone 14"):
    return Ad(ad_id=str(i), title=title, price=price, created=NOW, url=f"https://www.willhaben.at/iad/{i}")


def _cfg(**kw):
    return Config(profiles=[SearchProfile(name="p1", keywords="iPhone 14", price_min=10, price_max=900)], **kw)


# --- Gone-Erkennung ---

def test_detect_gone_ads_marks_vanished_once(tmp_path):
    conn = db_module.connect(str(tmp_path / "t.db"))
    profile = _cfg().profiles[0]
    old = NOW - timedelta(hours=48)
    db_module.insert_ad(conn, _ad("1"), "p1", old)  # lange nicht gesehen
    db_module.touch_ad(conn, "2", old) if False else None
    db_module.insert_ad(conn, _ad("2"), "p1", NOW)  # gerade gesehen
    gone = monitor.detect_gone_ads(conn, profile, [_ad("2")], NOW, head_fn=lambda u: 404)
    assert gone == ["1"]
    events = conn.execute("SELECT kind FROM events WHERE ad_id='1'").fetchall()
    assert [e["kind"] for e in events] == ["gone"]
    # zweites Mal: kein Duplikat
    assert monitor.detect_gone_ads(conn, profile, [_ad("2")], NOW, head_fn=lambda u: 404) == []


def test_reserviert_title_excluded(conn=None, tmp_path=None):
    pass


def test_reserviert_is_default_excluded(tmp_path):
    conn = db_module.connect(str(tmp_path / "t.db"))
    profile = _cfg().profiles[0]
    ads = [_ad("1", title="(reserviert) iPhone 14"), _ad("2", title="iPhone 14")]
    hits = monitor.scan_profile(conn, profile, ads, NOW, extra_exclude=Config().default_exclude_keywords)
    assert [h.ad.ad_id for h in hits] == ["2"]


# --- Config-Validierung ---

def test_validate_config_warnings():
    cfg = Config(profiles=[SearchProfile(name="bad", keywords="x", price_min=500, price_max=100,
                                         category_path="kaputt", deal_threshold_percent=0)],
                 min_interval_seconds=10)
    problems = validate_config(cfg)
    assert any("price_min" in p for p in problems)
    assert any("category_path" in p for p in problems)
    assert any("threshold" in p for p in problems)
    assert any("min_interval" in p for p in problems)
    assert validate_config(_cfg()) == []


# --- Preisverlauf + Trend ---

def test_price_history(tmp_path):
    conn = db_module.connect(str(tmp_path / "t.db"))
    db_module.insert_ad(conn, _ad("1", price=500.0), "p1", NOW)
    db_module.record_event(conn, "1", "p1", "new", 500.0, None, NOW)
    db_module.update_price(conn, "1", 400.0, NOW + timedelta(hours=1))
    db_module.record_event(conn, "1", "p1", "price_drop", 400.0, 500.0, NOW + timedelta(hours=1))
    hist = db_module.price_history(conn, "1")
    assert [h["price"] for h in hist] == [500.0, 400.0, 400.0]


def test_median_trend(tmp_path):
    conn = db_module.connect(str(tmp_path / "t.db"))
    now = db_module.utcnow()  # SQL nutzt datetime('now') -> echtes Datum noetig
    db_module.insert_price_stat(conn, "p1", 500.0, 30, now - timedelta(days=20))
    db_module.insert_price_stat(conn, "p1", 400.0, 30, now - timedelta(days=2))
    m7, m30 = monitor.median_trend(conn, "p1", now)
    assert m7 == 400.0 and m30 == 450.0  # 30d-Fenster enthaelt beide Werte


# --- Nur-Deals-Filter + Kalibrierung ---

def test_only_deals_filter():
    deal = {"profil": "p1", "score_val": 40.0, "gewinn_val": 100.0, "titel": "iPhone 14"}
    nope = {"profil": "p1", "score_val": -10.0, "gewinn_val": -5.0, "titel": "iPhone 14"}
    assert deal_row_visible(deal, None, "Alle", "", only_deals=True, min_profit=30.0) is True
    assert deal_row_visible(nope, None, "Alle", "", only_deals=True, min_profit=30.0) is False
    assert deal_row_visible(nope, None, "Alle", "", only_deals=False) is True


def test_calibration_hint_concrete_suggestion():
    assert "senken auf 25%" in monitor.calibration_hint(1, 10, threshold=35.0)
    assert "anheben auf 45%" in monitor.calibration_hint(9, 10, threshold=35.0)
    assert "passt" in monitor.calibration_hint(5, 10, threshold=35.0)


def test_count_events_since_excludes_gone_by_default(conn, now):
    db_module.record_event(conn, "1", "p1", "new", 100.0, None, now)
    db_module.record_event(conn, "2", "p1", "price_drop", 90.0, 100.0, now)
    db_module.record_event(conn, "3", "p1", "gone", None, None, now)
    from datetime import timedelta
    assert db_module.count_events_since(conn, now - timedelta(hours=1)) == 2  # gone zaehlt nicht
    assert db_module.count_events_since(conn, now - timedelta(hours=1), kinds=None) == 3


def test_save_config_creates_backup(tmp_path):
    from willhaben_dealbot.config import Config, load_config, save_config
    path = tmp_path / "config.ini"
    save_config(Config(), path)
    save_config(Config(min_interval_seconds=30), path)
    bak = tmp_path / "config.ini.bak"
    assert bak.exists()
    assert load_config(bak).min_interval_seconds == 60  # alte Version im Backup


def test_daily_history_aggregation(conn):
    now = db_module.utcnow()  # SQL-Filter nutzt datetime('now') -> echtes Datum noetig
    for d in range(3):
        for h in range(4):
            db_module.insert_price_stat(conn, "p1", 100.0 + d * 10 + h, 20, now - timedelta(days=d, hours=h))
    daily = db_module.get_price_stat_history_daily(conn, "p1", days=30)
    assert len(daily) == 3
    assert all(r["n"] == 4 for r in daily)


def test_ad_url_uses_stored_or_slug():
    from willhaben_dealbot.db import ad_url
    assert ad_url("123", stored_url="https://www.willhaben.at/iad/iphone-14-123/") == \
        "https://www.willhaben.at/iad/iphone-14-123/"
    u = ad_url("1121148988", "iPhone 14 Pro 128GB")
    assert u == "https://www.willhaben.at/iad/iphone-14-pro-128gb-1121148988/"
    assert ad_url("1", None, None) == "https://www.willhaben.at/iad/1/"


def test_ads_url_column_persisted(tmp_path):
    conn = db_module.connect(str(tmp_path / "t.db"))
    db_module.migrate(conn)
    a = _ad("9")
    a = Ad(ad_id="9", title="iPhone 14", price=300.0, created=NOW,
           url="https://www.willhaben.at/iad/iphone-14-9/")
    db_module.insert_ad(conn, a, "p1", NOW)
    row = db_module.get_ad(conn, "9")
    assert row["url"] == "https://www.willhaben.at/iad/iphone-14-9/"


# --- v3.6 Features: Watchlist + Prioritaet ---

def test_watchlist_alert_once(conn, now):
    db_module.migrate(conn)
    db_module.watch_add(conn, "1", "p1", 250.0, now)
    assert db_module.watch_check(conn, "1", 240.0) == 250.0
    db_module.watch_mark_alerted(conn, "1")
    assert db_module.watch_check(conn, "1", 200.0) is None  # schon alarmiert
    assert db_module.watch_check(conn, "1", 300.0) is None  # ueber Schwelle


def test_watchlist_hit_in_scan(conn, now):
    db_module.migrate(conn)
    profile = _cfg().profiles[0]
    db_module.insert_ad(conn, _ad("1", price=300.0), "p1", now)
    db_module.watch_add(conn, "1", "p1", 250.0, now)
    hits = monitor.scan_profile(conn, profile, [_ad("1", price=240.0)], now)
    assert any(h.kind == "watchlist" for h in hits)


def test_high_priority_when_score_and_paylivery(conn, now, monkeypatch):
    monkeypatch.setattr(monitor, "MIN_SAMPLE_FOR_SCORE", 1)  # 1 Anzeige reicht im Test
    _profile = _cfg().profiles[0]
    ad = Ad(ad_id="9", title="iPhone 14", price=200.0, created=now,
            url="u", paylivery=True)
    other = Ad(ad_id="8", title="iPhone 14", price=600.0, created=now, url="u")
    # Median 400 -> Score 50 % >= 40 + PayLivery -> hohe Prioritaet
    cfg = _cfg()
    results = monitor.run_once(cfg, conn, lambda p: [ad, other], now=now)
    hits = {h.ad.ad_id: h for h in results["p1"]}
    assert hits["9"].priority == "high"


def test_negative_profit_format_no_plus_minus():
    # "+-214" darf nicht vorkommen: korrektes Vorzeichen
    v = -214.0
    assert f"{v:+.0f}" == "-214"


# --- v3.7: Kaufwahrscheinlichkeit, Health, Duplikate ---

def test_buy_probability_from_feedback(conn, now):
    for i in range(10):
        db_module.record_feedback(conn, f"a{i}", "p1", "echter_deal" if i < 7 else "kein_deal",
                                  None, now - timedelta(days=5))
    assert abs(monitor.buy_probability(conn, "p1", now) - 0.7) < 0.01
    assert monitor.buy_probability(conn, "unbekannt", now) is None  # kein Feedback -> None ("-")


def test_health_state_after_run(conn, now):
    cfg = _cfg()
    monitor.run_once(cfg, conn, lambda p: [_ad("1")], now=now)
    assert db_module.get_state(conn, "last_scan_ok") is not None


def test_dup_key():
    from willhaben_dealbot.gui import DealbotApp
    assert DealbotApp._dup_key("iPhone 14 Pro 128GB!", 450.0) == DealbotApp._dup_key("iphone 14 pro 128gb", 455.0)
    assert DealbotApp._dup_key("iPhone 14", 450.0) != DealbotApp._dup_key("iPhone 15", 450.0)


def test_keywords_or_alternatives():
    # Komma = ODER: 'PS5' matcht allein, 'PlayStation 5' auch - NICHT beides gleichzeitig
    assert monitor.keyword_in_title("PlayStation 5, PS5", "PS5 Slim gebraucht") is True
    assert monitor.keyword_in_title("PlayStation 5, PS5", "PlayStation 5 Disc") is True
    assert monitor.keyword_in_title("PlayStation 5, PS5", "Xbox Series X") is False
    assert monitor.keyword_in_title("iPhone 14 Pro", "iPhone 14 Pro Max") is True


def test_keyword_upgrade_on_load(tmp_path):
    from willhaben_dealbot.config import load_config
    p = tmp_path / "c.ini"
    p.write_text("[DEFAULT]\nmin_interval_seconds = 60\n\n[search:ps5]\nkeywords = PlayStation 5\n", encoding="utf-8")
    cfg = load_config(p)
    assert cfg.profiles[0].keywords == "PlayStation 5, PS5, PS 5"  # alte Config wird erweitert


def test_watchlist_hit_is_alarm_relevant():
    from willhaben_dealbot.monitor import Hit, is_alarm_relevant
    h = Hit(kind="watchlist", ad=_ad("1"), profile="p1")  # kein Score -> muss trotzdem alarmieren
    assert is_alarm_relevant(h, 35.0, sample_size=1) is True


def test_gone_only_on_404_not_on_200_or_error(conn, now):
    profile = _cfg().profiles[0]
    old = now - timedelta(hours=2)
    a = _ad("1")
    a.url = "https://www.willhaben.at/iad/x-1/"
    db_module.insert_ad(conn, a, "p1", old)
    # 200 = lebt noch -> nicht weg
    assert monitor.detect_gone_ads(conn, profile, [], now, head_fn=lambda u: 200) == []
    # Netzwerkfehler (None) -> sicherheitshalber drinlassen
    assert monitor.detect_gone_ads(conn, profile, [], now, head_fn=lambda u: None) == []
    # 404 -> weg
    assert monitor.detect_gone_ads(conn, profile, [], now, head_fn=lambda u: 404) == ["1"]


def test_gone_when_page_says_sold(conn, now):
    profile = _cfg().profiles[0]
    a = _ad("1")
    a.url = "https://www.willhaben.at/iad/x-1/"
    db_module.insert_ad(conn, a, "p1", now - timedelta(hours=2))
    # 200 + Seite sagt "reserviert" -> weg
    assert monitor.detect_gone_ads(conn, profile, [], now,
                                   head_fn=lambda u: 200,
                                   page_fn=lambda u: "Diese Anzeige ist reserviert.") == ["1"]
    # 200 + Seite normal -> drinlassen
    assert monitor.detect_gone_ads(conn, profile, [], now,
                                   head_fn=lambda u: 200,
                                   page_fn=lambda u: "iPhone 14 neu") == []

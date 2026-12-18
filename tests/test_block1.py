"""QA-Runde 3, Block 1: Parser-Stufen, Warm-up-Robustheit, Migration, Pfad-Fälle."""
import json
from datetime import timedelta

import pytest

from willhaben_dealbot import api, monitor
from willhaben_dealbot import db as db_module


def _html_with_next_data(payload):
    return ('<html><script id="__NEXT_DATA__" type="application/json">'
            + json.dumps(payload) + "</script></html>")


ADVERT_SUMMARY = {"props": {"pageProps": {"searchResult": {"advertSummaryList": {"advertSummary": [
    {"id": "1", "attributes": {"attribute": [
        {"name": "TITLE", "values": ["iPhone 13"]},
        {"name": "PRICE", "values": ["250"]},
        {"name": "CHANGED_String", "values": ["2026-12-12T10:00:00Z"]}]},
     "contextLinkList": {"contextLink": [
         {"id": "seoSelfLink", "relativePath": "/atverz/kaufen-und-verkaufen/d/iphone-13-1/"}]}}]}}}}}


def test_level_a_next_data_advert_summary():
    ads = api.parse_search_html(_html_with_next_data(ADVERT_SUMMARY))
    assert len(ads) == 1
    assert ads[0].ad_id == "1" and ads[0].price == 250.0
    assert ads[0].url == "https://www.willhaben.at/iad/kaufen-und-verkaufen/d/iphone-13-1/"


def test_level_b_old_keys_adslad():
    ads = api.parse_search_response({"adsListAd": [{"id": 5, "title": "x", "price": 10.0}]})
    assert ads[0].ad_id == "5" and ads[0].url.startswith("https://www.willhaben.at/iad/")


def test_level_c_next_f_chunks_only():
    ads_json = json.dumps([{"id": 7, "title": "nf", "price": 3.0}])
    html = f'<script>self.__next_f.push([1,"adsListAd":{ads_json}])</script>'
    ads = api.parse_search_html(html)
    assert ads[0].ad_id == "7" and ads[0].url.startswith("https://www.willhaben.at/iad/")


def test_level_d_json_endpoint():
    ads = api.parse_search_response({"results": [{"adId": 9, "title": "j", "price": 1.0}]})
    assert ads[0].ad_id == "9"


def test_level_e_html_without_ads_raises():
    with pytest.raises(api.UnexpectedSchemaError):
        api.parse_search_html("<html><body>keine daten</body></html>")


def test_no_duplicate_alert_on_level_change(conn, cfg, make_ad, now):
    """Gleiche Anzeige über verschiedene Parser-Stufen darf nicht zweimal 'neu' melden."""
    p = cfg.profiles[0]
    p.keywords = "iPhone 13"
    payload_a = {"advertSummaryList": {"advertSummary": [
        {"id": "42",
         "attributes": {"attribute": [{"name": "TITLE", "values": ["iPhone 13"]},
                                      {"name": "PRICE", "values": ["100"]}]}}]}}
    payload_b = {"adsListAd": [{"id": 42, "title": "iPhone 13", "price": 100.0}]}
    seen = []
    monitor.run_once(cfg, conn, lambda prof: api.parse_search_response(payload_a),
                     now=now, warnings=seen)
    monitor.run_once(cfg, conn, lambda prof: api.parse_search_response(payload_b),
                     now=now + timedelta(minutes=5), warnings=seen)
    events = conn.execute("SELECT kind FROM events WHERE ad_id = '42'").fetchall()
    assert [e["kind"] for e in events] == ["new"]  # nur einmal


def test_warmup_parallel_failure_falls_back_to_sequential(cfg, monkeypatch):
    calls = {"n": 0}

    def flaky_page(p, page, get_json=None):
        calls["n"] += 1
        if calls["n"] <= 3:  # parallele Runde (3 Seiten bei 100/Seite) komplett kaputt
            raise api.ApiError("HTTP 500")
        return [api.Ad(ad_id=f"{page}-{i}", title="ok", price=10.0, created=None, url="u")
                for i in range(100)]

    monkeypatch.setattr(api, "search_ads_page", flaky_page)
    ads = api.search_ads_paged(cfg.profiles[0], max_ads=300, max_workers=3)
    assert len(ads) == 300  # sequenzieller Nachlauf hat geliefert
    assert calls["n"] > 3


def test_warmup_all_pages_fail_raises(conn, cfg, now):
    def always_fail(p, cb, m):
        raise api.ApiError("alles kaputt")
    with pytest.raises(api.ApiError):
        monitor.warmup_profile(conn, cfg.profiles[0], now, always_fail)


def test_schema_migration_old_db(tmp_path):
    import sqlite3
    old = tmp_path / "old.db"
    c = sqlite3.connect(old)
    c.executescript("""
        CREATE TABLE ads (ad_id TEXT PRIMARY KEY, profile TEXT NOT NULL, title TEXT,
            price REAL, created TEXT, last_price REAL, first_seen TEXT NOT NULL, last_seen TEXT NOT NULL);
        CREATE TABLE state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, ad_id TEXT NOT NULL,
            profile TEXT NOT NULL, kind TEXT NOT NULL, price REAL, old_price REAL, created_at TEXT NOT NULL);
        INSERT INTO ads VALUES ('1', 'p', 't', 10.0, NULL, 10.0, 'x', 'x');
        PRAGMA user_version = 0;
    """)
    c.commit()
    c.close()
    conn = db_module.connect(str(old))
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db_module.SCHEMA_VERSION
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "deal_feedback" in tables and "price_stats" in tables
    assert db_module.get_ad(conn, "1")["title"] == "t"


def test_resolve_data_dir_fallback(tmp_path, monkeypatch):
    from willhaben_dealbot import config as cfgmod
    ro = tmp_path / "readonly"
    ro.mkdir()
    monkeypatch.setattr(cfgmod, "PROGRAM_DIR", ro)
    import builtins
    real_write = open
    def fake_open(file, *a, **k):
        if str(file).startswith(str(ro)):
            raise OSError("read-only")
        return real_write(file, *a, **k)
    monkeypatch.setattr(builtins, "open", fake_open)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    d = cfgmod.resolve_data_dir()
    assert "WillhabenDealbot" in str(d) and d.is_dir()


def test_cleanup_old_data(conn, make_ad, now):
    old = now - timedelta(days=100)
    db_module.insert_ad(conn, make_ad(ad_id="1"), "p", old)
    db_module.record_event(conn, "1", "p", "new", 1.0, None, old)
    db_module.insert_ad(conn, make_ad(ad_id="2"), "p", now)
    db_module.record_event(conn, "2", "p", "new", 2.0, None, now)
    ne, na = db_module.cleanup_old_data(conn, now)
    assert ne == 1 and na == 1
    assert len(db_module.list_ads(conn)) == 1


def test_feedback_roundtrip(conn, now):
    db_module.record_feedback(conn, "9", "p", "echter_deal", None, now)
    db_module.record_feedback(conn, "9", "p", "gekauft", 123.0, now + timedelta(hours=1))
    fb = db_module.get_feedback_for_ad(conn, "9")
    assert fb["verdict"] == "gekauft" and fb["buy_price"] == 123.0
    stats = db_module.feedback_stats_since(conn, "p", now - timedelta(days=1))
    assert stats == {"echter_deal": 1, "gekauft": 1}

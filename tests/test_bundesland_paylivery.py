"""Bundesland (STATE) + PayLivery-Badge aus der Suchseite, notify_enabled in config,
DB-Migration auf bundesland/paylivery-Spalten."""

import json
import sqlite3
from datetime import UTC, datetime

from willhaben_dealbot import api
from willhaben_dealbot import db as db_module
from willhaben_dealbot.config import Config, load_config, save_config


def _html(entries, paylivery_ids=()):
    badge = "".join(f'data-testid="ad-paylivery-badge-{i}-paylivery-badge"' for i in paylivery_ids)
    return ('<html><body>' + badge +
            '<script id="__NEXT_DATA__" type="application/json">'
            + json.dumps({"props": {"pageProps": {"searchResult":
                          {"advertSummaryList": {"advertSummary": entries}}}}})
            + "</script></body></html>")


def _entry(ad_id, state, location, price="EUR 399,-", title="iPhone 13"):
    return {"id": ad_id, "attributes": {"attribute": [
        {"name": "TITLE", "values": [title]},
        {"name": "PRICE", "values": [price]},
        {"name": "STATE", "values": [state]},
        {"name": "LOCATION", "values": [location]},
    ]}}


def test_parse_bundesland_location_paylivery():
    html = _html([_entry("1", "Wien", "Wien, 21. Bezirk, Floridsdorf"),
                  _entry("2", "Steiermark", "Graz, 8010")], paylivery_ids={"1"})
    ads = api.parse_search_html(html)
    assert len(ads) == 2
    by_id = {a.ad_id: a for a in ads}
    assert by_id["1"].bundesland == "Wien"
    assert by_id["1"].location == "Wien, 21. Bezirk, Floridsdorf"
    assert by_id["1"].paylivery is True
    assert by_id["2"].bundesland == "Steiermark"
    assert by_id["2"].paylivery is False
    assert by_id["1"].price == 399.0


def test_paylivery_default_false_im_json_pfad():
    data = {"advertSummaryList": {"advertSummary": [_entry("9", "Wien", "Wien")]}}
    ads = api.parse_search_response(data)
    assert ads[0].bundesland == "Wien"
    assert ads[0].paylivery is False


def test_notify_enabled_config_roundtrip(tmp_path):
    cfg = Config(notify_enabled=False)
    path = tmp_path / "config.ini"
    save_config(cfg, path)
    loaded = load_config(path)
    assert loaded.notify_enabled is False
    cfg2 = load_config(path)
    cfg2.notify_enabled = True
    save_config(cfg2, path)
    assert load_config(path).notify_enabled is True


def test_db_migration_adds_bundesland_paylivery_columns(tmp_path):
    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE ads (ad_id TEXT PRIMARY KEY, profile TEXT NOT NULL, title TEXT,"
                 " price REAL, created TEXT, last_price REAL, first_seen TEXT NOT NULL,"
                 " last_seen TEXT NOT NULL, last_alert TEXT)")
    conn.execute("PRAGMA user_version = 2")
    conn.commit()
    conn.close()
    conn = db_module.connect(path)
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(ads)").fetchall()]
    assert "bundesland" in cols and "paylivery" in cols
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db_module.SCHEMA_VERSION
    ad = api.Ad(ad_id="1", title="iPhone 13", price=300.0,
                created=datetime(2026, 12, 12, tzinfo=UTC),
                url="https://www.willhaben.at/iad/x", bundesland="Wien", paylivery=True)
    db_module.insert_ad(conn, ad, "p1", datetime(2026, 12, 12, tzinfo=UTC))
    row = db_module.get_ad(conn, "1")
    assert row["bundesland"] == "Wien"
    assert row["paylivery"] == 1

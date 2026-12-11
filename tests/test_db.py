from willhaben_dealbot import db as db_module


def test_insert_and_get_ad(conn, make_ad, now):
    ad = make_ad(ad_id="1", price=100.0)
    db_module.insert_ad(conn, ad, "iphone", now)
    row = db_module.get_ad(conn, "1")
    assert row["title"] == ad.title
    assert row["price"] == 100.0
    assert row["last_price"] == 100.0
    assert row["profile"] == "iphone"
    assert row["created"] is not None


def test_update_price_keeps_old_price_as_last_price(conn, make_ad, now):
    ad = make_ad(ad_id="2", price=100.0)
    db_module.insert_ad(conn, ad, "iphone", now)
    db_module.update_price(conn, "2", 80.0, now)
    row = db_module.get_ad(conn, "2")
    assert row["price"] == 80.0
    assert row["last_price"] == 100.0


def test_state_roundtrip(conn):
    assert db_module.get_state(conn, "last_run:x") is None
    db_module.set_state(conn, "last_run:x", "2025-01-10T12:00:00+00:00")
    assert db_module.get_state(conn, "last_run:x") == "2025-01-10T12:00:00+00:00"
    db_module.set_state(conn, "last_run:x", "neu")
    assert db_module.get_state(conn, "last_run:x") == "neu"


def test_record_event(conn, now):
    db_module.record_event(conn, "9", "iphone", "price_drop", 80.0, 100.0, now)
    rows = conn.execute("SELECT * FROM events").fetchall()
    assert len(rows) == 1
    assert rows[0]["kind"] == "price_drop"
    assert rows[0]["old_price"] == 100.0


def test_list_ads(conn, make_ad, now):
    db_module.insert_ad(conn, make_ad(ad_id="1"), "a", now)
    db_module.insert_ad(conn, make_ad(ad_id="2"), "b", now)
    assert len(db_module.list_ads(conn)) == 2
    assert len(db_module.list_ads(conn, profile="a")) == 1

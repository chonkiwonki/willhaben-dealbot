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


def test_price_stats_history(conn, now):
    from datetime import timedelta
    assert db_module.get_price_stat(conn, "p") is None
    db_module.insert_price_stat(conn, "p", 500.0, 3, now)
    db_module.insert_price_stat(conn, "p", 450.0, 5, now + timedelta(minutes=30))
    stat = db_module.get_price_stat(conn, "p")
    assert stat["median"] == 450.0
    assert stat["sample_size"] == 5
    history = db_module.get_price_stat_history(conn, "p")
    assert [h["median"] for h in history] == [500.0, 450.0]


def test_counters(conn, make_ad, now):
    from datetime import timedelta
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    assert db_module.count_events_since(conn, today) == 0
    db_module.insert_ad(conn, make_ad(ad_id="1"), "p1", now)
    db_module.insert_ad(conn, make_ad(ad_id="2"), "p1", now)
    db_module.insert_ad(conn, make_ad(ad_id="3"), "p2", now)
    db_module.record_event(conn, "1", "p1", "new", 100.0, None, now)
    db_module.record_event(conn, "2", "p1", "price_drop", 90.0, 100.0, now - timedelta(days=2))
    assert db_module.count_events_since(conn, today) == 1
    assert db_module.count_distinct_profiles(conn) == 2


def test_profile_prices(conn, make_ad, now):
    db_module.insert_ad(conn, make_ad(ad_id="1", price=100.0), "p", now)
    db_module.insert_ad(conn, make_ad(ad_id="2", price=None), "p", now)
    db_module.insert_ad(conn, make_ad(ad_id="3", price=300.0), "andere", now)
    assert db_module.profile_prices(conn, "p") == [100.0]


def test_last_alert_column_and_update(conn, make_ad, now):
    db_module.insert_ad(conn, make_ad(ad_id="1"), "p", now)
    assert db_module.get_ad(conn, "1")["last_alert"] is None
    db_module.set_last_alert(conn, "1", now)
    assert db_module.get_ad(conn, "1")["last_alert"] == now.isoformat()

"""Block 2: Portfolio-Tracker (Migration v3->v4, mark_sold/mark_listed, Aggregationen)."""

import sqlite3
from datetime import datetime, timezone

import pytest

from willhaben_dealbot import db as db_module

NOW = datetime(2026, 12, 10, 10, 0, 0, tzinfo=timezone.utc)


def test_migration_adds_url_and_watchlist(tmp_path):
    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE deal_feedback (id INTEGER PRIMARY KEY AUTOINCREMENT, ad_id TEXT NOT NULL,"
                 " profile TEXT NOT NULL, verdict TEXT NOT NULL, buy_price REAL, created_at TEXT NOT NULL)")
    conn.execute("PRAGMA user_version = 3")
    conn.commit()
    conn.close()
    conn = db_module.connect(path)
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(deal_feedback)").fetchall()]
    assert {"sold_price", "sold_date", "listed_date", "fees_eur"} <= set(cols)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 6


def test_mark_sold_requires_purchase(conn):
    with pytest.raises(ValueError):
        db_module.mark_sold(conn, "1", 500.0, "2026-12-20")  # nie gekauft
    db_module.record_feedback(conn, "1", "p1", "echter_deal", None, NOW)
    with pytest.raises(ValueError):
        db_module.mark_sold(conn, "1", 500.0, "2026-12-20")  # Feedback, aber kein Kauf
    db_module.record_feedback(conn, "1", "p1", "gekauft", 300.0, NOW)
    db_module.mark_sold(conn, "1", 500.0, "2026-12-20", fees=10.0)
    rows = db_module.portfolio_rows(conn)
    assert rows[0]["net"] == 500.0 - 300.0 - 10.0
    assert rows[0]["hold_days"] == 9  # 10.12. 10:00 -> 20.12. 00:00 = 9 volle Tage
    assert rows[0]["status"] == "verkauft"


def test_mark_listed(conn):
    db_module.record_feedback(conn, "1", "p1", "gekauft", 300.0, NOW)
    db_module.mark_listed(conn, "1", "2026-12-15")
    assert db_module.portfolio_rows(conn)[0]["listed_date"] == "2026-12-15"
    with pytest.raises(ValueError):
        db_module.mark_listed(conn, "unbekannt", "2026-12-15")


def test_portfolio_summary_aggregates(conn):
    db_module.record_feedback(conn, "1", "p1", "gekauft", 300.0, datetime(2026, 12, 1, tzinfo=timezone.utc))
    db_module.mark_sold(conn, "1", 450.0, "2026-12-11", fees=0.0)   # +150, 10 Tage
    db_module.record_feedback(conn, "2", "p1", "gekauft", 200.0, datetime(2026, 12, 5, tzinfo=timezone.utc))
    db_module.mark_sold(conn, "2", 260.0, "2026-12-15", fees=10.0)  # +50, 10 Tage
    db_module.record_feedback(conn, "3", "p2", "gekauft", 100.0, datetime(2026, 12, 8, tzinfo=timezone.utc))  # aktiv
    summ = db_module.portfolio_summary(conn)
    assert summ["total_net"] == 200.0
    assert summ["bound_capital"] == 100.0
    assert summ["active_count"] == 1
    assert summ["sold_count"] == 2
    assert summ["avg_hold_days"] == 10.0
    assert summ["top_profiles"][0] == ("p1", 200.0)

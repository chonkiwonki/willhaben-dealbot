from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS ads (
    ad_id TEXT PRIMARY KEY,
    profile TEXT NOT NULL,
    title TEXT,
    price REAL,
    created TEXT,
    last_price REAL,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    last_alert TEXT
);
CREATE TABLE IF NOT EXISTS price_stats (
    profile TEXT PRIMARY KEY,
    median REAL,
    sample_size INTEGER NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ad_id TEXT NOT NULL,
    profile TEXT NOT NULL,
    kind TEXT NOT NULL,
    price REAL,
    old_price REAL,
    created_at TEXT NOT NULL
);
"""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    columns = [row["name"] for row in conn.execute("PRAGMA table_info(ads)").fetchall()]
    if "last_alert" not in columns:
        conn.execute("ALTER TABLE ads ADD COLUMN last_alert TEXT")
    conn.commit()
    return conn


def get_ad(conn: sqlite3.Connection, ad_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM ads WHERE ad_id = ?", (ad_id,)).fetchone()


def insert_ad(conn: sqlite3.Connection, ad, profile: str, now: datetime) -> None:
    now_iso = now.isoformat()
    created_iso = ad.created.isoformat() if ad.created else None
    conn.execute(
        "INSERT INTO ads (ad_id, profile, title, price, created, last_price, first_seen, last_seen)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (ad.ad_id, profile, ad.title, ad.price, created_iso, ad.price, now_iso, now_iso),
    )
    conn.commit()


def update_price(conn: sqlite3.Connection, ad_id: str, new_price: float, now: datetime) -> None:
    conn.execute(
        "UPDATE ads SET last_price = price, price = ?, last_seen = ? WHERE ad_id = ?",
        (new_price, now.isoformat(), ad_id),
    )
    conn.commit()


def touch_ad(conn: sqlite3.Connection, ad_id: str, now: datetime) -> None:
    conn.execute("UPDATE ads SET last_seen = ? WHERE ad_id = ?", (now.isoformat(), ad_id))
    conn.commit()


def record_event(conn: sqlite3.Connection, ad_id: str, profile: str, kind: str,
                 price: float | None, old_price: float | None, now: datetime) -> None:
    conn.execute(
        "INSERT INTO events (ad_id, profile, kind, price, old_price, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (ad_id, profile, kind, price, old_price, now.isoformat()),
    )
    conn.commit()


def get_state(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def set_state(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO state (key, value) VALUES (?, ?)"
        " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()


def upsert_price_stat(conn: sqlite3.Connection, profile: str, median: float | None,
                      sample_size: int, now: datetime) -> None:
    conn.execute(
        "INSERT INTO price_stats (profile, median, sample_size, updated_at) VALUES (?, ?, ?, ?)"
        " ON CONFLICT(profile) DO UPDATE SET median = excluded.median,"
        " sample_size = excluded.sample_size, updated_at = excluded.updated_at",
        (profile, median, sample_size, now.isoformat()),
    )
    conn.commit()


def get_price_stat(conn: sqlite3.Connection, profile: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM price_stats WHERE profile = ?", (profile,)).fetchone()


def profile_prices(conn: sqlite3.Connection, profile: str) -> list[float]:
    rows = conn.execute(
        "SELECT price FROM ads WHERE profile = ? AND price IS NOT NULL", (profile,)
    ).fetchall()
    return [row["price"] for row in rows]


def set_last_alert(conn: sqlite3.Connection, ad_id: str, now: datetime) -> None:
    conn.execute("UPDATE ads SET last_alert = ? WHERE ad_id = ?", (now.isoformat(), ad_id))
    conn.commit()


def list_ads(conn: sqlite3.Connection, profile: str | None = None) -> list[sqlite3.Row]:
    if profile:
        return conn.execute("SELECT * FROM ads WHERE profile = ? ORDER BY first_seen DESC", (profile,)).fetchall()
    return conn.execute("SELECT * FROM ads ORDER BY first_seen DESC").fetchall()

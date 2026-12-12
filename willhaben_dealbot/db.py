from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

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
    last_alert TEXT,
    bundesland TEXT,
    paylivery INTEGER
);
CREATE TABLE IF NOT EXISTS price_stats (
    profile TEXT NOT NULL,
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
CREATE TABLE IF NOT EXISTS deal_feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ad_id TEXT NOT NULL,
    profile TEXT NOT NULL,
    verdict TEXT NOT NULL,
    buy_price REAL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ads_profile ON ads(profile);
CREATE INDEX IF NOT EXISTS idx_ads_last_alert ON ads(last_alert);
CREATE INDEX IF NOT EXISTS idx_events_created ON events(created_at);
CREATE INDEX IF NOT EXISTS idx_events_profile ON events(profile);
CREATE INDEX IF NOT EXISTS idx_price_stats_profile ON price_stats(profile, updated_at);
CREATE INDEX IF NOT EXISTS idx_feedback_ad ON deal_feedback(ad_id);
"""

SCHEMA_VERSION = 3
CLEANUP_DAYS = 90


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def migrate(conn: sqlite3.Connection) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version < SCHEMA_VERSION:
        conn.executescript(SCHEMA)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        conn.commit()


def record_feedback(conn: sqlite3.Connection, ad_id: str, profile: str, verdict: str,
                    buy_price: float | None, now: datetime) -> None:
    conn.execute(
        "INSERT INTO deal_feedback (ad_id, profile, verdict, buy_price, created_at) VALUES (?, ?, ?, ?, ?)",
        (ad_id, profile, verdict, buy_price, now.isoformat()),
    )
    conn.commit()


def get_feedback_for_ad(conn: sqlite3.Connection, ad_id: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM deal_feedback WHERE ad_id = ? ORDER BY created_at DESC LIMIT 1", (ad_id,)
    ).fetchone()


def feedback_stats_since(conn: sqlite3.Connection, profile: str, since: datetime) -> dict:
    rows = conn.execute(
        "SELECT verdict, COUNT(*) AS n FROM deal_feedback WHERE profile = ? AND created_at >= ?"
        " GROUP BY verdict", (profile, since.isoformat())).fetchall()
    return {row["verdict"]: row["n"] for row in rows}


def cleanup_old_data(conn: sqlite3.Connection, now: datetime,
                     days: int = CLEANUP_DAYS) -> tuple[int, int]:
    cutoff = (now - timedelta(days=days)).isoformat()
    cur_e = conn.execute("DELETE FROM events WHERE created_at < ?", (cutoff,))
    cur_a = conn.execute("DELETE FROM ads WHERE last_seen < ?", (cutoff,))
    conn.commit()
    return cur_e.rowcount, cur_a.rowcount


def connect(path: str) -> sqlite3.Connection:
    import os
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute("PRAGMA journal_mode = WAL")
    columns = [row["name"] for row in conn.execute("PRAGMA table_info(ads)").fetchall()]
    if columns:
        if "last_alert" not in columns:
            conn.execute("ALTER TABLE ads ADD COLUMN last_alert TEXT")
        if "bundesland" not in columns:
            conn.execute("ALTER TABLE ads ADD COLUMN bundesland TEXT")
        if "paylivery" not in columns:
            conn.execute("ALTER TABLE ads ADD COLUMN paylivery INTEGER")
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'price_stats'"
    ).fetchone()
    if row and "PRIMARY KEY" in (row["sql"] or "").upper():
        conn.executescript(
            "ALTER TABLE price_stats RENAME TO price_stats_old;"
            "CREATE TABLE price_stats ("
            " profile TEXT NOT NULL, median REAL, sample_size INTEGER NOT NULL, updated_at TEXT NOT NULL);"
            "INSERT INTO price_stats SELECT profile, median, sample_size, updated_at FROM price_stats_old;"
            "DROP TABLE price_stats_old;"
        )
    conn.commit()
    conn.executescript(SCHEMA)
    migrate(conn)
    return conn


def get_ad(conn: sqlite3.Connection, ad_id: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM ads WHERE ad_id = ?", (ad_id,)).fetchone()


def insert_ad(conn: sqlite3.Connection, ad, profile: str, now: datetime, commit: bool = True) -> None:
    now_iso = now.isoformat()
    created_iso = ad.created.isoformat() if ad.created else None
    conn.execute(
        "INSERT OR IGNORE INTO ads (ad_id, profile, title, price, created, last_price, first_seen,"
        " last_seen, bundesland, paylivery) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (ad.ad_id, profile, ad.title, ad.price, created_iso, ad.price, now_iso, now_iso,
         getattr(ad, "bundesland", "") or "", 1 if getattr(ad, "paylivery", False) else 0),
    )
    if commit:
        conn.commit()


def update_price(conn: sqlite3.Connection, ad_id: str, new_price: float, now: datetime,
                 commit: bool = True) -> None:
    conn.execute(
        "UPDATE ads SET last_price = price, price = ?, last_seen = ? WHERE ad_id = ?",
        (new_price, now.isoformat(), ad_id),
    )
    if commit:
        conn.commit()


def touch_ad(conn: sqlite3.Connection, ad_id: str, now: datetime, commit: bool = True) -> None:
    conn.execute("UPDATE ads SET last_seen = ? WHERE ad_id = ?", (now.isoformat(), ad_id))
    if commit:
        conn.commit()


def record_event(conn: sqlite3.Connection, ad_id: str, profile: str, kind: str,
                 price: float | None, old_price: float | None, now: datetime,
                 commit: bool = True) -> None:
    conn.execute(
        "INSERT INTO events (ad_id, profile, kind, price, old_price, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (ad_id, profile, kind, price, old_price, now.isoformat()),
    )
    if commit:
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


def insert_price_stat(conn: sqlite3.Connection, profile: str, median: float | None,
                      sample_size: int, now: datetime, commit: bool = True) -> None:
    conn.execute(
        "INSERT INTO price_stats (profile, median, sample_size, updated_at) VALUES (?, ?, ?, ?)",
        (profile, median, sample_size, now.isoformat()),
    )
    if commit:
        conn.commit()


def get_price_stat(conn: sqlite3.Connection, profile: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM price_stats WHERE profile = ? ORDER BY updated_at DESC LIMIT 1", (profile,)
    ).fetchone()


def get_price_stat_history(conn: sqlite3.Connection, profile: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT updated_at, median, sample_size FROM price_stats WHERE profile = ?"
        " AND median IS NOT NULL ORDER BY updated_at ASC",
        (profile,),
    ).fetchall()


def count_events_since(conn: sqlite3.Connection, since: datetime) -> int:
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM events WHERE created_at >= ?", (since.isoformat(),)
    ).fetchone()
    return row["n"]


def count_distinct_profiles(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COUNT(DISTINCT profile) AS n FROM ads").fetchone()
    return row["n"]


def profile_prices(conn: sqlite3.Connection, profile: str, limit: int | None = None,
                   bundesland: str = "", paylivery: bool | None = None) -> list[float]:
    """Preise eines Profils; mit limit nur die zuletzt gesehenen N (schneller, marktnaeher).
    bundesland/paylivery spiegeln die globalen Scan-Filter, damit der Median zur
    gefilterten Welt passt."""
    sql = "SELECT price FROM ads WHERE profile = ? AND price IS NOT NULL AND price > 0"
    args: list = [profile]
    bl = (bundesland or "").strip().lower()
    if bl and bl != "alle":
        sql += " AND LOWER(COALESCE(bundesland, '')) = ?"
        args.append(bl)
    if paylivery is not None:
        sql += " AND COALESCE(paylivery, 0) = ?"
        args.append(1 if paylivery else 0)
    if limit:
        sql += " ORDER BY last_seen DESC LIMIT ?"
        args.append(limit)
    rows = conn.execute(sql, args).fetchall()
    return [row["price"] for row in rows]


def set_last_alert(conn: sqlite3.Connection, ad_id: str, now: datetime, commit: bool = True) -> None:
    conn.execute("UPDATE ads SET last_alert = ? WHERE ad_id = ?", (now.isoformat(), ad_id))
    if commit:
        conn.commit()


def list_ads(conn: sqlite3.Connection, profile: str | None = None) -> list[sqlite3.Row]:
    if profile:
        return conn.execute("SELECT * FROM ads WHERE profile = ? ORDER BY first_seen DESC", (profile,)).fetchall()
    return conn.execute("SELECT * FROM ads ORDER BY first_seen DESC").fetchall()

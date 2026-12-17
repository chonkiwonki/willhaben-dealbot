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
    paylivery INTEGER,
    url TEXT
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
    created_at TEXT NOT NULL,
    sold_price REAL,
    sold_date TEXT,
    listed_date TEXT,
    fees_eur REAL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_ads_profile ON ads(profile);
CREATE INDEX IF NOT EXISTS idx_ads_profile_lastseen ON ads(profile, last_seen);
CREATE INDEX IF NOT EXISTS idx_ads_last_alert ON ads(last_alert);
CREATE INDEX IF NOT EXISTS idx_events_created ON events(created_at);
CREATE INDEX IF NOT EXISTS idx_events_ad_created ON events(ad_id, created_at);
CREATE INDEX IF NOT EXISTS idx_events_profile ON events(profile);
CREATE INDEX IF NOT EXISTS idx_price_stats_profile ON price_stats(profile, updated_at);
CREATE INDEX IF NOT EXISTS idx_feedback_ad ON deal_feedback(ad_id);
CREATE TABLE IF NOT EXISTS watchlist (
    ad_id TEXT PRIMARY KEY,
    profile TEXT NOT NULL,
    threshold REAL NOT NULL,
    created_at TEXT NOT NULL,
    alerted INTEGER DEFAULT 0
);
"""

SCHEMA_VERSION = 6
CLEANUP_DAYS = 90


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def migrate(conn: sqlite3.Connection) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    cols = {r[1] for r in conn.execute("PRAGMA table_info(ads)").fetchall()}
    if "url" not in cols:
        conn.execute("ALTER TABLE ads ADD COLUMN url TEXT")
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
    fb_cols = [r["name"] for r in conn.execute("PRAGMA table_info(deal_feedback)").fetchall()]
    if fb_cols:
        for col, decl in [("sold_price", "REAL"), ("sold_date", "TEXT"),
                          ("listed_date", "TEXT"), ("fees_eur", "REAL DEFAULT 0")]:
            if col not in fb_cols:
                conn.execute(f"ALTER TABLE deal_feedback ADD COLUMN {col} {decl}")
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
        " last_seen, bundesland, paylivery, url) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (ad.ad_id, profile, ad.title, ad.price, created_iso, ad.price, now_iso, now_iso,
         getattr(ad, "bundesland", "") or "", 1 if getattr(ad, "paylivery", False) else 0,
         getattr(ad, "url", "") or ""),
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


def get_price_stat_history_daily(conn: sqlite3.Connection, profile: str,
                                 days: int = 30) -> list[dict]:
    """Ø-Median pro Tag (letzte N Tage) - geglaettet, sonst ist der Chart ein Zickzack
    aus hunderten Scan-Punkten."""
    rows = conn.execute(
        "SELECT substr(updated_at, 1, 10) AS day, AVG(median) AS avg_median, COUNT(*) AS n"
        " FROM price_stats WHERE profile = ? AND median IS NOT NULL"
        " AND updated_at >= datetime('now', ?)"
        " GROUP BY day ORDER BY day ASC",
        (profile, f"-{days} days")).fetchall()
    out = [{"day": r["day"], "median": r["avg_median"], "n": r["n"]} for r in rows]
    if len(out) < 2:
        # zu wenig Tage -> stuendlich über die letzten 24h, sonst sieht der Chart "keine Daten"
        rows = conn.execute(
            "SELECT substr(updated_at, 1, 13) AS hour, AVG(median) AS avg_median, COUNT(*) AS n"
            " FROM price_stats WHERE profile = ? AND median IS NOT NULL"
            " AND updated_at >= datetime('now', '-1 day')"
            " GROUP BY hour ORDER BY hour ASC", (profile,)).fetchall()
        out = [{"day": r["hour"], "median": r["avg_median"], "n": r["n"]} for r in rows]
    return out


def get_price_stat_history(conn: sqlite3.Connection, profile: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT updated_at, median, sample_size FROM price_stats WHERE profile = ?"
        " AND median IS NOT NULL ORDER BY updated_at ASC",
        (profile,),
    ).fetchall()


def count_events_since(conn: sqlite3.Connection, since: datetime,
                       kinds=("new", "price_drop")) -> int:
    """Events seit Zeitpunkt; default nur echte Deals (new/price_drop), 'gone' zaehlt nicht."""
    if kinds:
        placeholders = ",".join("?" * len(kinds))
        row = conn.execute(
            f"SELECT COUNT(*) AS n FROM events WHERE created_at >= ? AND kind IN ({placeholders})",
            (since.isoformat(), *kinds)).fetchone()
    else:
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


def _latest_feedback(conn, ad_id: str):
    return conn.execute(
        "SELECT * FROM deal_feedback WHERE ad_id = ? ORDER BY created_at DESC, id DESC LIMIT 1",
        (ad_id,)).fetchone()


def mark_sold(conn: sqlite3.Connection, ad_id: str, sold_price: float,
              sold_date: str, fees: float = 0.0) -> None:
    """Verkauf erfassen. Nur moeglich, wenn es einen 'gekauft'-Eintrag gibt."""
    row = _latest_feedback(conn, ad_id)
    if row is None or row["verdict"] != "gekauft" or row["buy_price"] is None:
        raise ValueError("Verkauf nur mit vorherigem 'Gekauft' (mit Kaufpreis) moeglich")
    conn.execute(
        "UPDATE deal_feedback SET sold_price = ?, sold_date = ?, fees_eur = ? WHERE id = ?",
        (sold_price, sold_date, fees, row["id"]))
    conn.commit()


def mark_listed(conn: sqlite3.Connection, ad_id: str, listed_date: str) -> None:
    row = _latest_feedback(conn, ad_id)
    if row is None:
        raise ValueError("Kein Feedback-Eintrag fuer diese Anzeige")
    conn.execute("UPDATE deal_feedback SET listed_date = ? WHERE id = ?", (listed_date, row["id"]))
    conn.commit()


def portfolio_rows(conn: sqlite3.Connection) -> list[dict]:
    """Alle gekauften Deals mit Verkaufsdaten; Netto = sold - buy - fees; Haltedauer in Tagen."""
    rows = conn.execute(
        "SELECT f.ad_id, f.profile, f.buy_price, f.created_at, f.sold_price, f.sold_date,"
        " f.listed_date, f.fees_eur, a.title, a.url FROM deal_feedback f"
        " LEFT JOIN ads a ON a.ad_id = f.ad_id"
        " WHERE f.verdict = 'gekauft' ORDER BY f.created_at DESC").fetchall()
    out = []
    for r in rows:
        net = None
        hold_days = None
        if r["sold_price"] is not None and r["buy_price"] is not None:
            net = r["sold_price"] - r["buy_price"] - (r["fees_eur"] or 0.0)
            try:
                d0 = datetime.fromisoformat(r["created_at"])
                d1 = datetime.fromisoformat(r["sold_date"])
                if d0.tzinfo is None:
                    d0 = d0.replace(tzinfo=timezone.utc)
                if d1.tzinfo is None:
                    d1 = d1.replace(tzinfo=timezone.utc)
                hold_days = max(0, (d1 - d0).days)
            except (ValueError, TypeError):
                hold_days = None
        out.append({
            "ad_id": r["ad_id"], "profile": r["profile"],
            "title": r["title"] or f"Anzeige {r['ad_id']}",
            "url": ad_url(r["ad_id"], r["title"], r["url"]), "buy_price": r["buy_price"],
            "created_at": r["created_at"],
            "sold_price": r["sold_price"], "sold_date": r["sold_date"],
            "listed_date": r["listed_date"], "fees": r["fees_eur"] or 0.0,
            "status": "verkauft" if r["sold_price"] is not None else "gekauft (aktiv)",
            "net": net, "hold_days": hold_days,
        })
    return out


def portfolio_summary(conn: sqlite3.Connection) -> dict:
    rows = portfolio_rows(conn)
    sold = [r for r in rows if r["net"] is not None]
    active = [r for r in rows if r["sold_price"] is None]
    per_profile: dict[str, float] = {}
    for r in sold:
        per_profile[r["profile"]] = per_profile.get(r["profile"], 0.0) + r["net"]
    holds = [r["hold_days"] for r in sold if r["hold_days"] is not None]
    return {
        "total_net": sum(r["net"] for r in sold),
        "bound_capital": sum(r["buy_price"] or 0.0 for r in active),
        "active_count": len(active),
        "sold_count": len(sold),
        "avg_hold_days": (sum(holds) / len(holds)) if holds else None,
        "top_profiles": sorted(per_profile.items(), key=lambda kv: kv[1], reverse=True)[:3],
    }


def price_history(conn: sqlite3.Connection, ad_id: str) -> list[dict]:
    """Preisverlauf einer Anzeige aus events (new/price_drop) + aktuellem ads.price."""
    rows = conn.execute(
        "SELECT kind, price, old_price, created_at FROM events WHERE ad_id = ?"
        " AND kind IN ('new','price_drop') ORDER BY created_at ASC", (ad_id,)).fetchall()
    ad = get_ad(conn, ad_id)
    out = [{"kind": r["kind"], "price": r["price"], "old_price": r["old_price"],
            "at": r["created_at"]} for r in rows]
    if ad is not None and ad["price"] is not None:
        out.append({"kind": "aktuell", "price": ad["price"], "old_price": ad["last_price"],
                    "at": ad["last_seen"]})
    return out


def record_gone_once(conn: sqlite3.Connection, ad_id: str, profile: str, now: datetime) -> bool:
    """Event 'gone' genau einmal pro Anzeige (wenn sie laenger nicht mehr gesehen wurde)."""
    recent = conn.execute(
        "SELECT 1 FROM events WHERE ad_id = ? AND kind = 'gone'"
        " AND created_at >= ?", (ad_id, (now - timedelta(days=7)).isoformat())).fetchone()
    if recent:
        return False
    conn.execute(
        "INSERT INTO events (ad_id, profile, kind, price, old_price, created_at) VALUES (?, ?, 'gone', NULL, NULL, ?)",
        (ad_id, profile, now.isoformat()))
    conn.commit()
    return True


def median_by_bundesland(conn: sqlite3.Connection, profile: str, bundesland: str,
                         limit: int = 300) -> float | None:
    rows = conn.execute(
        "SELECT price FROM ads WHERE profile = ? AND price IS NOT NULL AND price > 0"
        " AND LOWER(COALESCE(bundesland,'')) = ? ORDER BY last_seen DESC LIMIT ?",
        (profile, bundesland.lower(), limit)).fetchall()
    prices = [r["price"] for r in rows]
    import statistics
    return statistics.median(prices) if prices else None


def ad_url(ad_id: str, title: str | None = None, stored_url: str | None = None) -> str:
    """Korrekte willhaben-URL: gespeicherte URL, sonst Slug aus Titel + ID
    (reine /iad/<id>-Links ohne Slug sind ungueltig)."""
    if stored_url and stored_url.startswith("http"):
        return stored_url
    import re
    if title:
        slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60]
        if slug:
            return f"https://www.willhaben.at/iad/{slug}-{ad_id}/"
    return f"https://www.willhaben.at/iad/{ad_id}/"


def watch_add(conn: sqlite3.Connection, ad_id: str, profile: str, threshold: float, now) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO watchlist (ad_id, profile, threshold, created_at, alerted)"
        " VALUES (?, ?, ?, ?, 0)", (ad_id, profile, threshold, now.isoformat()))
    conn.commit()


def watch_check(conn: sqlite3.Connection, ad_id: str, price: float | None) -> float | None:
    """Threshold, wenn Preis <= Schwelle und noch nicht alarmiert; sonst None."""
    if price is None:
        return None
    row = conn.execute(
        "SELECT threshold, alerted FROM watchlist WHERE ad_id = ?", (ad_id,)).fetchone()
    if row and not row["alerted"] and price <= row["threshold"]:
        return row["threshold"]
    return None


def watch_mark_alerted(conn: sqlite3.Connection, ad_id: str) -> None:
    conn.execute("UPDATE watchlist SET alerted = 1 WHERE ad_id = ?", (ad_id,))
    conn.commit()


def watch_remove(conn: sqlite3.Connection, ad_id: str) -> None:
    conn.execute("DELETE FROM watchlist WHERE ad_id = ?", (ad_id,))
    conn.commit()

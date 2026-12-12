from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from willhaben_dealbot import monitor
from willhaben_dealbot.cli import LOG_BACKUPS, LOG_MAX_BYTES, setup_logging
from willhaben_dealbot.notify import vienna_now, minutes_since
import logging


def test_vienna_timezone():
    now = vienna_now()
    assert now.utcoffset() in (timedelta(hours=1), timedelta(hours=2))  # CET/CEST (Fallback auch ok)
    created = now - timedelta(minutes=90)
    assert minutes_since(created, now) == 90


def test_profile_pause_blocks_until_timeout(conn, cfg, now):
    monitor.pause_profile(conn, "p", now, pause_seconds=1800)
    assert monitor.should_run(conn, "p", 180, now + timedelta(minutes=29)) is False
    assert monitor.should_run(conn, "p", 180, now + timedelta(minutes=31)) is True


def test_api_failure_warns_and_pauses(conn, cfg, now):
    from willhaben_dealbot.api import UnexpectedSchemaError

    def broken(p):
        raise UnexpectedSchemaError("Struktur geaendert")

    warnings = []
    results = monitor.run_once(cfg, conn, broken, now=now, warnings=warnings)
    assert results["iphone"] == []
    assert any("pausiert" in w for w in warnings)


def test_log_rotation_config(tmp_path):
    setup_logging(verbose=False, log_file=tmp_path / "dealbot.log")
    root = logging.getLogger()
    rotating = [h for h in root.handlers if isinstance(h, logging.handlers.RotatingFileHandler)]
    assert rotating, "RotatingFileHandler fehlt"
    assert rotating[0].maxBytes == LOG_MAX_BYTES == 5 * 1024 * 1024
    assert rotating[0].backupCount == LOG_BACKUPS
    logging.getLogger().handlers = []


def test_db_busy_timeout_and_wal(conn):
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 30000
    mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert mode.lower() == "wal"


def test_urls_shortened_in_error_messages():
    from willhaben_dealbot.api import short_url
    from willhaben_dealbot.selftest import clean_detail
    url = "https://www.willhaben.at/iapi/search?keywords=iPhone+14&priceMax=450"
    assert short_url(url) == "https://www.willhaben.at/iapi/search"
    detail = clean_detail(f"API-Fehler: HTTP 403 ({url})")
    assert "keywords" not in detail and "iPhone" not in detail
    assert "willhaben.at/iapi/search" in detail


def test_program_dir_and_bundled_example_config():
    from willhaben_dealbot.config import bundled_file, program_dir, EXAMPLE_CONFIG
    import sys
    if not getattr(sys, "frozen", False):
        assert (program_dir() / "dealbot.py").is_file()
        assert (program_dir() / "willhaben_dealbot").is_dir()
    assert EXAMPLE_CONFIG.is_file()
    assert bundled_file("config.example.ini").is_file()

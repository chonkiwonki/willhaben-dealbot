"""Tests fuer den fruehen Crash-Handler (crashlog): Start-Marker, Stacktrace
im Log, Idempotenz, sauberes Ende via atexit."""

import sys
import threading

import pytest

from willhaben_dealbot import crashlog


@pytest.fixture(autouse=True)
def _reset_crashlog_state(monkeypatch):
    monkeypatch.setattr(crashlog, "_installed", False)
    monkeypatch.setattr(crashlog, "_log_path", None)


def test_install_writes_start_marker_and_returns_path(tmp_path):
    log = tmp_path / "data" / "dealbot.log"
    result = crashlog.install_crash_handler(log)
    assert result == log
    content = log.read_text(encoding="utf-8")
    assert "=== START willhaben-dealbot" in content


def test_unhandled_exception_lands_in_log(tmp_path):
    log = tmp_path / "dealbot.log"
    crashlog.install_crash_handler(log)
    try:
        raise ValueError("kaputt")
    except ValueError:
        exc_type, exc, tb = sys.exc_info()
        sys.excepthook(exc_type, exc, tb)
    content = log.read_text(encoding="utf-8")
    assert "UNBEHANDELTER FEHLER" in content
    assert "ValueError: kaputt" in content


def test_threading_excepthook_lands_in_log(tmp_path):
    log = tmp_path / "dealbot.log"
    crashlog.install_crash_handler(log)

    def boom():
        raise RuntimeError("thread kaputt")

    t = threading.Thread(target=boom)
    t.start()
    t.join(timeout=5)
    content = log.read_text(encoding="utf-8")
    assert "RuntimeError: thread kaputt" in content


def test_install_is_idempotent(tmp_path):
    log = tmp_path / "dealbot.log"
    first = crashlog.install_crash_handler(log)
    second = crashlog.install_crash_handler(tmp_path / "other.log")
    assert first == second == log
    assert log.read_text(encoding="utf-8").count("=== START") == 1


def test_crash_log_path_returns_path():
    path = crashlog.crash_log_path()
    assert path.name == "dealbot.log"
    assert path.parent.name == "data" or path.parent.name == "WillhabenDealbot"

"""Regressionstests: thread-lokale Keep-Alive-Connections ( kein Race bei paralleler
Seitensuche) und gebündeltes Commit in scan_profile (ein Commit pro Scan)."""

import threading
import time
from datetime import UTC, datetime
from typing import ClassVar

from willhaben_dealbot import api, monitor
from willhaben_dealbot import db as db_module
from willhaben_dealbot.api import Ad
from willhaben_dealbot.config import SearchProfile


class _FakeResp:
    status = 200

    def __init__(self, body):
        self._body = body

    def read(self):
        return self._body


class _FakeConn:
    """Pro Instanz wird gleichzeitige request()-Nutzung gezaehlt (Race-Erkennung)."""
    instances: ClassVar[list] = []
    max_active_per_conn: ClassVar[int] = 0
    lock: ClassVar = threading.Lock()

    def __init__(self, host, timeout=None):
        self.host = host
        self.active = 0
        with _FakeConn.lock:
            _FakeConn.instances.append(self)

    def request(self, method, path, headers=None):
        with _FakeConn.lock:
            self.active += 1
            _FakeConn.max_active_per_conn = max(_FakeConn.max_active_per_conn, self.active)
        time.sleep(0.02)

    def getresponse(self):
        with _FakeConn.lock:
            self.active -= 1
        return _FakeResp(b"{}")

    def close(self):
        pass


class _FakeHttp:
    HTTPSConnection = _FakeConn


def test_keepalive_session_uses_thread_local_connections(monkeypatch):
    session = api._KeepAliveSession()
    monkeypatch.setattr(session, "_http", _FakeHttp)
    _FakeConn.instances.clear()
    _FakeConn.max_active_per_conn = 0
    threads = [threading.Thread(target=session.get,
                                args=("https://www.willhaben.at/x", {}, 5)) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert len(_FakeConn.instances) >= 2  # mehrere Threads -> eigene Verbindungen
    assert _FakeConn.max_active_per_conn == 1  # nie zwei Requests auf derselben Connection


class _CountingConn:
    """Delegiert an sqlite3.Connection, zaehlt aber commit()-Aufrufe."""

    def __init__(self, conn):
        self._conn = conn
        self.commits = 0

    def commit(self):
        self.commits += 1
        self._conn.commit()

    def __getattr__(self, name):
        return getattr(self._conn, name)


def _ad(ad_id, price=100.0, title="iPhone 13"):
    return Ad(ad_id=ad_id, title=title, price=price,
              created=datetime(2026, 12, 12, tzinfo=UTC),
              url="https://www.willhaben.at/iad/x")


def test_scan_profile_batches_single_commit(tmp_path):
    conn = _CountingConn(db_module.connect(str(tmp_path / "t.db")))
    profile = SearchProfile(name="p1", keywords="iPhone 13", price_min=10, price_max=500)
    now = datetime(2026, 12, 12, tzinfo=UTC)
    ads = [_ad(str(i)) for i in range(20)]
    hits = monitor.scan_profile(conn, profile, ads, now)
    assert len(hits) == 20
    assert conn.commits == 1  # ein Commit fuer den ganzen Scan
    assert db_module.get_ad(conn, "5") is not None

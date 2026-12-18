"""QA-Runde 3, Block 2: Staffelung, Langzeit-Speicher, Keep-Alive."""
import tracemalloc
from datetime import timedelta

from willhaben_dealbot import monitor


def test_profile_stagger_offset(conn, cfg, make_ad, now):
    import zlib
    off_a = monitor.profile_offset_seconds("iphone", 60)
    off_b = monitor.profile_offset_seconds("andere", 60)
    assert 0 <= off_a < 60 and 0 <= off_b < 60
    assert off_a == zlib.crc32(b"iphone") % 60  # stabil, nicht random pro Prozess
    monitor.mark_run(conn, "p", now)
    assert monitor.should_run(conn, "p", 60, now + timedelta(seconds=59), offset_seconds=30) is False
    assert monitor.should_run(conn, "p", 60, now + timedelta(seconds=90), offset_seconds=30) is True


def test_long_run_memory_stable(conn, cfg, make_ad, now):
    """Simulierter Langzeittest: viele Zyklen, Speicher darf nicht steigen."""
    cfg.min_interval_seconds = 0
    cfg.profiles[0].deal_threshold_percent = -100.0
    ads = [make_ad(str(i % 50), price=100.0 + i % 20) for i in range(20)]
    tracemalloc.start()
    snap1 = tracemalloc.take_snapshot()
    t = now
    for _ in range(300):
        t = t + timedelta(seconds=2)
        monitor.run_once(cfg, conn, lambda p: ads, now=t, warnings=[])
    snap2 = tracemalloc.take_snapshot()
    tracemalloc.stop()
    growth = sum(s.size_diff for s in snap2.compare_to(snap1, "filename")) / 1024 / 1024
    assert growth < 20, f"Speicher waechst um {growth:.1f} MB in 300 Zyklen"


def test_calibration_hint():
    assert monitor.calibration_hint(0, 0) == "noch zu wenig Feedback"
    assert "senken" in monitor.calibration_hint(1, 10)
    assert "anheben" in monitor.calibration_hint(9, 10)
    assert "passt" in monitor.calibration_hint(5, 10)


def test_keepalive_session_reconnects(monkeypatch):
    from willhaben_dealbot import api
    session = api._KeepAliveSession()
    calls = {"n": 0}

    class FakeConn:
        def __init__(self, host, timeout=None):
            self.host = host
        def request(self, method, path, headers=None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("verbindung weg")
        def getresponse(self):
            class R:
                status = 200
                def read(self):
                    return b"{}"
            return R()
        def close(self):
            pass

    import http.client
    monkeypatch.setattr(http.client, "HTTPSConnection", FakeConn)
    status, _body, _ra = session.get("https://www.willhaben.at/iapi/search?x=1", {}, 10)
    assert status == 200 and calls["n"] == 2  # erster Versuch fehlgeschlagen, Reconnect

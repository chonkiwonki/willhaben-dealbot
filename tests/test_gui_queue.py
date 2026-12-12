"""Regressionstest: Jeder Hit aus run_once muss als ("hit", ...) in die
GUI-Queue gelangen (damit die Deal-Tabelle alle Treffer zeigt), waehrend
nur alarm-relevante Hits ueber den Notifier als ("alert", ...) laufen."""

import queue
import time
from datetime import datetime, timezone

import pytest

from willhaben_dealbot.api import Ad
from willhaben_dealbot.config import Config, SearchProfile
from willhaben_dealbot.monitor import Hit


@pytest.fixture()
def gui_module():
    import willhaben_dealbot.gui as gui
    return gui


def _ad(ad_id="1", title="iPhone 13"):
    return Ad(ad_id=ad_id, title=title, price=300.0,
              created=datetime(2026, 12, 12, tzinfo=timezone.utc),
              url="https://www.willhaben.at/iad/x")


def test_queue_notifier_emits_alert_not_hit(gui_module):
    q = queue.Queue()
    notifier = gui_module.QueueNotifier(q, None)
    hit = Hit(kind="new", ad=_ad(), profile="p1")
    assert notifier.notify(hit) is False
    kind, payload = q.get_nowait()
    assert kind == "alert"
    assert payload is hit


def test_monitor_thread_queues_every_hit(monkeypatch, gui_module):
    hits = [Hit(kind="new", ad=_ad("1"), profile="p1"),
            Hit(kind="new", ad=_ad("2", "iPhone 14"), profile="p1"),
            Hit(kind="price_drop", ad=_ad("3", "iPhone 13 mini"), profile="p1")]

    class FakeConn:
        def close(self):
            pass

    monkeypatch.setattr(gui_module.db_module, "connect", lambda path: FakeConn())
    monkeypatch.setattr(gui_module, "run_once",
                        lambda *a, **k: {"p1": hits})
    monkeypatch.setattr(gui_module, "search_ads", lambda p: [])
    monkeypatch.setattr(gui_module, "search_ads_paged", lambda *a, **k: [])

    cfg = Config(profiles=[SearchProfile(name="p1", keywords="iPhone")],
                 min_interval_seconds=0)
    q = queue.Queue()
    thread = gui_module.MonitorThread(cfg, ":memory:", q, None)

    def stop_after_first_cycle(*a, **k):
        thread.stop()
        return {"p1": hits}

    monkeypatch.setattr(gui_module, "run_once", stop_after_first_cycle)
    thread.start()
    thread.join(timeout=10)
    assert not thread.is_alive()

    kinds = []
    while True:
        try:
            kinds.append(q.get_nowait()[0])
        except queue.Empty:
            break
    assert kinds.count("hit") == 3
    assert kinds.count("status") == 2  # läuft + gestoppt


def test_queue_notifier_send_message_reaches_gui_log_and_real_notifier(gui_module):
    q = queue.Queue()

    class Real:
        def __init__(self):
            self.sent = []

        def send_message(self, text):
            self.sent.append(text)
            return True

    real = Real()
    notifier = gui_module.QueueNotifier(q, real)
    assert notifier.send_message("✅ 3/8 Profile aktiv") is True
    assert real.sent == ["✅ 3/8 Profile aktiv"]
    kinds = []
    while True:
        try:
            kinds.append(q.get_nowait())
        except queue.Empty:
            break
    assert ("log", "✅ 3/8 Profile aktiv") in kinds

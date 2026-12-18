"""Regression: cmd_run --once muss run_once genau einmal ausfuehren und zurueckkehren
(frueher hing die while-Schleife in einer Endlosschleife)."""

from datetime import UTC, datetime

from willhaben_dealbot import cli
from willhaben_dealbot import db as db_module
from willhaben_dealbot.api import Ad
from willhaben_dealbot.config import Config, SearchProfile


def test_cmd_run_once_executes_single_cycle(monkeypatch, tmp_path):
    calls = []

    def fake_run_once(cfg, conn, search_fn, **kwargs):
        calls.append(kwargs)
        return {"p1": []}

    monkeypatch.setattr(cli, "run_once", fake_run_once)
    real_connect = db_module.connect
    monkeypatch.setattr(cli.db_module, "connect", lambda path: real_connect(":memory:"))

    cfg = Config(profiles=[SearchProfile(name="p1", keywords="iPhone 13")], db_path=str(tmp_path / "t.db"))
    args = cli.build_parser().parse_args(["--config", str(tmp_path / "c.ini"), "run", "--once"])
    rc = cli.cmd_run(cfg, args)
    assert rc == 0
    assert len(calls) == 1  # genau ein Durchlauf, kein Haengen


def test_make_notifier_respects_notify_enabled():
    cfg = Config(notify_enabled=False)
    assert cli._make_notifier(cfg) is None
    cfg = Config(notify_enabled=True)
    assert cli._make_notifier(cfg) is not None


def test_profile_prices_limit_uses_recent_window(tmp_path):
    conn = db_module.connect(str(tmp_path / "t.db"))
    now = datetime(2026, 12, 12, tzinfo=UTC)
    for i in range(50):
        ad = Ad(ad_id=str(i), title=f"iPhone 13 {i}", price=float(100 + i),
                created=now, url="https://www.willhaben.at/iad/x")
        db_module.insert_ad(conn, ad, "p1", now)
    # Preise aelterer Anzeigen aendern -> ohne Limit zaehlt alles, mit Limit nur neueste 10
    from datetime import timedelta
    db_module.update_price(conn, "0", 1.0, now + timedelta(seconds=1))  # eindeutiger, neuerer last_seen
    all_prices = db_module.profile_prices(conn, "p1")
    limited = db_module.profile_prices(conn, "p1", limit=10)
    assert len(all_prices) == 50
    assert len(limited) == 10
    assert 1.0 in limited  # zuletzt geaenderter Preis liegt im Fenster

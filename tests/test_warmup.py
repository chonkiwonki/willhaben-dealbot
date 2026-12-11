from datetime import timedelta

from willhaben_dealbot import db as db_module
from willhaben_dealbot import monitor
from willhaben_dealbot.config import load_example_profiles
from willhaben_dealbot.gui import build_setup_config, default_setup_selection


def test_warmup_creates_price_stat_and_reports_progress(conn, cfg, make_ad, now):
    ads = [make_ad(str(i), price=float(i * 100)) for i in range(1, 6)]
    progress = []

    def paged(p, cb, m):
        cb(len(ads), m)
        return ads

    assert monitor.needs_warmup(conn, "iphone") is True
    median, warmed_ads = monitor.warmup_profile(conn, cfg.profiles[0], now, paged,
                                                progress_cb=lambda p, d, t: progress.append((p, d, t)))
    assert median == 300.0
    assert len(warmed_ads) == 5
    assert progress == [("iphone", 5, monitor.WARMUP_MAX_ADS)]
    stat = db_module.get_price_stat(conn, "iphone")
    assert stat["median"] == 300.0
    assert stat["sample_size"] == 5
    assert monitor.needs_warmup(conn, "iphone") is False


def test_warmup_not_repeated_when_stats_exist(conn, cfg, make_ad, now):
    db_module.insert_price_stat(conn, "iphone", 500.0, 10, now)
    assert monitor.needs_warmup(conn, "iphone") is False
    called = []

    def search(p):
        called.append(1)
        return [make_ad("1", price=500.0)]

    monitor.run_once(cfg, conn, search, now=now, paged_search_fn=lambda p, cb: called.append("paged"))
    assert "paged" not in called
    assert db_module.get_price_stat(conn, "iphone")["median"] == 500.0


def test_run_once_warmup_then_summary_message(conn, cfg, make_ad, now):
    sent = []

    class FakeNotifier:
        def notify(self, hit):
            sent.append(("hit", hit))

        def send_message(self, text):
            sent.append(("msg", text))
            return True

    ads = [make_ad("1", price=100.0), make_ad("2", price=900.0), make_ad("3", price=500.0)]
    warnings = []
    results = monitor.run_once(cfg, conn, lambda p: ads, notifier=FakeNotifier(), now=now,
                               warnings=warnings, paged_search_fn=lambda p, cb, m: ads)
    assert any("Warm-up" in w for w in warnings)
    assert any(m[0] == "msg" and "Median-Preise bereit" in m[1] for m in sent)
    assert monitor.needs_warmup(conn, "iphone") is False
    assert "iphone" in results


def test_example_profiles_import():
    profiles = {p.name: p for p in load_example_profiles()}
    for name in ("thermomix", "skitouren", "dewalt_set", "milwaukee", "iphone13", "iphone14", "ps5", "lego_technic"):
        assert name in profiles, name
    tm = profiles["thermomix"]
    assert tm.keywords == "Thermomix TM6"
    assert (tm.price_min, tm.price_max) == (400.0, 700.0)
    assert tm.deal_threshold_percent == 25.0
    assert "cook-key" in tm.exclude_keywords
    assert profiles["iphone13"].category_id == "2722"
    assert profiles["lego_technic"].deal_threshold_percent == 40.0


def test_paged_search_fn_called_with_three_args(conn, cfg, make_ad, now):
    calls = []

    def paged(p, cb, m):
        calls.append((p.name, m))
        cb(2, m)
        return [make_ad("1", price=100.0), make_ad("2", price=200.0)]

    warnings = []
    monitor.run_once(cfg, conn, lambda p: [], now=now, warnings=warnings, paged_search_fn=paged)
    assert calls == [("iphone", monitor.WARMUP_MAX_ADS)]
    assert db_module.get_price_stat(conn, "iphone")["median"] == 150.0


def test_setup_dialog_defaults_and_build():
    examples = load_example_profiles()
    selected = default_setup_selection(examples)
    assert set(selected) == {"thermomix", "skitouren", "dewalt_set", "iphone13"}
    cfg = build_setup_config("willhaben-test-x1", selected, examples)
    assert cfg.ntfy_topic == "willhaben-test-x1"
    assert [p.name for p in cfg.profiles] == selected
    empty = build_setup_config("t", [], examples)
    assert len(empty.profiles) == 1 and empty.profiles[0].keywords

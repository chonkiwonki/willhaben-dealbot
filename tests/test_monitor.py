from datetime import timedelta

from willhaben_dealbot import monitor


def test_first_run_detects_new_ads(conn, cfg, make_ad, now):
    ads = [make_ad("1", "iPhone 14"), make_ad("2", "iPhone 14 Pro")]
    hits = monitor.scan_profile(conn, cfg.profiles[0], ads, now)
    assert [h.kind for h in hits] == ["new", "new"]
    assert len(monitor.db_module.list_ads(conn)) == 2


def test_second_run_no_hits(conn, cfg, make_ad, now):
    ads = [make_ad("1", "iPhone 14", price=500.0)]
    monitor.scan_profile(conn, cfg.profiles[0], ads, now)
    hits = monitor.scan_profile(conn, cfg.profiles[0], ads, now + timedelta(minutes=5))
    assert hits == []


def test_price_drop_detected(conn, cfg, make_ad, now):
    monitor.scan_profile(conn, cfg.profiles[0], [make_ad("1", "iPhone 14", price=500.0)], now)
    hits = monitor.scan_profile(conn, cfg.profiles[0], [make_ad("1", "iPhone 14", price=420.0)],
                                now + timedelta(minutes=5))
    assert len(hits) == 1
    assert hits[0].kind == "price_drop"
    assert hits[0].old_price == 500.0
    row = monitor.db_module.get_ad(conn, "1")
    assert row["price"] == 420.0
    assert row["last_price"] == 500.0


def test_price_increase_is_not_a_hit(conn, cfg, make_ad, now):
    monitor.scan_profile(conn, cfg.profiles[0], [make_ad("1", price=500.0)], now)
    hits = monitor.scan_profile(conn, cfg.profiles[0], [make_ad("1", price=600.0)], now + timedelta(minutes=5))
    assert hits == []


def test_exclude_keywords_filtered(conn, cfg, make_ad, now):
    profile = cfg.profiles[0]
    profile.exclude_keywords = ["defekt", "gesperrt"]
    ads = [make_ad("1", "iPhone 14 defekt"), make_ad("2", "iPhone 14 top")]
    hits = monitor.scan_profile(conn, profile, ads, now)
    assert [h.ad.ad_id for h in hits] == ["2"]


def test_should_run_respects_min_interval(conn, now):
    assert monitor.should_run(conn, "p", 180, now) is True
    monitor.mark_run(conn, "p", now)
    assert monitor.should_run(conn, "p", 180, now + timedelta(seconds=179)) is False
    assert monitor.should_run(conn, "p", 180, now + timedelta(seconds=180)) is True


def test_run_once_skips_recent_profile(conn, cfg, make_ad, now):
    calls = []

    def search(profile):
        calls.append(profile.name)
        return [make_ad("1")]

    monitor.run_once(cfg, conn, search, now=now)
    monitor.run_once(cfg, conn, search, now=now + timedelta(minutes=1))
    assert calls == ["iphone"]
    monitor.run_once(cfg, conn, search, now=now + timedelta(minutes=3))
    assert calls == ["iphone", "iphone"]


def test_run_once_notifies_on_hits(conn, cfg, make_ad, now):
    sent = []

    class FakeNotifier:
        def notify(self, hit):
            sent.append(hit)

    monitor.run_once(cfg, conn, lambda p: [make_ad("1")], notifier=FakeNotifier(), now=now)
    assert len(sent) == 1 and sent[0].kind == "new"
    monitor.run_once(cfg, conn, lambda p: [make_ad("1", price=10.0)], notifier=FakeNotifier(),
                     now=now + timedelta(minutes=5))
    assert [h.kind for h in sent] == ["new", "price_drop"]

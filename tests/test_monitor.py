from datetime import timedelta

from willhaben_dealbot import monitor
from willhaben_dealbot.monitor import compute_deal_score, is_alarm_relevant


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


def test_global_exclude_keywords_apply(conn, cfg, make_ad, now):
    cfg.default_exclude_keywords = ["bastler"]
    ads = [make_ad("1", "iPhone 14 Bastler-Projekt"), make_ad("2", "iPhone 14 ok")]
    hits = monitor.scan_profile(conn, cfg.profiles[0], ads, now, extra_exclude=cfg.default_exclude_keywords)
    assert [h.ad.ad_id for h in hits] == ["2"]


def test_exclude_matches_description(conn, cfg, make_ad, now):
    ad = make_ad("1", "iPhone 14")
    ad.description = "Ersatzteilspender, defekt"
    hits = monitor.scan_profile(conn, cfg.profiles[0], [ad], now,
                                extra_exclude=["defekt", "ersatzteil"])
    assert hits == []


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
    monitor.run_once(cfg, conn, search, now=now + timedelta(hours=2))
    assert calls == ["iphone", "iphone"]


def test_compute_deal_score():
    assert compute_deal_score(400.0, 1000.0) == 60.0
    assert compute_deal_score(1000.0, 1000.0) == 0.0
    assert compute_deal_score(None, 1000.0) is None
    assert compute_deal_score(400.0, None) is None
    assert compute_deal_score(400.0, 0.0) is None


def test_is_alarm_relevant():
    from willhaben_dealbot.api import Ad
    from willhaben_dealbot.monitor import Hit
    ad = Ad(ad_id="1", title="t", price=400.0, created=None, url="u")
    assert is_alarm_relevant(Hit(kind="price_drop", ad=ad, profile="p"), 35.0, sample_size=25) is True
    assert is_alarm_relevant(Hit(kind="new", ad=ad, profile="p", deal_score=40.0), 35.0, sample_size=25) is True
    assert is_alarm_relevant(Hit(kind="new", ad=ad, profile="p", deal_score=10.0), 35.0, sample_size=25) is False
    assert is_alarm_relevant(Hit(kind="new", ad=ad, profile="p", deal_score=None), 35.0, sample_size=25) is False
    # sample_size < 20: nie alarmieren, egal welcher Score
    assert is_alarm_relevant(Hit(kind="price_drop", ad=ad, profile="p"), 35.0, sample_size=2) is True  # Preissenkung alarmiert auch bei kleinem Sample
    assert is_alarm_relevant(Hit(kind="new", ad=ad, profile="p", deal_score=90.0), 0.0, sample_size=2) is False


def test_run_once_alerts_only_good_deals(conn, cfg, make_ad, now, seed_stats):
    seed_stats("iphone", 25, 1000.0)
    sent = []

    class FakeNotifier:
        def notify(self, hit):
            sent.append(hit)

    ads = [make_ad("1", price=1000.0), make_ad("2", price=1000.0), make_ad("3", price=400.0)]
    monitor.run_once(cfg, conn, lambda p: ads, notifier=FakeNotifier(), now=now)
    assert [h.ad.ad_id for h in sent] == ["3"]
    assert sent[0].deal_score == 60.0
    assert sent[0].median == 1000.0
    stat = monitor.db_module.get_price_stat(conn, "iphone")
    assert stat["median"] == 1000.0
    assert stat["sample_size"] >= 1  # Throttle: nicht jeder Scan schreibt


def test_run_once_price_drop_always_alerts(conn, cfg, make_ad, now, seed_stats):
    seed_stats("iphone", 25, 500.0)
    sent = []

    class FakeNotifier:
        def notify(self, hit):
            sent.append(hit)

    monitor.run_once(cfg, conn, lambda p: [make_ad("1", price=500.0)], notifier=FakeNotifier(), now=now)
    assert sent == []
    monitor.run_once(cfg, conn, lambda p: [make_ad("1", price=450.0)], notifier=FakeNotifier(),
                     now=now + timedelta(minutes=5))
    assert [h.kind for h in sent] == ["price_drop"]


def test_no_repeat_alarm_within_24h(conn, cfg, make_ad, now, seed_stats):
    seed_stats("iphone", 25, 500.0)
    sent = []

    class FakeNotifier:
        def notify(self, hit):
            sent.append(hit)

    monitor.run_once(cfg, conn, lambda p: [make_ad("1", price=500.0)], notifier=FakeNotifier(), now=now)
    monitor.run_once(cfg, conn, lambda p: [make_ad("1", price=450.0)], notifier=FakeNotifier(),
                     now=now + timedelta(hours=1))
    assert [h.kind for h in sent] == ["price_drop"]
    monitor.run_once(cfg, conn, lambda p: [make_ad("1", price=400.0)], notifier=FakeNotifier(),
                     now=now + timedelta(hours=2))
    assert len(sent) == 1
    monitor.run_once(cfg, conn, lambda p: [make_ad("1", price=350.0)], notifier=FakeNotifier(),
                     now=now + timedelta(hours=25))
    assert [h.kind for h in sent] == ["price_drop", "price_drop"]


def test_silent_failure_warns_after_2h_without_results(conn, cfg, make_ad, now, seed_stats):
    from datetime import timedelta

    from willhaben_dealbot import monitor
    seed_stats("iphone", 25, 500.0)
    monitor.scan_profile(conn, cfg.profiles[0], [make_ad("1", price=500.0)], now)
    monitor.refresh_price_stats(conn, "iphone", now)
    warnings = []
    monitor.run_once(cfg, conn, lambda p: [make_ad("1", price=500.0)], now=now, warnings=warnings)
    assert warnings == []
    monitor.run_once(cfg, conn, lambda p: [], now=now + timedelta(hours=1), warnings=warnings)
    assert warnings == []
    monitor.run_once(cfg, conn, lambda p: [], now=now + timedelta(hours=3), warnings=warnings)
    assert any("liefert seit" in w and "iphone" in w for w in warnings)


def test_silent_failure_not_triggered_without_median(conn, cfg, now):
    import datetime as dt
    monitor.run_once(cfg, conn, lambda p: [], now=now, warnings=[])
    warnings = []
    monitor.run_once(cfg, conn, lambda p: [], now=now + dt.timedelta(hours=5), warnings=warnings)
    assert not any("liefert seit" in w for w in warnings)


def test_alerts_capped_per_run(conn, cfg, make_ad, now, seed_stats):
    seed_stats("iphone", 25, 1000.0)
    sent = []

    class FakeNotifier:
        def notify(self, hit):
            sent.append(hit)

    # 8 Deals auf einmal, Schwelle 0 -> alle relevant, nur Top 5 nach Score gemeldet
    cfg.profiles[0].deal_threshold_percent = -100.0
    ads = [make_ad(str(i), price=100.0 + i) for i in range(8)]
    warnings = []
    monitor.run_once(cfg, conn, lambda p: ads, notifier=FakeNotifier(), now=now, warnings=warnings)
    assert len(sent) == monitor.MAX_ALERTS_PER_RUN
    assert any("nicht gemeldet" in w for w in warnings)
    scores = [h.deal_score for h in sent]
    assert scores == sorted(scores, reverse=True)


def test_between_profiles_jitter_hook(conn, cfg, make_ad, now):
    cfg.profiles.append(type(cfg.profiles[0])(name="rad", keywords="fahrrad"))
    sleeps = []
    monitor.run_once(cfg, conn, lambda p: [make_ad("1")], now=now,
                     between_profiles=lambda: sleeps.append(1))
    assert sleeps == [1]

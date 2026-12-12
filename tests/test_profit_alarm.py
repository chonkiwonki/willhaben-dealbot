"""Block 1: Netto-Gewinn-Alarm (EUR statt %), Toast-Titel, Ranking nach Netto."""

from datetime import datetime, timedelta, timezone

from willhaben_dealbot import db as db_module, monitor
from willhaben_dealbot.api import Ad
from willhaben_dealbot.config import Config, SearchProfile
from willhaben_dealbot.notify import deal_title

NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)


def _cfg(**kw):
    return Config(profiles=[SearchProfile(name="p1", keywords="iPhone 13",
                                          price_min=10, price_max=900,
                                          deal_threshold_percent=35.0)], **kw)


def _ad(i, price, title="iPhone 13"):
    return Ad(ad_id=str(i), title=title, price=price, created=NOW,
              url=f"https://www.willhaben.at/iad/{i}")


def test_expected_net_profit_formula():
    cfg = _cfg()  # Defaults: Rabatt 10 %, Fahrt 5 EUR
    assert monitor.expected_net_profit(400.0, 1000.0, cfg) == 1000 * 0.9 - 400 - 5  # 495
    assert monitor.expected_net_profit(None, 1000.0, cfg) is None
    assert monitor.expected_net_profit(400.0, None, cfg) is None


def test_net_profit_alarm_despite_low_score(conn, seed_stats, now):
    cfg = _cfg(min_expected_profit_eur=30.0)
    seed_stats("p1", 25, 1000.0)  # Median 1000, sample 25
    sent = []

    class N:
        def notify(self, hit):
            sent.append(hit)

    # 800 EUR: Score 20% < 35%, aber Netto = 900-800-5 = 95 >= 30 -> Alarm
    monitor.run_once(cfg, conn, lambda p: [_ad("1", 800.0)], notifier=N(), now=NOW)
    assert len(sent) == 1 and sent[0].expected_profit == 95.0


def test_no_alarm_when_net_below_min(conn, seed_stats, now):
    cfg = _cfg(min_expected_profit_eur=200.0)
    seed_stats("p1", 25, 1000.0)
    sent = []

    class N:
        def notify(self, hit):
            sent.append(hit)

    monitor.run_once(cfg, conn, lambda p: [_ad("1", 800.0)], notifier=N(), now=NOW)
    assert sent == []  # Netto 95 < 200, Score 20% < 35%


def test_ranking_by_net_profit_descending(conn, seed_stats, now):
    cfg = _cfg()
    cfg.profiles[0].deal_threshold_percent = 0.0
    cfg.min_expected_profit_eur = 0.0
    seed_stats("p1", 25, 1000.0)
    sent = []

    class N:
        def notify(self, hit):
            sent.append(hit)

    ads = [_ad("1", 900.0), _ad("2", 500.0), _ad("3", 700.0)]
    monitor.run_once(cfg, conn, lambda p: ads, notifier=N(), now=NOW)
    nets = [h.expected_profit for h in sent]
    assert nets == sorted(nets, reverse=True)
    assert sent[0].ad.ad_id == "2"  # groesster Netto zuerst


def test_deal_title_contains_net_profit():
    hit = monitor.Hit(kind="new", ad=_ad("1", 400.0), profile="p1", deal_score=60.0, expected_profit=495.0)
    title = deal_title(hit)
    assert "+495 EUR erw. Gewinn" in title

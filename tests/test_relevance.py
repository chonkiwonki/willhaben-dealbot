"""QA: Suchtreffer-Relevanz (Gratis, Zubehör, Kategorie, Keyword-im-Titel, Preisfenster)."""
from datetime import timedelta

from willhaben_dealbot import db as db_module, monitor
from willhaben_dealbot.api import _parse_ad


def _ad(ad_id, title, price, desc=""):
    return _parse_ad({"id": ad_id, "title": title, "price": price, "description": desc})


def test_zero_price_is_no_price():
    ad = _ad("1", "iPhone 13", 0)
    assert ad.price is None  # 0 EUR = gratis = kein Preis, kein Super-Deal
    assert monitor.compute_deal_score(ad.price, 500.0) is None


def test_verschenken_title_skipped(conn, cfg, now):
    cfg.profiles[0].keywords = "iPhone 13"
    cfg.default_exclude_keywords = ["zu verschenken"] + cfg.default_exclude_keywords
    ads = [_ad("1", "iPhone 13 zu verschenken", 0), _ad("2", "iPhone 13", 300.0)]
    hits = monitor.scan_profile(conn, cfg.profiles[0], ads, now, extra_exclude=cfg.default_exclude_keywords)
    assert [h.ad.ad_id for h in hits] == ["2"]


def test_huelle_in_title_caught_by_excludes(conn, cfg, now):
    cfg.profiles[0].keywords = "iPhone 13"
    cfg.default_exclude_keywords = ["huelle", "case"] + cfg.default_exclude_keywords
    ads = [_ad("1", "iPhone 13 Hülle Leder", 10.0), _ad("2", "iPhone 13", 300.0)]
    hits = monitor.scan_profile(conn, cfg.profiles[0], ads, now, extra_exclude=cfg.default_exclude_keywords)
    assert [h.ad.ad_id for h in hits] == ["2"]


def test_umlaut_matching_huelle_vs_huelle():
    assert monitor.matches_excludes("iPhone 13 Hülle", ["huelle"])
    assert monitor.matches_excludes("iPhone 13 HUELLE", ["hülle"])
    assert not monitor.matches_excludes("iPhone 13", ["huelle"])


def test_keyword_must_be_in_title(conn, cfg, now):
    cfg.profiles[0].keywords = "iPhone 13"
    ads = [_ad("1", "Zubehör Set", 20.0, desc="passend für iPhone 13, Hülle"),  # Keyword nur in Beschreibung
           _ad("2", "iPhone 13 128GB", 300.0)]
    hits = monitor.scan_profile(conn, cfg.profiles[0], ads, now)
    assert [h.ad.ad_id for h in hits] == ["2"]


def test_price_window_client_side(conn, cfg, now):
    cfg.profiles[0].keywords = "iPhone 13"
    cfg.profiles[0].price_min = 100.0
    cfg.profiles[0].price_max = 450.0
    ads = [_ad("1", "iPhone 13", 50.0), _ad("2", "iPhone 13", 999.0), _ad("3", "iPhone 13", 300.0)]
    log = []
    hits = monitor.scan_profile(conn, cfg.profiles[0], ads, now, filter_log=log)
    assert [h.ad.ad_id for h in hits] == ["3"]
    assert any("Preisfenster" in m for m in log)


def test_real_device_in_window_alerts(conn, cfg, make_ad, now, seed_stats):
    seed_stats("iphone", 25, 500.0)
    cfg.profiles[0].keywords = "iPhone 13"
    sent = []

    class N:
        def notify(self, hit):
            sent.append(hit)

    cfg.profiles[0].price_min = 100.0
    cfg.profiles[0].price_max = 450.0
    cfg.profiles[0].deal_threshold_percent = 30.0
    db_module.insert_ad(conn, make_ad("9", title="iPhone 13 teuer", price=700.0), "iphone", now)
    ads = [_ad("1", "iPhone 13 128GB", 300.0)]
    monitor.run_once(cfg, conn, lambda p: ads, notifier=N(), now=now)
    assert len(sent) == 1 and sent[0].deal_score == 40.0


def test_recompute_medians_ignores_zero_and_zubehoer(conn, make_ad, now):
    for i, price in enumerate([0.0, 250.0, 300.0, 350.0]):
        db_module.insert_ad(conn, make_ad(str(i), price=price), "iphone", now)
    db_module.insert_price_stat(conn, "iphone", 5.0, 5, now)  # verseuchter alter Median
    result = monitor.recompute_price_stats(conn, now)
    old, new = result["iphone"]
    assert old == 5.0 and new == 300.0  # 0 EUR zählt nicht


def test_category_path_in_search_url(profile):
    from willhaben_dealbot import api
    profile.category_path = "smartphones-handys-2722"
    profile.price_min = 100.0
    profile.price_max = 450.0
    captured = {}

    def fake_get_text(url, params=None, timeout=30):
        captured["url"] = url
        captured["params"] = params
        import json
        return '<script id="__NEXT_DATA__" type="application/json">' + json.dumps({"adsListAd": []}) + "</script>"

    orig = api.http_get_text
    orig_json = api.http_get_json
    api.http_get_text = fake_get_text
    api.http_get_json = lambda *a, **k: (_ for _ in ()).throw(api.ApiError("404"))
    try:
        api.search_ads_page(profile, page=1)
    finally:
        api.http_get_text = orig
        api.http_get_json = orig_json
    assert captured["url"].endswith("/marktplatz/smartphones-handys-2722")
    assert captured["params"]["price_from"] == 100.0
    assert captured["params"]["price_to"] == 450.0

"""Integrations-Smoke-Test: kompletter Monitoring-Durchlauf mit gemockten API-Antworten."""
from datetime import timedelta

import pytest

from willhaben_dealbot import db as db_module
from willhaben_dealbot import monitor
from willhaben_dealbot.api import ApiError, parse_search_response


def _payload(entries):
    return {"adsListAd": entries}


def _entry(ad_id, title, price, created="2025-01-10T11:30:00Z"):
    return {"id": ad_id, "title": title, "price": price, "created": created}


def test_smoke_full_cycle(conn, cfg, now, seed_stats):
    seed_stats("iphone", 25, 800.0)
    sent = []

    class FakeNotifier:
        def notify(self, hit):
            sent.append(hit)

    profile = cfg.profiles[0]

    responses = iter([
        _payload([_entry(1, "iPhone 14 top", 1000.0), _entry(2, "iPhone 14 ok", 650.0),
                  _entry(3, "iPhone 14 defekt", 50.0)]),          # 1. Lauf: neu + Ausschluss
        _payload([_entry(1, "iPhone 14 top", 1000.0), _entry(2, "iPhone 14 ok", 350.0)]),  # 2. Lauf: Preissenkung
        _payload([]),                                          # 3. Lauf: leere Antwort (gültiges Schema)
    ])

    def fake_search(p):
        return parse_search_response(next(responses))

    warnings = []
    r1 = monitor.run_once(cfg, conn, fake_search, notifier=FakeNotifier(), now=now, warnings=warnings)
    assert [h.ad.ad_id for h in r1["iphone"] if h.kind == "new"] == ["1", "2"]  # "defekt" ausgeschlossen
    # Score 18.75% < 35%, ABER erwarteter Netto = 800*0.9-650-5 = 65 EUR >= 30 -> Alarm via EUR-Regel
    assert [h.ad.ad_id for h in sent] == ["2"]
    assert sent[0].expected_profit == 65.0

    warnings.clear()
    r2 = monitor.run_once(cfg, conn, fake_search, notifier=FakeNotifier(), now=now + timedelta(minutes=5),
                           warnings=warnings)
    assert [h.kind for h in r2["iphone"]] == ["price_drop"]
    assert r2["iphone"][0].old_price == 650.0
    assert len(sent) == 1  # 24h-Cooldown: dieselbe Anzeige nicht erneut alarmiert

    warnings.clear()
    r3 = monitor.run_once(cfg, conn, fake_search, notifier=FakeNotifier(), now=now + timedelta(minutes=10),
                           warnings=warnings)
    assert r3["iphone"] == [] and warnings == []

    # 4. Lauf: kaputtes JSON-Schema -> Warnung + Profil pausiert
    def broken(p):
        raise ApiError("kein bekanntes Ergebnisfeld in der API-Antwort (Struktur geaendert?)")

    warnings.clear()
    r4 = monitor.run_once(cfg, conn, broken, notifier=FakeNotifier(), now=now + timedelta(minutes=15),
                           warnings=warnings)
    assert r4["iphone"] == []
    assert any("pausiert" in w for w in warnings)
    assert monitor.should_run(conn, "iphone", 180, now + timedelta(minutes=20)) is False
    assert monitor.should_run(conn, "iphone", 180, now + timedelta(minutes=45)) is True

    # DB konsistent: 2 echte + 25 geseedete Anzeigen, Events protokolliert
    assert len(db_module.list_ads(conn)) == 27
    events = conn.execute("SELECT kind FROM events WHERE ad_id NOT LIKE 'seed%' ORDER BY id").fetchall()
    kinds = [e["kind"] for e in events]
    assert kinds[:3] == ["new", "new", "price_drop"]
    # GONE_AFTER_HOURS=0: nicht mehr vorhandene Anzeigen werden sofort als 'gone' markiert
    assert all(k in ("new", "price_drop", "gone") for k in kinds)


def test_smoke_umlauts_and_special_chars(conn, cfg, now):
    from willhaben_dealbot.notify import deal_body, deal_title
    from willhaben_dealbot.monitor import Hit
    from willhaben_dealbot.api import Ad
    from willhaben_dealbot.notify import vienna_now
    ad = Ad(ad_id="9", title="Müsliriegel ☕ & <Co> 100% „neu“", price=12.5,
            created=vienna_now() - timedelta(minutes=7), url="https://www.willhaben.at/iad/9")
    hit = Hit(kind="new", ad=ad, profile="p", deal_score=33.0, median=18.0)
    title = deal_title(hit)
    body = deal_body(hit)
    assert "Müsliriegel ☕ & <Co>" in title
    assert "Müsliriegel" in body and "vor 7 Minuten" in body
    body.encode("utf-8")  # muss UTF-8-kodierbar sein

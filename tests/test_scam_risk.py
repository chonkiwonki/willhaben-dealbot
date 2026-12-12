"""Block 3: Scam-/Risiko-Warnung (0-3), Toast-ACHTUNG ab Stufe 2, kein False-Positive bei guten Deals."""

from datetime import datetime, timezone

from willhaben_dealbot import monitor
from willhaben_dealbot.api import Ad
from willhaben_dealbot.notify import deal_title

NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)


def _ad(price=300.0, desc="Top Zustand, siehe Fotos, gerne Abholung in Wien"):
    return Ad(ad_id="1", title="iPhone 13", price=price, created=NOW,
              url="https://www.willhaben.at/iad/1", description=desc)


def test_good_deal_no_risk():
    score, flags = monitor.risk_assessment(_ad(price=800.0), median=1000.0, sample_size=25)
    assert score == 0 and flags == []


def test_underpriced_flag():
    score, flags = monitor.risk_assessment(_ad(price=500.0), median=1000.0, sample_size=25)
    assert score == 1
    assert any("60%" in f for f in flags)


def test_underpriced_plus_redflag():
    ad = _ad(price=500.0, desc="Nur Versand, Vorkasse per Ueberweisung vor Versand moeglich")
    score, flags = monitor.risk_assessment(ad, median=1000.0, sample_size=25)
    assert score == 2
    assert any("Rotflagge" in f for f in flags)


def test_underpriced_plus_short_desc():
    ad = _ad(price=500.0, desc="Top!")
    score, flags = monitor.risk_assessment(ad, median=1000.0, sample_size=25)
    assert score == 2  # underpriced + kurz


def test_no_price_short_desc():
    ad = _ad(price=None, desc="Vb")
    score, flags = monitor.risk_assessment(ad, median=1000.0, sample_size=25)
    assert score == 1


def test_low_sample_no_risk():
    score, _ = monitor.risk_assessment(_ad(price=100.0, desc="x"), median=1000.0, sample_size=5)
    assert score == 0  # Median nicht belastbar


def test_disabled():
    score, flags = monitor.risk_assessment(_ad(price=100.0, desc="Vorkasse"), 1000.0, 25, enabled=False)
    assert score == 0 and flags == []


def test_toast_attention_at_risk2():
    hit = monitor.Hit(kind="new", ad=_ad(price=500.0, desc="Vorkasse"), profile="p",
                      deal_score=50.0, risk_score=2, risk_flags=["Preis <= 60% unter Median", "Rotflagge"])
    title = deal_title(hit)
    assert "ACHTUNG" in title and "Rotflagge" in title


def test_toast_no_attention_at_risk1():
    hit = monitor.Hit(kind="new", ad=_ad(price=500.0), profile="p", deal_score=50.0, risk_score=1,
                      risk_flags=["Preis <= 60% unter Median"])
    assert "ACHTUNG" not in deal_title(hit)

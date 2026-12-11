from datetime import datetime, timedelta, timezone

import pytest

from willhaben_dealbot.monitor import Hit
from willhaben_dealbot.notify import TelegramNotifier, build_message, format_price, minutes_since


def test_format_price():
    assert format_price(499.0) == "499,00 €"
    assert format_price(None) == "k. A."


def test_minutes_since():
    now = datetime(2025, 1, 10, 12, 0, tzinfo=timezone.utc)
    created = now - timedelta(minutes=42)
    assert minutes_since(created, now) == 42
    assert minutes_since(None, now) is None


def test_build_message_new_ad(make_ad):
    hit = Hit(kind="new", ad=make_ad("1", title="iPhone 14", price=499.0, minutes_ago=30), profile="iphone")
    text = build_message(hit)
    assert "Neue Anzeige" in text
    assert "iPhone 14" in text
    assert "499,00 €" in text
    assert "https://www.willhaben.at/iad/1" in text
    assert "vor 30 Minuten" in text


def test_build_message_price_drop(make_ad):
    hit = Hit(kind="price_drop", ad=make_ad("1", price=420.0, minutes_ago=200),
              profile="iphone", old_price=500.0)
    text = build_message(hit)
    assert "Preissenkung" in text
    assert "420,00 €" in text
    assert "500,00 €" in text
    assert "vor 200 Minuten" in text


def test_build_message_includes_deal_score_and_median(make_ad):
    hit = Hit(kind="new", ad=make_ad("1", price=400.0, minutes_ago=10),
              profile="iphone", deal_score=60.0, median=1000.0)
    text = build_message(hit)
    assert "Deal-Score" in text
    assert "60 %" in text
    assert "1.000,00 €" in text or "1000,00 €" in text


def test_build_message_escapes_html(make_ad):
    hit = Hit(kind="new", ad=make_ad("1", title="A <b> & Co"), profile="p")
    text = build_message(hit)
    assert "A &lt;b&gt; &amp; Co" in text


def test_notifier_posts_to_telegram(make_ad):
    sent = []

    def fake_post(url, payload):
        sent.append((url, payload))
        return {"ok": True}

    notifier = TelegramNotifier("123:ABC", "42", post_json=fake_post)
    hit = Hit(kind="new", ad=make_ad("1", title="iPhone 14"), profile="iphone")
    assert notifier.notify(hit) is True
    url, payload = sent[0]
    assert url == "https://api.telegram.org/bot123:ABC/sendMessage"
    assert payload["chat_id"] == "42"
    assert payload["parse_mode"] == "HTML"
    assert "iPhone 14" in payload["text"]


def test_notifier_requires_credentials():
    with pytest.raises(ValueError):
        TelegramNotifier("", "42")

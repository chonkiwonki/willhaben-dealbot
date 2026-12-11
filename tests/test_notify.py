import pytest

from willhaben_dealbot.monitor import Hit
from willhaben_dealbot.notify import (AcousticAlert, MultiNotifier, NtfyNotifier,
                                      _beep_wav_bytes, deal_body, deal_title,
                                      format_price, minutes_since)


def test_format_price():
    assert format_price(499.0) == "499,00 €"
    assert format_price(None) == "k. A."


def test_minutes_since():
    from datetime import datetime, timedelta, timezone
    now = datetime(2025, 1, 10, 12, 0, tzinfo=timezone.utc)
    created = now - timedelta(minutes=42)
    assert minutes_since(created, now) == 42
    assert minutes_since(None, now) is None


def test_deal_title_format(make_ad):
    hit = Hit(kind="new", ad=make_ad("1", title="iPhone 14", price=400.0), profile="p",
              deal_score=60.0)
    assert deal_title(hit) == "Deal: iPhone 14 400 EUR (-60%)"


def test_deal_body_has_no_raw_url_but_click_header(make_ad):
    hit = Hit(kind="price_drop", ad=make_ad("1", title="iPhone 14", price=420.0, minutes_ago=30),
              profile="p", old_price=500.0, deal_score=16.0, median=500.0)
    body = deal_body(hit)
    assert "Preissenkung" in body
    assert "iPhone 14" in body
    assert "420,00 €" in body and "500,00 €" in body
    assert "-16 %" in body
    assert "vor 30 Minuten" in body
    assert "https://" not in body  # URL nur noch als Click-Header, nicht als Text


def test_ntfy_posts_to_topic(make_ad):
    sent = []

    def fake_post(url, body, headers):
        sent.append((url, body, headers))
        return True

    notifier = NtfyNotifier("willhaben-dana-x7k2p", post=fake_post)
    hit = Hit(kind="new", ad=make_ad("1", title="iPhone 14", price=400.0), profile="p", deal_score=60.0)
    assert notifier.notify(hit) is True
    url, body, headers = sent[0]
    assert url == "https://ntfy.sh/willhaben-dana-x7k2p"
    assert headers["Title"] == "Deal: iPhone 14 400 EUR (-60%)"
    assert headers["Click"] == "https://www.willhaben.at/iad/1"
    assert "iPhone 14" in body and "https://www.willhaben.at/iad/1" in body


def test_ntfy_requires_topic():
    with pytest.raises(ValueError):
        NtfyNotifier("  ")


def test_ntfy_send_message():
    sent = []
    notifier = NtfyNotifier("topic-x", post=lambda u, b, h: sent.append((u, b, h)) or True)
    assert notifier.send_message("hallo", title="test") is True
    assert sent[0][0] == "https://ntfy.sh/topic-x"


def test_multi_notifier_sends_to_all(make_ad):
    calls = []

    class Fake:
        def notify(self, hit):
            calls.append(hit)
            return True

    hit = Hit(kind="new", ad=make_ad("1"), profile="p")
    notifier = MultiNotifier([Fake(), Fake(), None])
    assert notifier.notify(hit) is True
    assert len(calls) == 2


def test_toast_notifier_noop_off_windows():
    from willhaben_dealbot.notify import WindowsToastNotifier
    toast = WindowsToastNotifier(sound=False)
    if not toast._is_windows():
        assert toast.notify(None) is False


def test_toast_make_toast_supports_both_signatures():
    from willhaben_dealbot.notify import WindowsToastNotifier

    class NewStyle:
        def __init__(self, app_id, title, msg, duration="short", on_click=None):
            self.title = title

    class OldStyle:
        def __init__(self, app_id, notification=None, duration="short", on_click=None):
            self.notification = notification

    for cls in (NewStyle, OldStyle):
        toast = WindowsToastNotifier(sound=False)
        toast._Notification = cls
        toast._audio = None
        t = toast._make_toast("Deal: X 100 EUR (-50%)")
        assert getattr(t, "title", None) == "Deal: X 100 EUR (-50%)" or \
               getattr(t, "notification", None) == "Deal: X 100 EUR (-50%)"


def test_acoustic_alert_disabled_is_noop():
    alert = AcousticAlert(enabled=False, volume=80)
    alert.play()


def test_beep_wav_bytes_valid_header():
    data = _beep_wav_bytes(80)
    assert data[:4] == b"RIFF" and data[8:12] == b"WAVE"
    assert len(data) > 44

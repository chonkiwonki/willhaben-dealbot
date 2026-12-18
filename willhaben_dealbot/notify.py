from __future__ import annotations

import math
import struct
import urllib.error
import urllib.request
import webbrowser
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any, Protocol

from .config import bundled_file

try:
    from zoneinfo import ZoneInfo
    VIENNA: tzinfo = ZoneInfo("Europe/Vienna")
except Exception:
    VIENNA = timezone(timedelta(hours=1), name="CET")  # Fallback, falls tzdata fehlt
NTFY_BASE_URL = "https://ntfy.sh"
ICON_PATH = bundled_file("icon.ico")


def format_price(price: float | None) -> str:
    if price is None:
        return "k. A."
    return f"{price:.2f} €".replace(".", ",")


def vienna_now() -> datetime:
    return datetime.now(VIENNA)


def minutes_since(created: datetime | None, now: datetime | None = None) -> int | None:
    if created is None:
        return None
    now = now or vienna_now()
    if created.tzinfo is None:
        created = created.replace(tzinfo=VIENNA)
    delta = (now - created).total_seconds()
    return max(0, int(delta // 60))


def deal_title(hit) -> str:
    price = f"{hit.ad.price:.0f}" if hit.ad.price is not None else "kA"
    score = f"{hit.deal_score:.0f}" if hit.deal_score is not None else "0"
    net = getattr(hit, "expected_profit", None)
    net_txt = f", +{net:.0f} EUR erw. Gewinn" if net is not None else ""
    risk = getattr(hit, "risk_score", 0)
    risk_txt = f"  ACHTUNG: {', '.join(getattr(hit, 'risk_flags', []))}" if risk >= 2 else ""
    return f"Deal: {hit.ad.title} {price} EUR (-{score}%){net_txt}{risk_txt}"


def deal_body(hit) -> str:
    ad = hit.ad
    minutes = minutes_since(ad.created)
    age = f"vor {minutes} Minuten" if minutes is not None else "Einstellzeitpunkt unbekannt"
    score = f"-{hit.deal_score:.0f} % unter Median" if hit.deal_score is not None else "-"
    net = getattr(hit, "expected_profit", None)
    net_line = f"Erwarteter Netto-Gewinn: +{net:.2f} EUR\n" if net is not None else ""
    old = f" (vorher: {format_price(hit.old_price)})" if hit.kind == "price_drop" else ""
    kind = "Preissenkung" if hit.kind == "price_drop" else "Neue Anzeige"
    return (f"{kind}: {ad.title}\n"
            f"Preis: {format_price(ad.price)}{old}\n"
            f"Deal-Score: {score}\n"
            f"{net_line}"
            f"Eingestellt {age}")


def _post(url: str, body: str, headers: dict, timeout: int = 30) -> bool:
    request = urllib.request.Request(url, data=body.encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return 200 <= response.status < 300
    except urllib.error.URLError as exc:
        from .api import short_url
        raise RuntimeError(f"HTTP-POST fehlgeschlagen ({short_url(url)}): {exc}") from exc


class Notifier(Protocol):
    """Gemeinsames Interface aller Benachrichtigungskanaele (ntfy, Windows-Toast)."""

    def notify(self, hit) -> bool: ...

    def send_message(self, text: str) -> bool: ...


class NtfyNotifier:
    """Benachrichtigung über ntfy.sh (HTTP POST an https://ntfy.sh/{topic})."""

    def __init__(self, topic: str, post=None):
        topic = (topic or "").strip()
        if not topic:
            raise ValueError("ntfy-Topic fehlt (ntfy_topic in config.ini)")
        self.topic = topic
        self._post = post or _post

    def notify(self, hit) -> bool:
        url = f"{NTFY_BASE_URL}/{self.topic}"
        headers = {
            "Title": ("🔥 " if getattr(hit, "priority", "default") == "high" else "") + deal_title(hit),
            "Tags": "moneybag" if getattr(hit, "priority", "default") == "high" else "eyes",
            "Priority": "max" if getattr(hit, "priority", "default") == "high" else "high",
            "Click": hit.ad.url,
        }
        return self._post(url, deal_body(hit), headers)

    def send_message(self, text: str, title: str = "willhaben-dealbot") -> bool:
        return self._post(f"{NTFY_BASE_URL}/{self.topic}", text, {"Title": title})


class WindowsToastNotifier:
    """Native Windows-Toast via winotify; Klick öffnet die Anzeige im Browser."""

    def __init__(self, sound: bool = True):
        self.sound = sound
        self._Notification: Any = None
        self._audio: Any = None
        if self._is_windows():
            from winotify import Notification, audio
            self._Notification = Notification
            self._audio = audio

    def _make_toast(self, title: str, on_click=None, duration: str = "long"):
        import inspect
        params = inspect.signature(self._Notification.__init__).parameters
        kwargs = {"app_id": "willhaben-dealbot", "duration": duration}
        if "notification" in params:
            kwargs["notification"] = title
        else:
            kwargs["title"] = title
            kwargs["msg"] = ""
        if "on_click" in params and on_click is not None:
            kwargs["on_click"] = on_click
        toast = self._Notification(**kwargs)
        icon = str(ICON_PATH) if ICON_PATH.is_file() else None
        if icon and hasattr(toast, "set_icon"):
            toast.set_icon(icon)
        if self.sound and hasattr(toast, "set_audio") and self._audio is not None:
            sound = getattr(self._audio, "DefaultNotificationSound", None)
            if sound is not None:
                try:
                    toast.set_audio(sound, loop=False)
                except Exception:
                    pass
        if on_click is not None and "on_click" not in params and hasattr(toast, "on_click"):
            toast.on_click = on_click
        return toast

    @staticmethod
    def _is_windows() -> bool:
        import sys
        return sys.platform.startswith("win")

    def notify(self, hit) -> bool:
        if not self._is_windows() or self._Notification is None:
            return False
        toast = self._make_toast(deal_title(hit), on_click=lambda: webbrowser.open(hit.ad.url))
        toast.show()
        return True

    def send_message(self, text: str) -> bool:
        if not self._is_windows() or self._Notification is None:
            return False
        toast = self._make_toast(text, duration="short")
        toast.show()
        return True


class MultiNotifier:
    def __init__(self, notifiers: Sequence[Notifier | None]):
        self.notifiers: list[Notifier] = [n for n in notifiers if n is not None]

    def notify(self, hit) -> bool:
        results = []
        for notifier in self.notifiers:
            try:
                results.append(bool(notifier.notify(hit)))
            except Exception:
                results.append(False)
        return any(results)

    def send_message(self, text: str) -> bool:
        results = []
        for notifier in self.notifiers:
            if hasattr(notifier, "send_message"):
                try:
                    results.append(bool(notifier.send_message(text)))
                except Exception:
                    results.append(False)
        return any(results)


def _beep_wav_bytes(volume_percent: int, frequency: float = 880.0, duration: float = 0.25) -> bytes:
    rate = 22050
    n = int(rate * duration)
    amplitude = max(0.0, min(1.0, volume_percent / 100.0)) * 0.6
    frames = bytearray()
    for i in range(n):
        sample = amplitude * math.sin(2 * math.pi * frequency * i / rate)
        frames += struct.pack("<h", int(sample * 32767))
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF", 36 + len(frames), b"WAVE", b"fmt ", 16, 1, 1, rate, rate * 2, 2, 16, b"data", len(frames),
    )
    return header + bytes(frames)


class AcousticAlert:
    """Kurzer Signalton bei neuen Deals (auf Windows via winsound, sonst Terminal-Bell)."""

    def __init__(self, enabled: bool = True, volume: int = 80):
        self.enabled = enabled
        self.volume = max(0, min(100, int(volume)))

    def play(self) -> None:
        if not self.enabled:
            return
        import sys
        if sys.platform.startswith("win"):
            import winsound
            winsound.PlaySound("SystemNotification",
                               winsound.SND_ALIAS | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        else:
            print("\a", end="", flush=True)


def flash_window(hwnd) -> None:
    """Lässt das Fenster kurz aufblinken (Windows: FlashWindowEx, sonst no-op)."""
    import sys
    if not sys.platform.startswith("win") or not hwnd:
        return
    try:
        import ctypes
        import ctypes.wintypes
        user32 = ctypes.windll.user32
        FLASHW_ALL = 0x3
        FLASHW_TIMERNOFG = 0xC
        flash = ctypes.wintypes.FLASHWINFO()
        flash.cbSize = ctypes.sizeof(flash)
        flash.hwnd = ctypes.wintypes.HWND(hwnd)
        flash.dwFlags = FLASHW_ALL | FLASHW_TIMERNOFG
        flash.uCount = 5
        flash.dwTimeout = 150
        user32.FlashWindowEx(ctypes.byref(flash))
    except Exception:
        pass

from __future__ import annotations

import html
import json
import urllib.error
import urllib.request
from datetime import datetime, timezone

TELEGRAM_API_URL = "https://api.telegram.org/bot{token}/sendMessage"


def format_price(price: float | None) -> str:
    if price is None:
        return "k. A."
    return f"{price:.2f} €".replace(".", ",")


def minutes_since(created: datetime | None, now: datetime | None = None) -> int | None:
    if created is None:
        return None
    now = now or datetime.now(timezone.utc)
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    delta = (now - created).total_seconds()
    return max(0, int(delta // 60))


def build_message(hit) -> str:
    ad = hit.ad
    minutes = minutes_since(ad.created)
    age = f"vor {minutes} Minuten" if minutes is not None else "Einstellzeitpunkt unbekannt"
    safe_title = html.escape(ad.title)
    if hit.kind == "price_drop":
        lines = [
            "📉 <b>Preissenkung</b>",
            f"<b>{safe_title}</b>",
            f"💶 Neuer Preis: <b>{format_price(ad.price)}</b> (vorher: {format_price(hit.old_price)})",
            f"🔗 {html.escape(ad.url)}",
            f"⏱️ eingestellt {age}",
        ]
    else:
        lines = [
            "🆕 <b>Neue Anzeige</b>",
            f"<b>{safe_title}</b>",
            f"💰 Preis: <b>{format_price(ad.price)}</b>",
            f"🔗 {html.escape(ad.url)}",
            f"⏱️ eingestellt {age}",
        ]
    if hit.deal_score is not None and hit.median is not None:
        lines.append(f"🎯 Deal-Score: <b>{hit.deal_score:.0f} %</b> unter Median "
                     f"(Median: {format_price(hit.median)})")
    return "\n".join(lines)


def _post_json(url: str, payload: dict, timeout: int = 30) -> dict:
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Telegram-Versand fehlgeschlagen: {exc}") from exc


class TelegramNotifier:
    def __init__(self, token: str, chat_id: str, post_json=None):
        if not token or not chat_id:
            raise ValueError("Telegram-Bot-Token und Chat-ID fehlen in der config.ini")
        self.token = token
        self.chat_id = chat_id
        self._post_json = post_json or _post_json

    def send_message(self, text: str) -> bool:
        url = TELEGRAM_API_URL.format(token=self.token)
        payload = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": False,
        }
        result = self._post_json(url, payload)
        return bool(result.get("ok"))

    def notify(self, hit) -> bool:
        return self.send_message(build_message(hit))

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from . import db as db_module
from .api import Ad


@dataclass
class Hit:
    kind: str
    ad: Ad
    profile: str
    old_price: float | None = None


def matches_excludes(title: str, exclude_keywords: list[str]) -> bool:
    lowered = title.lower()
    return any(word and word in lowered for word in exclude_keywords)


def should_run(conn, profile_name: str, min_interval_seconds: int, now: datetime) -> bool:
    raw = db_module.get_state(conn, f"last_run:{profile_name}")
    if raw is None:
        return True
    try:
        last_run = datetime.fromisoformat(raw)
    except ValueError:
        return True
    return (now - last_run).total_seconds() >= min_interval_seconds


def mark_run(conn, profile_name: str, now: datetime) -> None:
    db_module.set_state(conn, f"last_run:{profile_name}", now.isoformat())


def scan_profile(conn, profile, ads: list[Ad], now: datetime) -> list[Hit]:
    hits: list[Hit] = []
    for ad in ads:
        if matches_excludes(ad.title, profile.exclude_keywords):
            continue
        existing = db_module.get_ad(conn, ad.ad_id)
        if existing is None:
            db_module.insert_ad(conn, ad, profile.name, now)
            db_module.record_event(conn, ad.ad_id, profile.name, "new", ad.price, None, now)
            hits.append(Hit(kind="new", ad=ad, profile=profile.name))
        else:
            db_module.touch_ad(conn, ad.ad_id, now)
            old_price = existing["price"]
            if ad.price is not None and old_price is not None and ad.price < old_price:
                db_module.update_price(conn, ad.ad_id, ad.price, now)
                db_module.record_event(conn, ad.ad_id, profile.name, "price_drop", ad.price, old_price, now)
                hits.append(Hit(kind="price_drop", ad=ad, profile=profile.name, old_price=old_price))
            elif ad.price is not None and old_price is None:
                db_module.update_price(conn, ad.ad_id, ad.price, now)
    return hits


def run_once(cfg, conn, search_fn, notifier=None, now: datetime | None = None) -> dict[str, list[Hit]]:
    now = now or db_module.utcnow()
    results: dict[str, list[Hit]] = {}
    for profile in cfg.profiles:
        if not should_run(conn, profile.name, cfg.min_interval_seconds, now):
            results[profile.name] = []
            continue
        ads = search_fn(profile)
        hits = scan_profile(conn, profile, ads, now)
        for hit in hits:
            if notifier is not None:
                notifier.notify(hit)
        mark_run(conn, profile.name, now)
        results[profile.name] = hits
    return results

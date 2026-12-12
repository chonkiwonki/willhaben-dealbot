from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from . import db as db_module
from .api import Ad, ApiError, search_ads_paged

ALERT_COOLDOWN_SECONDS = 24 * 3600
SILENT_FAILURE_SECONDS = 2 * 3600
PROFILE_PAUSE_SECONDS = 30 * 60
WARMUP_MAX_ADS = 300
MAX_ALERTS_PER_RUN = 5


@dataclass
class Hit:
    kind: str
    ad: Ad
    profile: str
    old_price: float | None = None
    deal_score: float | None = None
    median: float | None = None


_UMLAUT_MAP = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss", "Ä": "ae", "Ö": "oe", "Ü": "ue"})


def normalize_text(text: str) -> str:
    """case-insensitive + Umlaut-Normalisierung (hülle -> huelle), damit Ausschlusswörter sicher matchen."""
    return (text or "").lower().translate(_UMLAUT_MAP)


def effective_exclude_keywords(profile, cfg) -> list[str]:
    return list(cfg.default_exclude_keywords) + list(profile.exclude_keywords)


def matches_excludes(text: str, exclude_keywords: list[str]) -> bool:
    lowered = normalize_text(text)
    return any(word and normalize_text(word) in lowered for word in exclude_keywords)


def keyword_in_title(keywords: str, title: str) -> bool:
    """Titel-Relevanz: Keyword (Phrase oder alle Wörter) muss im TITEL vorkommen."""
    kw = normalize_text(keywords).strip()
    t = normalize_text(title)
    if not kw:
        return True
    if kw in t:
        return True
    return all(word in t for word in kw.split())


def in_price_range(price: float | None, price_min: float | None, price_max: float | None) -> bool:
    if price is None:
        return True  # Vb/gratis/kein Preis wird separat behandelt
    if price_min is not None and price < price_min:
        return False
    if price_max is not None and price > price_max:
        return False
    return True


def ad_text(ad: Ad) -> str:
    return f"{ad.title} {ad.description}"


def profile_offset_seconds(profile_name: str, interval_seconds: int) -> int:
    """Stabiler Staffel-Offset pro Profil (crc32), damit nicht alle Profile auf Offset 0 pollen."""
    import zlib
    if interval_seconds <= 0:
        return 0
    return zlib.crc32(profile_name.encode("utf-8")) % interval_seconds


def should_run(conn, profile_name: str, min_interval_seconds: int, now: datetime,
               offset_seconds: int = 0) -> bool:
    paused_raw = db_module.get_state(conn, f"paused:{profile_name}")
    if paused_raw:
        try:
            if now < datetime.fromisoformat(paused_raw):
                return False
        except ValueError:
            pass
    raw = db_module.get_state(conn, f"last_run:{profile_name}")
    if raw is None:
        return True
    try:
        last_run = datetime.fromisoformat(raw)
    except ValueError:
        return True
    return (now - last_run).total_seconds() >= min_interval_seconds + offset_seconds


def pause_profile(conn, profile_name: str, now: datetime,
                  pause_seconds: int = PROFILE_PAUSE_SECONDS) -> None:
    until = now + timedelta(seconds=pause_seconds)
    db_module.set_state(conn, f"paused:{profile_name}", until.isoformat())


def mark_run(conn, profile_name: str, now: datetime) -> None:
    db_module.set_state(conn, f"last_run:{profile_name}", now.isoformat())


def compute_deal_score(price: float | None, median: float | None) -> float | None:
    if price is None or median is None or median <= 0:
        return None
    return (median - price) / median * 100.0


MEDIAN_WINDOW = 300  # Median ueber die neuesten N Anzeigen (marktnaeher, schneller bei grosser DB)


def refresh_price_stats(conn, profile_name: str, now: datetime,
                        bundesland: str = "", paylivery_mode: str = "egal") -> tuple[float | None, int]:
    pay = True if paylivery_mode == "mit" else (False if paylivery_mode == "ohne" else None)
    prices = db_module.profile_prices(conn, profile_name, limit=MEDIAN_WINDOW,
                                      bundesland=bundesland, paylivery=pay)
    median = statistics.median(prices) if prices else None
    db_module.insert_price_stat(conn, profile_name, median, len(prices), now)
    return median, len(prices)


def is_alarm_relevant(hit: Hit, threshold_percent: float) -> bool:
    if hit.kind == "price_drop":
        return True
    return hit.deal_score is not None and hit.deal_score >= threshold_percent


def alert_cooled_down(conn, ad_id: str, now: datetime,
                     cooldown_seconds: int = ALERT_COOLDOWN_SECONDS) -> bool:
    row = db_module.get_ad(conn, ad_id)
    if row is None or not row["last_alert"]:
        return True
    try:
        last_alert = datetime.fromisoformat(row["last_alert"])
    except ValueError:
        return True
    return (now - last_alert).total_seconds() >= cooldown_seconds


def scan_profile(conn, profile, ads: list[Ad], now: datetime,
                 extra_exclude: list[str] | None = None,
                 filter_log: list | None = None) -> list[Hit]:
    excludes = list(profile.exclude_keywords) + list(extra_exclude or [])
    hits: list[Hit] = []
    skipped_price = 0
    for ad in ads:
        if matches_excludes(ad_text(ad), excludes):
            continue
        if not keyword_in_title(profile.keywords, ad.title):
            continue  # Zubehör etc.: Keyword nur in Beschreibung reicht nicht
        if not in_price_range(ad.price, profile.price_min, profile.price_max):
            skipped_price += 1
            continue  # serverseitiger Preisfilter nicht wirksam -> strikt clientseitig
        existing = db_module.get_ad(conn, ad.ad_id)
        if existing is None:
            db_module.insert_ad(conn, ad, profile.name, now, commit=False)
            db_module.record_event(conn, ad.ad_id, profile.name, "new", ad.price, None, now, commit=False)
            hits.append(Hit(kind="new", ad=ad, profile=profile.name))
        else:
            db_module.touch_ad(conn, ad.ad_id, now, commit=False)
            old_price = existing["price"]
            if ad.price is not None and old_price is not None and ad.price < old_price:
                db_module.update_price(conn, ad.ad_id, ad.price, now, commit=False)
                db_module.record_event(conn, ad.ad_id, profile.name, "price_drop", ad.price, old_price, now, commit=False)
                hits.append(Hit(kind="price_drop", ad=ad, profile=profile.name, old_price=old_price))
            elif ad.price is not None and old_price is None:
                db_module.update_price(conn, ad.ad_id, ad.price, now, commit=False)
    conn.commit()  # ein Commit pro Scan statt pro Anzeige
    if skipped_price and filter_log is not None:
        filter_log.append(f"Profil {profile.name}: {skipped_price} Anzeigen clientseitig wegen Preisfenster verworfen (Serverfilter unwirksam)")
    return hits


def _last_nonempty(conn, profile_name: str) -> datetime | None:
    raw = db_module.get_state(conn, f"last_nonempty:{profile_name}")
    if raw is None:
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def check_silent_failure(conn, profile_name: str, result_count: int, now: datetime,
                         silent_seconds: int = SILENT_FAILURE_SECONDS) -> str | None:
    if result_count > 0:
        db_module.set_state(conn, f"last_nonempty:{profile_name}", now.isoformat())
        return None
    stat = db_module.get_price_stat(conn, profile_name)
    if stat is None or stat["median"] is None:
        return None
    last = _last_nonempty(conn, profile_name)
    if last is None:
        db_module.set_state(conn, f"last_nonempty:{profile_name}", now.isoformat())
        return None
    if (now - last).total_seconds() >= silent_seconds:
        return f"Profil {profile_name} liefert seit ueber 2h keine Daten - API pruefen"
    return None


def needs_warmup(conn, profile_name: str) -> bool:
    return db_module.get_price_stat(conn, profile_name) is None


def warmup_profile(conn, profile, now: datetime, paged_fn, progress_cb=None,
                   max_ads: int = WARMUP_MAX_ADS) -> tuple[float | None, list[Ad]]:
    def cb(done, total):
        if progress_cb is not None:
            progress_cb(profile.name, done, total)
    ads = paged_fn(profile, cb, max_ads)
    if not ads:
        raise ApiError(f"Warm-up lieferte 0 Anzeigen für Profil {profile.name}")
    prices = [a.price for a in ads if a.price is not None]
    median = statistics.median(prices) if prices else None
    db_module.insert_price_stat(conn, profile.name, median, len(prices), now)
    db_module.set_state(conn, f"warmup_done:{profile.name}", now.isoformat())
    return median, ads


def calibration_hint(real_deals: int, total_feedback: int) -> str:
    """Hinweis zur Schwellen-Kalibrierung anhand der Feedback-Quote (nur Anzeige)."""
    if total_feedback < 4:
        return "noch zu wenig Feedback"
    quote = real_deals / total_feedback
    if quote < 0.25:
        return "⚠️ Schwelle senken - du bekommst evtl. zu wenig echte Deals"
    if quote > 0.75:
        return "⚠️ Schwelle anheben - du verpasst wohl Deals"
    return "✅ Schwelle passt"


def recompute_price_stats(conn, now: datetime) -> dict[str, tuple[float | None, float | None]]:
    """Median je Profil aus gültigen Anzeigen (price IS NOT NULL, > 0) neu berechnen.
    Rückgabe: profil -> (alter Median, neuer Median)."""
    result = {}
    profiles = [r["profile"] for r in conn.execute("SELECT DISTINCT profile FROM ads").fetchall()]
    for name in profiles:
        old = db_module.get_price_stat(conn, name)
        old_median = old["median"] if old else None
        prices = db_module.profile_prices(conn, name)
        prices = [p for p in prices if p is not None and p > 0]
        median = statistics.median(prices) if prices else None
        db_module.insert_price_stat(conn, name, median, len(prices), now)
        result[name] = (old_median, median)
    return result


def maybe_cleanup(conn, now: datetime, interval_seconds: int = 7 * 24 * 3600) -> None:
    """Weekly-Job: events/ads älter als 90 Tage löschen."""
    raw = db_module.get_state(conn, "last_cleanup")
    if raw:
        try:
            if (now - datetime.fromisoformat(raw)).total_seconds() < interval_seconds:
                return
        except ValueError:
            pass
    db_module.cleanup_old_data(conn, now)
    db_module.set_state(conn, "last_cleanup", now.isoformat())


def apply_filters(ads: list[Ad], profile, cfg) -> list[Ad]:
    """Globale Filter (Bundesland/PayLivery) + Profil-Bundesland auf Scan-Ebene.
    Greift direkt nach dem Parsing, VOR Median-Berechnung und Alert-Entscheidung."""
    bl = (getattr(cfg, "filter_bundesland", "") or "").strip().lower()
    if bl == "alle":
        bl = ""
    pbl = (profile.bundesland or "").strip().lower()
    mode = (getattr(cfg, "filter_paylivery", "egal") or "egal").strip().lower()
    out = []
    for ad in ads:
        ad_bl = (getattr(ad, "bundesland", "") or "").strip().lower()
        if bl and ad_bl != bl:
            continue
        if pbl and ad_bl != pbl:  # Schnittmenge: globaler UND Profil-Filter
            continue
        paylivery = bool(getattr(ad, "paylivery", False))
        if mode == "mit" and not paylivery:
            continue
        if mode == "ohne" and paylivery:
            continue
        out.append(ad)
    return out


def run_once(cfg, conn, search_fn, notifier=None, now: datetime | None = None,
             between_profiles=None, warnings: list | None = None,
             progress_cb=None, paged_search_fn=None) -> dict[str, list[Hit]]:
    now = now or db_module.utcnow()
    results: dict[str, list[Hit]] = {}
    warmups = 0
    first = True
    for profile in list(cfg.profiles):  # Snapshot: Profil-Löschung zur Laufzeit ist sicher
        if not getattr(profile, "enabled", True):
            results[profile.name] = []
            continue
        if between_profiles is not None and not first:
            between_profiles()
        first = False
        offset = profile_offset_seconds(profile.name, cfg.min_interval_seconds)
        if not should_run(conn, profile.name, cfg.min_interval_seconds, now, offset):
            results[profile.name] = []
            continue
        try:
            ads = None
            if needs_warmup(conn, profile.name):
                raw_paged = paged_search_fn or (lambda p, cb, m: [a for pg in [search_fn(p)] for a in pg])
                paged = lambda p, cb, m: apply_filters(raw_paged(p, cb, m), p, cfg)
                if progress_cb is not None:
                    progress_cb(profile.name, 0, WARMUP_MAX_ADS)
                _median, ads = warmup_profile(conn, profile, now, paged, progress_cb)
                warmups += 1
                if warnings is not None:
                    warnings.append(f"Profil {profile.name}: Warm-up abgeschlossen ({len(ads)} Anzeigen)")
            if ads is None:
                ads = apply_filters(search_fn(profile), profile, cfg)
        except Exception as exc:
            msg = f"Profil {profile.name}: Abfrage fehlgeschlagen ({exc}) - pausiert fuer 30 Min"
            if warnings is not None:
                warnings.append(msg)
            pause_profile(conn, profile.name, now)
            results[profile.name] = []
            continue
        warning = check_silent_failure(conn, profile.name, len(ads), now)
        if warning and warnings is not None:
            warnings.append(warning)
        hits = scan_profile(conn, profile, ads, now, extra_exclude=cfg.default_exclude_keywords,
                            filter_log=warnings)
        median, _sample_size = refresh_price_stats(
            conn, profile.name, now,
            bundesland=getattr(cfg, "filter_bundesland", ""),
            paylivery_mode=getattr(cfg, "filter_paylivery", "egal"))
        for hit in hits:
            hit.median = median
            hit.deal_score = compute_deal_score(hit.ad.price, median)
        results[profile.name] = hits
        relevant = [h for h in hits
                    if is_alarm_relevant(h, profile.deal_threshold_percent)
                    and alert_cooled_down(conn, h.ad.ad_id, now)]
        relevant.sort(key=lambda h: h.deal_score if h.deal_score is not None else 0, reverse=True)
        for hit in relevant[:MAX_ALERTS_PER_RUN]:
            if notifier is not None:
                notifier.notify(hit)
            db_module.set_last_alert(conn, hit.ad.ad_id, now)
        suppressed = len(relevant) - min(len(relevant), MAX_ALERTS_PER_RUN)
        if suppressed > 0 and warnings is not None:
            warnings.append(f"Profil {profile.name}: {suppressed} weitere Deals dieser Runde nicht gemeldet (Limit {MAX_ALERTS_PER_RUN})")
        mark_run(conn, profile.name, now)
    maybe_cleanup(conn, now)
    if warmups and notifier is not None:
        with_stats = sum(1 for p in cfg.profiles if db_module.get_price_stat(conn, p.name) is not None)
        total_ads = conn.execute("SELECT COUNT(*) AS n FROM ads").fetchone()["n"]
        summary = (f"{len(cfg.profiles)} Profile überwacht, {with_stats} Median-Preise bereit, "
                   f"{total_ads} Anzeigen im Blick - los geht's!")
        try:
            notifier.send_message("✅ " + summary)
        except Exception:
            pass
        if warnings is not None:
            warnings.append("✅ " + summary)
    return results

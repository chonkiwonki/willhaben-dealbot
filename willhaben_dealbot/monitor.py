from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from . import db as db_module
from .api import Ad, ApiError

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
    sample_size: int = 0
    expected_profit: float | None = None  # erwarteter Netto-Gewinn in EUR (Block 1)
    risk_score: int = 0
    risk_flags: list = field(default_factory=list)
    priority: str = "default"  # "high" bei Score >= high_priority_score_percent + PayLivery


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
    """Titel-Relevanz: Alternativen per Komma/Semikolon (ODER), je Alternative Phrase
    oder alle Wörter. Z. B. 'PlayStation 5, PS5' matcht 'PS5 Slim' UND 'PlayStation 5'."""
    t = normalize_text(title)
    for alt in normalize_text(keywords).replace(";", ",").split(","):
        alt = alt.strip()
        if not alt:
            continue
        if alt in t:
            return True
        if all(word in t for word in alt.split()):
            return True
    return False if keywords.strip() else True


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


def note_error_today(conn, now: datetime) -> None:
    """Fehlerzaehler fuer Health-Anzeige (heute)."""
    day = now.date().isoformat()
    if db_module.get_state(conn, "errors_today_date") != day:
        db_module.set_state(conn, "errors_today_date", day)
        db_module.set_state(conn, "errors_today", "0")
    n = int(db_module.get_state(conn, "errors_today") or "0") + 1
    db_module.set_state(conn, "errors_today", str(n))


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
    last = db_module.get_price_stat(conn, profile_name)
    # Throttle: nur 1x pro Stunde oder bei Median-Aenderung schreiben (spart tausende Zeilen/Monat)
    if last is None or (now - datetime.fromisoformat(last["updated_at"])).total_seconds() >= 3600 \
            or last["median"] != median:
        db_module.insert_price_stat(conn, profile_name, median, len(prices), now)
    return median, len(prices)


MIN_SAMPLE_FOR_SCORE = 8  # Median aus <20 Anzeigen ist nicht belastbar -> Score "n/a", kein Deal-Alarm


def is_alarm_relevant(hit: Hit, threshold_percent: float, sample_size: int = MIN_SAMPLE_FOR_SCORE) -> bool:
    if hit.kind in ("price_drop", "watchlist"):
        return True  # eigener Preis-Alarm / Preissenkung, unabhaengig vom Score-Sample
    if sample_size < MIN_SAMPLE_FOR_SCORE:
        return False  # zu wenig Daten fuer belastbaren Score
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
    skipped_price = skipped_keyword = skipped_exclude = 0
    # ein Batch-SELECT statt ein Lookup pro Anzeige (bei 100 Anzeigen/Seite spuerbar)
    ids = [a.ad_id for a in ads]
    existing_map = {}
    if ids:
        placeholders = ",".join("?" * len(ids))
        for row in conn.execute(f"SELECT * FROM ads WHERE ad_id IN ({placeholders})", ids).fetchall():
            existing_map[row["ad_id"]] = row
    for ad in ads:
        if matches_excludes(ad_text(ad), excludes):
            skipped_exclude += 1
            continue
        if not keyword_in_title(profile.keywords, ad.title):
            skipped_keyword += 1
            continue  # Zubehör etc.: Keyword nur in Beschreibung reicht nicht
        if not in_price_range(ad.price, profile.price_min, profile.price_max):
            skipped_price += 1
            continue  # serverseitiger Preisfilter nicht wirksam -> strikt clientseitig
        existing = existing_map.get(ad.ad_id)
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
        # Watchlist: eigener Preis-Alarm unabhaengig vom Median-Score
        wl = db_module.watch_check(conn, ad.ad_id, ad.price)
        if wl is not None:
            db_module.watch_mark_alerted(conn, ad.ad_id)
            hits.append(Hit(kind="watchlist", ad=ad, profile=profile.name))
    conn.commit()  # ein Commit pro Scan statt pro Anzeige
    if filter_log is not None and (skipped_price or skipped_keyword or skipped_exclude):
        filter_log.append(
            f"Profil {profile.name}: von {len(ads)} geparsten Anzeigen verworfen: "
            f"{skipped_price} Preisfenster, {skipped_keyword} Titel-Match, {skipped_exclude} Ausschlusswoerter")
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


def median_trend(conn, profile_name: str, now: datetime) -> tuple[float | None, float | None]:
    """(Median letzte 7 Tage, Median letzte 30 Tage) aus price_stats-History."""
    import statistics
    def _median(days):
        # taeglich aggregiert (Ø pro Tag), sonst verzerren tausende Scan-Punkte das Ergebnis
        rows = conn.execute(
            "SELECT AVG(median) AS m FROM price_stats WHERE profile = ? AND median IS NOT NULL"
            " AND updated_at >= datetime('now', ?) GROUP BY substr(updated_at, 1, 10)",
            (profile_name, f"-{days} days")).fetchall()
        vals = [r["m"] for r in rows]
        return statistics.median(vals) if vals else None
    return _median(7), _median(30)


def buy_probability(conn, profile_name: str, now: datetime) -> float | None:
    """Kaufwahrscheinlichkeit 0-1 aus Feedback der letzten 30 Tage (echter_deal+gekauft/gesamt).
    None = noch nicht genug Feedback -> GUI zeigt '-' statt einesfantastischen 50%-Defaults."""
    since = now - timedelta(days=30)
    stats = db_module.feedback_stats_since(conn, profile_name, since)
    total = sum(stats.values())
    if total < 4:
        return None
    real = stats.get("echter_deal", 0) + stats.get("gekauft", 0)
    return real / total


def calibration_hint(real_deals: int, total_feedback: int, threshold: float = 35.0) -> str:
    """Hinweis zur Schwellen-Kalibrierung anhand der Feedback-Quote (nur Anzeige)."""
    if total_feedback < 4:
        return "noch zu wenig Feedback"
    quote = real_deals / total_feedback
    if quote < 0.25:
        return f"⚠️ Schwelle {threshold:.0f}% evtl. senken auf {max(5, threshold - 10):.0f}% - zu wenig echte Deals"
    if quote > 0.75:
        return f"⚠️ Schwelle {threshold:.0f}% evtl. anheben auf {min(90, threshold + 10):.0f}% - du verpasst Deals"
    return f"✅ Schwelle {threshold:.0f}% passt"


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


SCAM_REDFLAGS = ["vorkasse", "ueberweisung vor", "paypal freunde", "western union",
                 "nur versand", " nicht abholbar", " shipping only"]


def risk_assessment(ad, median, sample_size, enabled=True) -> tuple[int, list]:
    """Risikobewertung 0-3. +1 stark unter Median (<=60 %), +1 Zahlungs-/Versand-Rotflagge
    bei Unterpreisigkeit, +1 Vb/kein Preis oder stark unter Median bei sehr kurzer Beschreibung."""
    if not enabled:
        return 0, []
    flags = []
    score = 0
    price = ad.price
    underpriced = (price is not None and median is not None and median > 0
                  and sample_size >= MIN_SAMPLE_FOR_SCORE and price <= 0.6 * median)
    if underpriced:
        score += 1
        flags.append(f"Preis {price:.0f} EUR <= 60% unter Median ({median:.0f} EUR)")
    title_norm = normalize_text(ad.title or "")
    if any(k in title_norm for k in ("onlinesperre", "simlock", "netzgesperrt", "icloud-gesperrt")):
        score += 1
        flags.append("Onlinesperre/Simlock im Titel")
    desc = normalize_text(ad.description or "")
    if underpriced and any(f in desc for f in SCAM_REDFLAGS):
        score += 1
        flags.append("Zahlungs-/Versand-Rotflagge in Beschreibung")
    if median is not None and median > 0 and sample_size >= MIN_SAMPLE_FOR_SCORE:
        if (price is None or underpriced) and len((ad.description or "").strip()) < 40:
            score += 1
            flags.append("Kein Preis/stark unter Median + sehr kurze Beschreibung")
    return min(score, 3), flags


def expected_net_profit(price: float | None, median: float | None, cfg) -> float | None:
    """erwarteter_verkaufspreis = median * (1 - Rabatt/100);
    netto = erwarteter_verkaufspreis - kaufpreis - fahrtpauschale."""
    if price is None or median is None or median <= 0:
        return None
    disc = getattr(cfg, "resale_negotiation_discount_percent", 10.0) / 100.0
    travel = getattr(cfg, "travel_flat_cost_eur", 5.0)
    return median * (1.0 - disc) - price - travel


GONE_AFTER_SECONDS = 120  # erst 'weg' nach 2 Scan-Intervallen (2x60s) nicht gesehen -> keine False-Positives (Seite 2+)


def detect_gone_ads(conn, profile, current_ads: list[Ad], now: datetime,
                    gone_after_seconds: int = GONE_AFTER_SECONDS,
                    head_fn=None, page_fn=None) -> list:
    """Anzeigen, die frueher gesehen, jetzt aber nicht mehr in den Ergebnissen sind,
    bekommen einmalig ein 'gone'-Event (nicht mehr verfügbar)."""
    current_ids = {a.ad_id for a in current_ads}
    cutoff = (now - timedelta(seconds=gone_after_seconds)).isoformat()
    rows = conn.execute(
        "SELECT ad_id, COALESCE(url, '') AS url, title FROM ads WHERE profile = ? AND last_seen < ?",
        (profile.name, cutoff)).fetchall()
    gone_ids = []
    for r in rows:
        if r["ad_id"] in current_ids:
            continue
        # individuelle Link-Pruefung: nur 404/410 gilt als wirklich weg; 200 = lebt noch,
        # None (Netzwerkfehler) = sicherheitshalber drinlassen
        if r["url"]:
            if head_fn is None:
                from .api import http_head_status as head_fn
            if page_fn is None:
                from .api import http_get_text as page_fn
            from .db import ad_url as _ad_url
            url = _ad_url(r["ad_id"], r["title"], r["url"])
            status = head_fn(url)
            if status in (404, 410):
                pass  # eindeutig weg
            elif status == 200 and page_fn is not None:
                # Seite existiert noch: Inhalt pruefen auf verkauft/reserviert/nicht verfügbar
                try:
                    text = page_fn(url) or ""
                except Exception:
                    text = ""
                low = text.lower()
                if any(m in low for m in ("nicht mehr verfügbar", "nicht mehr verfuegbar",
                                           "bereits verkauft", "reserviert", "verkauft")):
                    pass  # als weg werten
                else:
                    continue  # Seite lebt und zeigt keinen Verkaufs-/Reserviert-Hinweis
            else:
                continue  # None = Netzwerkfehler -> drinlassen
        if db_module.record_gone_once(conn, r["ad_id"], profile.name, now):
            gone_ids.append(r["ad_id"])
    return gone_ids


def run_once(cfg, conn, search_fn, notifier=None, now: datetime | None = None,
             between_profiles=None, warnings: list | None = None,
             progress_cb=None, paged_search_fn=None,
             gone_ids: list | None = None) -> dict[str, list[Hit]]:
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

                def paged(p, cb, m, _raw=raw_paged):
                    raw = _raw(p, cb, m)
                    out = apply_filters(raw, p, cfg)
                    if warnings is not None and len(out) < len(raw):
                        warnings.append(f"Profil {p.name}: Global-Filter hat {len(raw) - len(out)}/{len(raw)} "
                                        f"Warm-up-Anzeigen verworfen (Bundesland/PayLivery)")
                    return out
                if progress_cb is not None:
                    progress_cb(profile.name, 0, WARMUP_MAX_ADS)
                _median, ads = warmup_profile(conn, profile, now, paged, progress_cb)
                warmups += 1
                if warnings is not None:
                    warnings.append(f"🌡️ [{profile.name}] Warm-up fertig: {len(ads)} Anzeigen übernommen (Median bildet sich)")
            if ads is None:
                raw_ads = search_fn(profile)
                ads = apply_filters(raw_ads, profile, cfg)
                dropped = len(raw_ads) - len(ads)
                if warnings is not None and dropped:
                    warnings.append(f"🔍 [{profile.name}] Global-Filter (Bundesland/PayLivery) verwirft {dropped}/{len(raw_ads)} Anzeigen")
        except Exception as exc:
            msg = f"⛔ [{profile.name}] Abfrage fehlgeschlagen ({exc}) – pausiere 30 Min."
            if warnings is not None:
                warnings.append(msg)
            note_error_today(conn, now)
            pause_profile(conn, profile.name, now)
            results[profile.name] = []
            continue
        warning = check_silent_failure(conn, profile.name, len(ads), now)
        if warning and warnings is not None:
            warnings.append(warning)
        hits = scan_profile(conn, profile, ads, now, extra_exclude=cfg.default_exclude_keywords,
                            filter_log=warnings)
        median, sample_size = refresh_price_stats(
            conn, profile.name, now,
            bundesland=getattr(cfg, "filter_bundesland", ""),
            paylivery_mode=getattr(cfg, "filter_paylivery", "egal"))
        for hit in hits:
            hit.median = median
            hit.sample_size = sample_size
            hit.deal_score = compute_deal_score(hit.ad.price, median) if sample_size >= MIN_SAMPLE_FOR_SCORE else None
            hit.expected_profit = expected_net_profit(hit.ad.price, median, cfg) if sample_size >= MIN_SAMPLE_FOR_SCORE else None
            if (hit.deal_score is not None and hit.deal_score >= cfg.high_priority_score_percent
                    and getattr(hit.ad, "paylivery", False)):
                hit.priority = "high"
            hit.risk_score, hit.risk_flags = risk_assessment(
                hit.ad, median, sample_size, getattr(cfg, "scam_check_enabled", True))
        results[profile.name] = hits
        if warnings is not None and ads and sample_size < MIN_SAMPLE_FOR_SCORE:
            warnings.append(f"⚠️ [{profile.name}] nur {sample_size} passende Anzeigen (min. {MIN_SAMPLE_FOR_SCORE} nötig) – Score vorübergehend nicht berechenbar")
        min_profit = getattr(cfg, "min_expected_profit_eur", 30.0)
        relevant = [h for h in hits
                    if alert_cooled_down(conn, h.ad.ad_id, now)
                    and (is_alarm_relevant(h, profile.deal_threshold_percent, sample_size)
                         or (h.expected_profit is not None and h.expected_profit >= min_profit))]
        relevant.sort(key=lambda h: h.expected_profit if h.expected_profit is not None
                      else (h.deal_score or 0), reverse=True)  # Ranking nach erwartetem Netto (EUR)
        for hit in relevant[:MAX_ALERTS_PER_RUN]:
            if notifier is not None:
                notifier.notify(hit)
            db_module.set_last_alert(conn, hit.ad.ad_id, now)
        suppressed = len(relevant) - min(len(relevant), MAX_ALERTS_PER_RUN)
        if suppressed > 0 and warnings is not None:
            warnings.append(f"Profil {profile.name}: {suppressed} weitere Deals dieser Runde nicht gemeldet (Limit {MAX_ALERTS_PER_RUN})")
        gone = detect_gone_ads(conn, profile, ads, now)
        if gone and gone_ids is not None:
            gone_ids.extend(gone)
        mark_run(conn, profile.name, now)
    db_module.set_state(conn, "last_scan_ok", now.isoformat())
    db_module.set_state(conn, "errors_today_date", now.date().isoformat())
    maybe_cleanup(conn, now)
    if warmups and notifier is not None:
        enabled = [p for p in cfg.profiles if getattr(p, "enabled", True)]
        with_stats = sum(1 for p in enabled if db_module.get_price_stat(conn, p.name) is not None)
        total_ads = conn.execute("SELECT COUNT(*) AS n FROM ads").fetchone()["n"]
        summary = (f"{len(enabled)}/{len(cfg.profiles)} Profile aktiv, {with_stats} Median-Preise bereit, "
                   f"{total_ads} Anzeigen im Blick - los geht's!")
        try:
            notifier.send_message("✅ " + summary)
        except Exception:
            pass
        if warnings is not None:
            warnings.append("✅ " + summary)
    return results

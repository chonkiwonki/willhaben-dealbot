"""Block 1+2: globale Bundesland-/PayLivery-Filter auf Scan-Ebene (vor Median/Alert),
Profil-enabled-System (Seeding deaktiviert, alte Configs = aktiv, Scan nur fuer aktiv)."""

import os
from datetime import datetime, timezone

from willhaben_dealbot import db as db_module, monitor
from willhaben_dealbot.api import Ad
from willhaben_dealbot.config import Config, SearchProfile, load_config, save_config, seed_config_from_example

NOW = datetime(2026, 12, 12, tzinfo=timezone.utc)


def _ad(ad_id, price=300.0, bundesland="Wien", paylivery=False, title="iPhone 13"):
    return Ad(ad_id=ad_id, title=title, price=price, created=NOW,
              url=f"https://www.willhaben.at/iad/{ad_id}", bundesland=bundesland,
              paylivery=paylivery)


def _cfg(**kw):
    return Config(profiles=[SearchProfile(name="p1", keywords="iPhone 13",
                                          price_min=10, price_max=500)], **kw)


def _conn(tmp_path):
    return db_module.connect(str(tmp_path / "t.db"))


# ---------- Block 1: Filter ----------

def test_filter_bundesland_wien_only(tmp_path):
    cfg = _cfg(filter_bundesland="Wien")
    ads = [_ad("1", bundesland="Wien"), _ad("2", bundesland="Steiermark")]
    out = monitor.apply_filters(ads, cfg.profiles[0], cfg)
    assert [a.ad_id for a in out] == ["1"]


def test_filter_paylivery_modes(tmp_path):
    cfg = _cfg()
    ads = [_ad("1", paylivery=True), _ad("2", paylivery=False)]
    cfg.filter_paylivery = "mit"
    assert [a.ad_id for a in monitor.apply_filters(ads, cfg.profiles[0], cfg)] == ["1"]
    cfg.filter_paylivery = "ohne"
    assert [a.ad_id for a in monitor.apply_filters(ads, cfg.profiles[0], cfg)] == ["2"]
    cfg.filter_paylivery = "egal"
    assert len(monitor.apply_filters(ads, cfg.profiles[0], cfg)) == 2


def test_filter_intersection_with_profile_bundesland(tmp_path):
    profile = SearchProfile(name="p1", keywords="iPhone 13", bundesland="Wien")
    cfg = Config(profiles=[profile], filter_bundesland="Alle")
    ads = [_ad("1", bundesland="Wien"), _ad("2", bundesland="Tirol")]
    assert [a.ad_id for a in monitor.apply_filters(ads, profile, cfg)] == ["1"]
    # globale "Tirol" + Profil "Wien" -> Schnittmenge leer
    cfg.filter_bundesland = "Tirol"
    assert monitor.apply_filters(ads, profile, cfg) == []


def test_filtered_ad_never_reaches_median_or_alert(tmp_path):
    conn = _conn(tmp_path)
    cfg = _cfg(filter_paylivery="mit")
    # Wien-Deal ohne Paylivery (300 EUR) und Paylivery-Deal (400 EUR): nur der Paylivery-Deal zaehlt
    ads = [_ad("1", price=300.0, paylivery=False), _ad("2", price=400.0, paylivery=True)]
    results = monitor.run_once(cfg, conn, lambda p: ads, now=NOW)
    stat = db_module.get_price_stat(conn, "p1")
    assert stat["median"] == 400.0  # Median nur aus gefilterten Daten
    hit_ids = [h.ad.ad_id for h in results["p1"]]
    assert "1" not in hit_ids  # gefilterte Anzeige nicht in DB/Alerts
    assert db_module.get_ad(conn, "1") is None


def test_filter_change_live_without_restart(tmp_path):
    conn = _conn(tmp_path)
    cfg = _cfg()
    ads = [_ad("1", bundesland="Wien"), _ad("2", bundesland="Tirol")]
    monitor.run_once(cfg, conn, lambda p: ads, now=NOW)
    assert db_module.get_ad(conn, "2") is not None
    cfg.filter_bundesland = "Wien"  # Laufzeit-Aenderung, naechster Zyklus uebernimmt sie
    results = monitor.run_once(cfg, conn, lambda p: ads, now=NOW)
    assert results["p1"] == [] or all(h.ad.bundesland == "Wien" for h in results["p1"])


# ---------- Block 2: enabled-System ----------

def test_seed_creates_8_disabled_profiles(tmp_path):
    target = tmp_path / "config.ini"
    cfg = seed_config_from_example(target)
    assert target.is_file()
    assert len(cfg.profiles) == 8
    assert all(not p.enabled for p in cfg.profiles)
    reloaded = load_config(target)
    assert all(not p.enabled for p in reloaded.profiles)


def test_old_config_without_enabled_defaults_to_active(tmp_path):
    path = tmp_path / "config.ini"
    path.write_text("[DEFAULT]\nmin_interval_seconds = 60\n\n[search:p1]\nkeywords = iPhone 13\n",
                    encoding="utf-8")
    cfg = load_config(path)
    assert cfg.profiles[0].enabled is True
    save_config(cfg, path)  # Feld wird explizit ergaenzt
    assert "enabled" in path.read_text(encoding="utf-8")


def test_run_once_scans_only_enabled_profiles(tmp_path):
    conn = _conn(tmp_path)
    cfg = Config(profiles=[SearchProfile(name="on", keywords="iPhone 13", enabled=True),
                           SearchProfile(name="off", keywords="iPhone 13", enabled=False)])
    scanned = []
    monitor.run_once(cfg, conn, lambda p: scanned.append(p.name) or [_ad("1")], now=NOW)
    assert scanned == ["on"]
    assert db_module.get_ad(conn, "1") is not None
    assert db_module.get_state(conn, "last_run:off") is None


def test_new_profile_default_enabled(tmp_path):
    p = SearchProfile(name="neu", keywords="x")
    assert p.enabled is True
    cfg = _cfg()
    path = tmp_path / "c.ini"
    save_config(cfg, path)
    assert load_config(path).profiles[0].enabled is True


# ---------- Block 3 Audits ----------

def test_filter_change_after_warmup_no_double_warmup(tmp_path):
    conn = _conn(tmp_path)
    cfg = _cfg()
    warmup_calls = []
    ads = [_ad("1", bundesland="Wien", price=300.0), _ad("2", bundesland="Tirol", price=500.0)]

    def paged(p, cb, m):
        warmup_calls.append(p.name)
        return ads

    monitor.run_once(cfg, conn, lambda p: ads, now=NOW, paged_search_fn=paged)
    assert warmup_calls == ["p1"]  # genau ein Warm-up
    assert db_module.get_price_stat(conn, "p1")["median"] == 400.0
    cfg.filter_bundesland = "Wien"  # Filterwechsel danach
    from datetime import timedelta
    monitor.run_once(cfg, conn, lambda p: ads, now=NOW + timedelta(seconds=120), paged_search_fn=paged)
    assert warmup_calls == ["p1"]  # kein Doppel-Warm-up
    stat = db_module.get_price_stat(conn, "p1")
    assert stat["median"] == 300.0  # Median beim naechsten Scan mit gefilterten Daten aktualisiert


def test_toggle_during_scan_no_phantom_alerts(tmp_path):
    conn = _conn(tmp_path)
    p_on = SearchProfile(name="on", keywords="iPhone 13", enabled=True)
    p_off = SearchProfile(name="off", keywords="iPhone 13", enabled=True)
    cfg = Config(profiles=[p_on, p_off])
    seen = []

    def search(p):
        seen.append(p.name)
        if p.name == "off":
            p_off.enabled = False  # Toggle mitten im Scan
        return [_ad("1")]

    results = monitor.run_once(cfg, conn, search, now=NOW)
    assert "on" in seen
    assert results["off"] == [] or all(h.profile == "on" for h in results.get("off", []))

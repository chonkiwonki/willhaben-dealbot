from __future__ import annotations

import configparser
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path


def program_dir() -> Path:
    """Programmordner: neben der exe (gefroren) bzw. Repo-Root (normal)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


PROGRAM_DIR = program_dir()


def resolve_data_dir(base: Path | None = None) -> Path:
    """Schreibbares data/-Verzeichnis: neben der exe, sonst %LOCALAPPDATA%\\WillhabenDealbot\\data.
    Gibt (Pfad, fallback_benutzt) zurück; wirft nie, sondern faellt mit klarer Kennung zurueck."""
    base = base or PROGRAM_DIR
    candidates = [base / "data"]
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        candidates.append(Path(local_app) / "WillhabenDealbot" / "data")
    for candidate in candidates:
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            probe = candidate / ".write_test"
            with open(probe, "w", encoding="utf-8") as fh:
                fh.write("ok")
            probe.unlink()
            return candidate
        except OSError:
            continue
    raise RuntimeError(
        f"Kein beschreibbares Datenverzeichnis gefunden (z. B. Programm unter C:\\Programme?). "
        f"Versucht: {[str(c) for c in candidates]}")


def bundled_file(name: str) -> Path:
    """Datei aus dem PyInstaller-Bundle (_MEIPASS) oder aus dem Programmordner."""
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)  # nur im PyInstaller-Bundle gesetzt
        if meipass:
            candidate = Path(meipass) / name
            if candidate.is_file():
                return candidate
    return PROGRAM_DIR / name


DEFAULT_DEAL_THRESHOLD_PERCENT = 35.0
BUILTIN_EXCLUDE_KEYWORDS = ["defekt", "ersatzteil", "tausch", "bastler", "zu verschenken",
                            "huelle", "huelse", "case", "cover", "panzerglas", "displayschutz",
                            "schutzglas", "bumper", "skin", "aufkleber", "etui",
                            "reserviert", "verkauft", "nicht mehr verfügbar", "nicht mehr verfuegbar"]


BUNDESLAENDER = ["Alle", "Burgenland", "Kärnten", "Niederösterreich", "Oberösterreich",
                 "Salzburg", "Steiermark", "Tirol", "Vorarlberg", "Wien"]
PAYLIVERY_MODES = ["egal", "mit", "ohne"]


@dataclass
class SearchProfile:
    name: str
    keywords: str
    enabled: bool = True
    category_id: str = ""
    category_path: str = ""  # z. B. "smartphones-handys-2722" - Kategorie als URL-Pfad (serverseitiger Filter)
    price_min: float | None = None
    price_max: float | None = None
    exclude_keywords: list[str] = field(default_factory=list)
    bundesland: str = ""
    deal_threshold_percent: float = DEFAULT_DEAL_THRESHOLD_PERCENT


@dataclass
class Config:
    ntfy_topic: str = ""
    notify_enabled: bool = False
    filter_bundesland: str = ""
    filter_paylivery: str = "egal"
    resale_negotiation_discount_percent: float = 10.0
    travel_flat_cost_eur: float = 5.0
    min_expected_profit_eur: float = 30.0
    high_priority_score_percent: float = 40.0  # ab diesem Score + PayLivery = hohe Alarm-Prioritaet
    scam_check_enabled: bool = True
    sound_enabled: bool = True
    sound_volume: int = 80
    min_interval_seconds: int = 60
    db_path: str = "data/dealbot.db"
    default_exclude_keywords: list[str] = field(default_factory=lambda: list(BUILTIN_EXCLUDE_KEYWORDS))
    profiles: list[SearchProfile] = field(default_factory=list)


def _parse_bool(raw: str, default: bool) -> bool:
    raw = (raw or "").strip().lower()
    if raw in ("1", "true", "ja", "yes", "on"):
        return True
    if raw in ("0", "false", "nein", "no", "off"):
        return False
    return default


EXAMPLE_CONFIG = bundled_file("config.example.ini")


def validate_config(cfg: Config) -> list[str]:
    """Klartext-Warnungen zu ungültigen/ungünstigen Config-Werten (nie hart fehlschlagen)."""
    problems = []
    for p in cfg.profiles:
        if p.price_min is not None and p.price_max is not None and p.price_min > p.price_max:
            problems.append(f"Profil {p.name}: price_min ({p.price_min}) > price_max ({p.price_max})")
        if p.category_path and not __import__("re").match(r"^[a-z0-9-]+-\d+$", p.category_path):
            problems.append(f"Profil {p.name}: category_path '{p.category_path}' sieht ungueltig aus (erwartet z. B. 'smartphones-handys-2722')")
        if not p.keywords.strip():
            problems.append(f"Profil {p.name}: leerer Suchbegriff")
        if p.deal_threshold_percent <= 0:
            problems.append(f"Profil {p.name}: deal_threshold_percent <= 0 -> jeder Treffer alarmiert")
    if cfg.min_interval_seconds < 30:
        problems.append(f"min_interval_seconds = {cfg.min_interval_seconds} < 30s ist sehr aggressiv (Rate-Limit-Risiko)")
    return problems


# Bekannte Keyword-Erweiterungen fuer bestehende Configs (alte Fassungen matchten zu wenig)
KEYWORD_UPGRADES = {
    "PlayStation 5": "PlayStation 5, PS5, PS 5",
    "Nintendo Switch OLED, Steam Deck": "Nintendo Switch OLED, Switch OLED, Steam Deck, Nintendo Switch",
}


def _upgrade_keywords(kw: str) -> str:
    return KEYWORD_UPGRADES.get(kw.strip(), kw)


def load_example_profiles(path: str | Path | None = None) -> list[SearchProfile]:
    return load_config(path or bundled_file("config.example.ini")).profiles


def seed_config_from_example(target: str | Path) -> Config:
    """Erststart ohne config.ini: config.ini aus der eingebetteten Beispiel-Datei erzeugen.
    Alle Fertigprofile landen deaktiviert (enabled=0) - der Nutzer schaltet im Suchprofile-Tab frei."""
    cfg = Config(profiles=load_example_profiles())
    for profile in cfg.profiles:
        profile.enabled = False
    save_config(cfg, target)
    return cfg


def _parse_optional_float(raw: str) -> float | None:
    raw = (raw or "").strip().replace(",", ".")
    if not raw:
        return None
    return float(raw)


def _parse_keyword_list(raw: str) -> list[str]:
    return [part.strip().lower() for part in (raw or "").split(",") if part.strip()]


def load_config(path: str | Path) -> Config:
    """Ladt config.ini. Bei fehlender/defekter Datei: Fallback auf config.ini.bak,
    dann config.example.ini, sonst Default-Config - App startet immer."""
    path = Path(path)
    candidates = [path]
    bak = path.with_suffix(path.suffix + ".bak") if path.suffix else path.with_name(path.name + ".bak")
    if bak.exists():
        candidates.append(bak)
    example = path.parent / "config.example.ini"
    if example.exists():
        candidates.append(example)
    last_exc = None
    for cand in candidates:
        if not cand.exists():
            continue
        try:
            return _load_config_file(cand)
        except Exception as exc:  # defekte INI etc.
            last_exc = exc
    import logging
    logging.getLogger("willhaben_dealbot").warning(
        "config.ini unleserlich (%s) - Fallback auf Defaults/Example", last_exc)
    return Config()


def _load_config_file(path: str | Path) -> Config:
    # Keyword-Upgrade fuer bestehende Configs
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(
            f"config.ini nicht gefunden: {path} "
            "(bitte config.ini.example nach config.ini kopieren und ausfüllen)"
        )
    parser = configparser.ConfigParser()
    parser.read(path, encoding="utf-8")

    cfg = Config()
    defaults = parser.defaults()
    cfg.ntfy_topic = defaults.get("ntfy_topic", "").strip()
    cfg.notify_enabled = _parse_bool(defaults.get("notify_enabled", ""), False)
    cfg.filter_bundesland = defaults.get("filter_bundesland", "").strip()
    pay_mode = defaults.get("filter_paylivery", "egal").strip().lower()
    cfg.filter_paylivery = pay_mode if pay_mode in PAYLIVERY_MODES else "egal"
    cfg.resale_negotiation_discount_percent = _parse_optional_float(
        defaults.get("resale_negotiation_discount_percent", "")) or 10.0
    cfg.travel_flat_cost_eur = _parse_optional_float(
        defaults.get("travel_flat_cost_eur", "")) or 5.0
    cfg.min_expected_profit_eur = _parse_optional_float(
        defaults.get("min_expected_profit_eur", "")) or 30.0
    cfg.scam_check_enabled = _parse_bool(defaults.get("scam_check_enabled", ""), True)
    cfg.sound_enabled = _parse_bool(defaults.get("sound_enabled", ""), True)
    try:
        cfg.sound_volume = int((defaults.get("sound_volume", "") or "80").strip() or 80)
    except ValueError:
        cfg.sound_volume = 80
    cfg.min_interval_seconds = int(defaults.get("min_interval_seconds", "60").strip() or 60)
    cfg.db_path = defaults.get("db_path", "data/dealbot.db").strip() or "data/dealbot.db"
    raw_excludes = defaults.get("default_exclude_keywords", "").strip()
    if raw_excludes:
        cfg.default_exclude_keywords = _parse_keyword_list(raw_excludes)

    for section in parser.sections():
        if not section.lower().startswith("search:"):
            continue
        opts = parser[section]
        name = section.split(":", 1)[1].strip()
        profile = SearchProfile(
            name=name,
            keywords=_upgrade_keywords(opts.get("keywords", "").strip()),
            category_id=opts.get("category_id", "").strip(),
            category_path=opts.get("category_path", "").strip(),
            price_min=_parse_optional_float(opts.get("price_min", "")),
            price_max=_parse_optional_float(opts.get("price_max", "")),
            exclude_keywords=_parse_keyword_list(opts.get("exclude_keywords", "")),
            bundesland=opts.get("bundesland", "").strip(),
            enabled=_parse_bool(opts.get("enabled", ""), True),  # fehlendes Feld = aktiv (alte configs)
            deal_threshold_percent=float(
                (opts.get("deal_threshold_percent", "") or "").strip().replace(",", ".")
                or DEFAULT_DEAL_THRESHOLD_PERCENT
            ),
        )
        if profile.keywords:
            cfg.profiles.append(profile)
    return cfg


def save_config(cfg: Config, path: str | Path) -> None:
    import shutil
    path = Path(path)
    if path.exists():
        shutil.copy2(path, path.with_suffix(path.suffix + ".bak"))  # Snapshot vor jedem Speichern
    parser = configparser.ConfigParser()
    parser["DEFAULT"] = {
        "ntfy_topic": cfg.ntfy_topic,
        "notify_enabled": "ja" if cfg.notify_enabled else "nein",
        "filter_bundesland": cfg.filter_bundesland,
        "filter_paylivery": cfg.filter_paylivery,
        "resale_negotiation_discount_percent": str(cfg.resale_negotiation_discount_percent),
        "travel_flat_cost_eur": str(cfg.travel_flat_cost_eur),
        "min_expected_profit_eur": str(cfg.min_expected_profit_eur),
        "scam_check_enabled": "ja" if cfg.scam_check_enabled else "nein",
        "sound_enabled": "ja" if cfg.sound_enabled else "nein",
        "sound_volume": str(cfg.sound_volume),
        "min_interval_seconds": str(cfg.min_interval_seconds),
        "db_path": cfg.db_path,
        "default_exclude_keywords": ", ".join(cfg.default_exclude_keywords),
    }
    for profile in cfg.profiles:
        parser[f"search:{profile.name}"] = {
            "keywords": profile.keywords,
            "category_id": profile.category_id,
            "category_path": profile.category_path,
            "price_min": "" if profile.price_min is None else str(profile.price_min),
            "price_max": "" if profile.price_max is None else str(profile.price_max),
            "exclude_keywords": ", ".join(profile.exclude_keywords),
            "bundesland": profile.bundesland,
            "enabled": "ja" if profile.enabled else "nein",
            "deal_threshold_percent": str(profile.deal_threshold_percent),
        }
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("; willhaben-dealbot Konfiguration (zuletzt gespeichert durch die GUI)\n")
        parser.write(fh)

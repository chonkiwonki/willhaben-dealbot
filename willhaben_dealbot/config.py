from __future__ import annotations

import configparser
import os
from dataclasses import dataclass, field
from pathlib import Path


DEFAULT_DEAL_THRESHOLD_PERCENT = 35.0
BUILTIN_EXCLUDE_KEYWORDS = ["defekt", "ersatzteil", "tausch", "bastler"]


@dataclass
class SearchProfile:
    name: str
    keywords: str
    category_id: str = ""
    price_min: float | None = None
    price_max: float | None = None
    exclude_keywords: list[str] = field(default_factory=list)
    bundesland: str = ""
    deal_threshold_percent: float = DEFAULT_DEAL_THRESHOLD_PERCENT


@dataclass
class Config:
    telegram_token: str = ""
    telegram_chat_id: str = ""
    min_interval_seconds: int = 180
    db_path: str = "dealbot.db"
    default_exclude_keywords: list[str] = field(default_factory=lambda: list(BUILTIN_EXCLUDE_KEYWORDS))
    profiles: list[SearchProfile] = field(default_factory=list)


def _parse_optional_float(raw: str) -> float | None:
    raw = (raw or "").strip().replace(",", ".")
    if not raw:
        return None
    return float(raw)


def _parse_keyword_list(raw: str) -> list[str]:
    return [part.strip().lower() for part in (raw or "").split(",") if part.strip()]


def load_config(path: str | Path) -> Config:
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
    cfg.telegram_token = (
        os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        or defaults.get("telegram_bot_token", "").strip()
    )
    cfg.telegram_chat_id = (
        os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        or defaults.get("telegram_chat_id", "").strip()
    )
    cfg.min_interval_seconds = int(defaults.get("min_interval_seconds", "180").strip() or 180)
    cfg.db_path = defaults.get("db_path", "dealbot.db").strip() or "dealbot.db"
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
            keywords=opts.get("keywords", "").strip(),
            category_id=opts.get("category_id", "").strip(),
            price_min=_parse_optional_float(opts.get("price_min", "")),
            price_max=_parse_optional_float(opts.get("price_max", "")),
            exclude_keywords=_parse_keyword_list(opts.get("exclude_keywords", "")),
            bundesland=opts.get("bundesland", "").strip(),
            deal_threshold_percent=float(
                (opts.get("deal_threshold_percent", "") or "").strip().replace(",", ".")
                or DEFAULT_DEAL_THRESHOLD_PERCENT
            ),
        )
        if profile.keywords:
            cfg.profiles.append(profile)
    return cfg


def save_config(cfg: Config, path: str | Path) -> None:
    parser = configparser.ConfigParser()
    parser["DEFAULT"] = {
        "telegram_bot_token": cfg.telegram_token,
        "telegram_chat_id": cfg.telegram_chat_id,
        "min_interval_seconds": str(cfg.min_interval_seconds),
        "db_path": cfg.db_path,
        "default_exclude_keywords": ", ".join(cfg.default_exclude_keywords),
    }
    for profile in cfg.profiles:
        parser[f"search:{profile.name}"] = {
            "keywords": profile.keywords,
            "category_id": profile.category_id,
            "price_min": "" if profile.price_min is None else str(profile.price_min),
            "price_max": "" if profile.price_max is None else str(profile.price_max),
            "exclude_keywords": ", ".join(profile.exclude_keywords),
            "bundesland": profile.bundesland,
            "deal_threshold_percent": str(profile.deal_threshold_percent),
        }
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("; willhaben-dealbot Konfiguration (zuletzt gespeichert durch die GUI)\n")
        parser.write(fh)

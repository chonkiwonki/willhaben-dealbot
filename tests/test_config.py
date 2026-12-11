import pytest

from willhaben_dealbot.config import load_config

INI = """
[DEFAULT]
telegram_bot_token = 111:TOKEN
telegram_chat_id = 987654
min_interval_seconds = 200
db_path = meine.db
default_exclude_keywords = defekt, ersatzteil, tausch, bastler

[search:iphone]
keywords = iphone 14
category_id = 225
price_min = 100,5
price_max = 800
exclude_keywords = defekt, Gesperrt , tauschen
bundesland = Wien
deal_threshold_percent = 20

[search:rad]
keywords = fahrrad
price_min =
price_max =

[andere-section]
keywords = wird ignoriert
"""


def test_load_config_parses_defaults_and_profiles(tmp_path):
    path = tmp_path / "config.ini"
    path.write_text(INI, encoding="utf-8")
    cfg = load_config(path)
    assert cfg.telegram_token == "111:TOKEN"
    assert cfg.telegram_chat_id == "987654"
    assert cfg.min_interval_seconds == 200
    assert cfg.db_path == "meine.db"
    assert [p.name for p in cfg.profiles] == ["iphone", "rad"]

    iphone = cfg.profiles[0]
    assert iphone.keywords == "iphone 14"
    assert iphone.category_id == "225"
    assert iphone.price_min == 100.5
    assert iphone.price_max == 800.0
    assert iphone.exclude_keywords == ["defekt", "gesperrt", "tauschen"]
    assert iphone.bundesland == "Wien"
    assert iphone.deal_threshold_percent == 20.0
    assert cfg.default_exclude_keywords == ["defekt", "ersatzteil", "tausch", "bastler"]

    rad = cfg.profiles[1]
    assert rad.price_min is None
    assert rad.price_max is None
    assert rad.exclude_keywords == []
    assert rad.deal_threshold_percent == 35.0


def test_missing_file_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_config(tmp_path / "fehlt.ini")


def test_save_config_roundtrip(tmp_path):
    from willhaben_dealbot.config import save_config, Config, SearchProfile
    path = tmp_path / "config.ini"
    path.write_text(INI, encoding="utf-8")
    cfg = load_config(path)
    cfg.profiles.append(SearchProfile(name="neu", keywords="skitouren", price_min=100.0,
                                      price_max=500.0, exclude_keywords=["defekt"],
                                      bundesland="tirol", deal_threshold_percent=25.0))
    save_config(cfg, path)
    reloaded = load_config(path)
    assert reloaded.telegram_token == "111:TOKEN"
    assert reloaded.default_exclude_keywords == ["defekt", "ersatzteil", "tausch", "bastler"]
    names = [p.name for p in reloaded.profiles]
    assert names == ["iphone", "rad", "neu"]
    neu = reloaded.profiles[2]
    assert neu.keywords == "skitouren"
    assert neu.price_min == 100.0 and neu.price_max == 500.0
    assert neu.exclude_keywords == ["defekt"]
    assert neu.bundesland == "tirol"
    assert neu.deal_threshold_percent == 25.0


def test_env_vars_override_telegram_credentials(tmp_path, monkeypatch):
    path = tmp_path / "config.ini"
    path.write_text("[DEFAULT]\ntelegram_bot_token = datei-token\ntelegram_chat_id = 111\n"
                    "[search:x]\nkeywords = rad\n", encoding="utf-8")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "env-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "222")
    cfg = load_config(path)
    assert cfg.telegram_token == "env-token"
    assert cfg.telegram_chat_id == "222"


def test_profile_without_keywords_is_skipped(tmp_path):
    path = tmp_path / "config.ini"
    path.write_text("[DEFAULT]\n\n[search:leer]\nkeywords =\n", encoding="utf-8")
    cfg = load_config(path)
    assert cfg.profiles == []
    assert cfg.min_interval_seconds == 180
    assert cfg.default_exclude_keywords == ["defekt", "ersatzteil", "tausch", "bastler"]

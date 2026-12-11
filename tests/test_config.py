import pytest

from willhaben_dealbot.config import load_config

INI = """
[DEFAULT]
telegram_bot_token = 111:TOKEN
telegram_chat_id = 987654
min_interval_seconds = 200
db_path = meine.db

[search:iphone]
keywords = iphone 14
category_id = 225
price_min = 100,5
price_max = 800
exclude_keywords = defekt, Gesperrt , tauschen
bundesland = Wien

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

    rad = cfg.profiles[1]
    assert rad.price_min is None
    assert rad.price_max is None
    assert rad.exclude_keywords == []


def test_missing_file_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_config(tmp_path / "fehlt.ini")


def test_profile_without_keywords_is_skipped(tmp_path):
    path = tmp_path / "config.ini"
    path.write_text("[DEFAULT]\n\n[search:leer]\nkeywords =\n", encoding="utf-8")
    cfg = load_config(path)
    assert cfg.profiles == []
    assert cfg.min_interval_seconds == 180

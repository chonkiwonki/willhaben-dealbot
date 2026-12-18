import pytest

from willhaben_dealbot.config import load_config

INI = """
[DEFAULT]
ntfy_topic = willhaben-dana-x7k2p
sound_enabled = nein
sound_volume = 40
min_interval_seconds = 200
db_path = meine.db
default_exclude_keywords = defekt, ersatzteil, tausch, bastler, zu verschenken, huelle, huelse, case, cover, panzerglas, displayschutz, schutzglas, bumper, skin, aufkleber, etui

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
    assert cfg.ntfy_topic == "willhaben-dana-x7k2p"
    assert cfg.sound_enabled is False
    assert cfg.sound_volume == 40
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
    assert "huelle" in cfg.default_exclude_keywords and "zu verschenken" in cfg.default_exclude_keywords

    rad = cfg.profiles[1]
    assert rad.price_min is None
    assert rad.price_max is None
    assert rad.exclude_keywords == []
    assert rad.deal_threshold_percent == 35.0


def test_missing_file_falls_back_to_default(tmp_path):
    # v4: fehlende/defekte config.ini darf die App nicht stoppen -> Default-Fallback
    cfg = load_config(tmp_path / "fehlt.ini")
    assert cfg is not None and cfg.min_interval_seconds == 60


def test_broken_file_falls_back_to_bak(tmp_path):
    bak = tmp_path / "config.ini.bak"
    good = tmp_path / "config.ini"
    good.write_text("[DEFAULT]\nmin_interval_seconds = 60\n\n[search:p]\nkeywords = x\n", encoding="utf-8")
    from willhaben_dealbot.config import save_config, Config
    save_config(Config(min_interval_seconds=99), bak)  # .bak mit anderem Wert
    good.write_text("[DEFAULT]\nGARBAGE ###", encoding="utf-8")  # kaputt
    cfg = load_config(good)
    assert cfg.min_interval_seconds == 99  # aus dem .bak geholt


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
    assert reloaded.ntfy_topic == "willhaben-dana-x7k2p"
    assert reloaded.sound_enabled is False
    assert reloaded.sound_volume == 40
    assert "huelle" in reloaded.default_exclude_keywords
    names = [p.name for p in reloaded.profiles]
    assert names == ["iphone", "rad", "neu"]
    neu = reloaded.profiles[2]
    assert neu.keywords == "skitouren"
    assert neu.price_min == 100.0 and neu.price_max == 500.0
    assert neu.exclude_keywords == ["defekt"]
    assert neu.bundesland == "tirol"
    assert neu.deal_threshold_percent == 25.0


def test_env_var_does_not_override_ntfy_topic(tmp_path, monkeypatch):
    path = tmp_path / "config.ini"
    path.write_text("[DEFAULT]\nntfy_topic = datei-topic\n[search:x]\nkeywords = rad\n", encoding="utf-8")
    monkeypatch.setenv("NTFY_TOPIC", "env-topic")
    cfg = load_config(path)
    assert cfg.ntfy_topic == "datei-topic"  # Topic kommt nur aus der config.ini
    assert cfg.sound_enabled is True
    assert cfg.sound_volume == 80


def test_profile_without_keywords_is_skipped(tmp_path):
    path = tmp_path / "config.ini"
    path.write_text("[DEFAULT]\n\n[search:leer]\nkeywords =\n", encoding="utf-8")
    cfg = load_config(path)
    assert cfg.profiles == []
    assert cfg.min_interval_seconds == 60
    assert "huelle" in cfg.default_exclude_keywords and "zu verschenken" in cfg.default_exclude_keywords

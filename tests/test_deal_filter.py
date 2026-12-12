"""Regression: gefundene Items duerfen nicht durch den Score-Filter verschwinden
(leeres Score-Feld = alle anzeigen, auch negative Scores)."""
from willhaben_dealbot.gui import deal_row_visible


def _row(score, profil="iphone14", titel="iPhone 14"):
    return {"profil": profil, "score_val": score, "titel": titel}


def test_empty_score_filter_shows_negative_scores():
    assert deal_row_visible(_row(-44.0), None, "Alle", "") is True
    assert deal_row_visible(_row(42.0), None, "Alle", "") is True
    assert deal_row_visible(_row(None), None, "Alle", "") is True


def test_score_filter_only_when_set():
    assert deal_row_visible(_row(-24.0), 30.0, "Alle", "") is False
    assert deal_row_visible(_row(42.0), 30.0, "Alle", "") is True
    assert deal_row_visible(_row(None), 30.0, "Alle", "") is True  # kein Score = nie filtern


def test_profile_and_search_filter():
    assert deal_row_visible(_row(0.0), None, "iphone13", "") is False
    assert deal_row_visible(_row(0.0), None, "Alle", "pro max") is False
    assert deal_row_visible(_row(0.0), None, "Alle", "iphone") is True

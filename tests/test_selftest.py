from willhaben_dealbot.selftest import ampel, run_selftest


def test_selftest_all_ok(cfg):
    results = run_selftest(cfg, api_check=lambda: None)
    assert results["config"][0] is True
    assert results["api"][0] is True
    assert results["ntfy"][0] is True
    text = ampel(results)
    assert "🟢" in text and "config" in text and "api" in text and "ntfy" in text


def test_selftest_api_failure(cfg):
    def boom():
        raise RuntimeError("HTTP 500")
    results = run_selftest(cfg, api_check=boom)
    assert results["api"] == (False, "API-Fehler: HTTP 500")
    assert "🔴 api" in ampel(results)


def test_selftest_no_ntfy(cfg):
    cfg.ntfy_topic = ""
    cfg.profiles = []
    results = run_selftest(cfg, api_check=lambda: None)
    assert results["ntfy"][0] is True  # leerer Topic ist kein Fehler, sondern klarer Hinweis
    assert "nur Windows-Toast" in results["ntfy"][1]
    assert results["config"][0] is False

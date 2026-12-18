import pytest

from willhaben_dealbot import api
from willhaben_dealbot.api import (
    ApiError,
    fetch_with_backoff,
    parse_created,
    parse_search_response,
)


def test_build_search_params(profile):
    params = api.build_search_params(profile)
    assert params["keywords"] == "iphone 14"
    assert params["categoryId"] == "1234"
    assert params["priceMin"] == 100.0
    assert params["priceMax"] == 800.0
    assert params["bundesland"] == "wien"
    assert params["rowsPerPage"] == api.ROWS_PER_PAGE


def test_build_search_params_omits_empty_values():
    from willhaben_dealbot.config import SearchProfile
    profile = SearchProfile(name="x", keywords="rad")
    params = api.build_search_params(profile)
    assert "categoryId" not in params
    assert "priceMin" not in params
    assert "priceMax" not in params
    assert "bundesland" not in params


def test_parse_search_response(search_payload):
    ads = parse_search_response(search_payload)
    assert [a.ad_id for a in ads] == ["1001", "1002", "1003"]
    assert ads[0].title == "iPhone 14 128GB wie neu"
    assert ads[0].price == 499.0
    assert ads[0].url == "https://www.willhaben.at/iad/iphone-14/1001"
    assert ads[1].created is not None
    assert ads[2].price == 749.0
    assert ads[2].created is not None
    assert ads[2].url == "https://www.willhaben.at/iad/1003"


def test_parse_search_response_nested_result():
    data = {"result": {"ads": [{"id": 7, "title": "x", "price": 10}]}}
    ads = parse_search_response(data)
    assert len(ads) == 1 and ads[0].ad_id == "7"


def test_parse_search_response_empty_list_is_valid():
    assert parse_search_response({"adsListAd": []}) == []


def test_parse_search_response_broken_schema_raises():
    from willhaben_dealbot.api import UnexpectedSchemaError
    with pytest.raises(UnexpectedSchemaError):
        parse_search_response({})
    with pytest.raises(UnexpectedSchemaError):
        parse_search_response({"adsListAd": "kaputt"})
    with pytest.raises(UnexpectedSchemaError):
        parse_search_response({"irgendwas": 42})
    with pytest.raises(UnexpectedSchemaError):
        parse_search_response([1, 2, 3])


def test_parse_price_austrian_formats():
    from willhaben_dealbot.api import _parse_price
    assert _parse_price("EUR 1.234,-") == 1234.0
    assert _parse_price("1.234 €") == 1234.0
    assert _parse_price("1.234,56 €") == 1234.56
    assert _parse_price("499 €") == 499.0
    assert _parse_price(499) == 499.0
    assert _parse_price("Vb") is None
    assert _parse_price("VB") is None
    assert _parse_price("auf Anfrage") is None
    assert _parse_price("zu verschenken") is None
    assert _parse_price("gratis") is None
    assert _parse_price("") is None
    assert _parse_price(None) is None
    assert _parse_price("kauderwelsch") is None


def test_parse_created_variants():
    iso = parse_created("2025-01-10T11:30:00Z")
    assert iso is not None and iso.year == 2025 and iso.tzinfo is not None
    epoch_s = parse_created(1736500000)
    epoch_ms = parse_created(1736500000000)
    assert epoch_s == epoch_ms
    assert parse_created(None) is None
    assert parse_created("kein datum") is None


def test_search_ads_uses_injected_get_json(profile, search_payload):
    calls = []

    def fake_get_json():
        calls.append(1)
        return search_payload

    ads = api.search_ads(profile, get_json=fake_get_json)
    assert len(ads) == 3
    assert calls == [1]


def test_fetch_with_backoff_retries_then_succeeds():
    attempts = []
    sleeps = []

    def flaky():
        attempts.append(1)
        if len(attempts) < 3:
            raise ApiError("kaputt")
        return {"ok": True}

    result = fetch_with_backoff(flaky, base_seconds=5, max_seconds=120, sleep=sleeps.append)
    assert result == {"ok": True}
    assert len(attempts) == 3
    assert sleeps == [5, 10]


def test_fetch_with_backoff_gives_up():
    sleeps = []

    def always_fails():
        raise ApiError("immer kaputt")

    with pytest.raises(ApiError):
        fetch_with_backoff(always_fails, max_retries=2, base_seconds=5, sleep=sleeps.append)
    assert sleeps == [5, 10]


def test_user_agent_is_identifiable():
    assert "willhaben-dealbot" in api.USER_AGENT


def test_parse_search_html_next_data():
    import json
    payload = {"props": {"pageProps": {"searchResult": {"adsListAd": [
        {"id": 555, "title": "iPhone 14", "price": 399.0, "created": "2025-01-10T10:00:00Z"}]}}}}
    html = f'<html><script id="__NEXT_DATA__" type="application/json">{json.dumps(payload)}</script></html>'
    ads = api.parse_search_html(html)
    assert len(ads) == 1 and ads[0].ad_id == "555" and ads[0].price == 399.0


def test_parse_search_html_without_next_data_raises():
    from willhaben_dealbot.api import UnexpectedSchemaError
    with pytest.raises(UnexpectedSchemaError):
        api.parse_search_html("<html><body>404</body></html>")


def test_parse_advert_summary_format():
    entry = {
        "id": "1307411170",
        "description": "Iphone 13 in rose 128GB",
        "attributes": {"attribute": [
            {"name": "TITLE", "values": ["Iphone 13 in rose 128GB"]},
            {"name": "PRICE", "values": ["250"]},
            {"name": "CHANGED_String", "values": ["2026-12-12T10:41:24Z"]},
        ]},
        "contextLinkList": {"contextLink": [
            {"id": "seoSelfLink", "relativePath": "/atverz/kaufen-und-verkaufen/d/iphone-13-1307411170/"},
        ]},
    }
    ad = api._parse_ad(entry)
    assert ad.ad_id == "1307411170"
    assert ad.title == "Iphone 13 in rose 128GB"
    assert ad.price == 250.0
    assert ad.created is not None and ad.created.year == 2026
    assert ad.url == "https://www.willhaben.at/iad/kaufen-und-verkaufen/d/iphone-13-1307411170/"


def test_parse_search_html_next_f_chunks():
    import json
    ads_json = json.dumps([{"id": 777, "title": "PS5 next_f", "price": 449.0}])
    html = ('<html><script>self.__next_f=self.__next_f||[];'
            f'self.__next_f.push([1,"adsListAd":{ads_json} more"])</script></html>')
    ads = api.parse_search_html(html)
    assert len(ads) == 1 and ads[0].ad_id == "777" and ads[0].price == 449.0


def test_extract_bracketed_json_strings_with_brackets():
    import json
    text = '"adsListAd":[{"id":1,"title":"a]b \\"x\\" c"}] trailing'
    raw = api._extract_bracketed_json(text, text.index("["))
    assert json.loads(raw) == [{"id": 1, "title": 'a]b "x" c'}]


def test_search_ads_page_falls_back_to_html(profile, monkeypatch):
    import json as _json
    html_payload = {"adsListAd": [{"id": 9, "title": "via HTML", "price": 5.0}]}
    html = f'<script id="__NEXT_DATA__" type="application/json">{_json.dumps(html_payload)}</script>'
    monkeypatch.setattr(api.time, "sleep", lambda s: None)
    monkeypatch.setattr(api, "http_get_json",
                        lambda url, params=None, timeout=30: (_ for _ in ()).throw(
                            api.ApiError("HTTP 404 (https://www.willhaben.at)")))
    monkeypatch.setattr(api, "http_get_text", lambda url, params=None, timeout=30: html)
    ads = api.search_ads_page(profile)
    assert ads and ads[0].ad_id == "9" and ads[0].title == "via HTML"


def test_search_ads_paged_parallel_and_capped(profile, monkeypatch):
    def page_fn(p, page, get_json=None):
        if page > 3:
            return []
        return [api.Ad(ad_id=str(page * 100 + i), title=f"a{page}-{i}", price=float(i),
                       created=None, url="u") for i in range(100)]  # ROWS_PER_PAGE = 100
    monkeypatch.setattr(api, "search_ads_page", page_fn)
    progress = []
    ads = api.search_ads_paged(profile, max_ads=120, progress=lambda d, t: progress.append(d))
    assert len(ads) == 120
    assert progress[-1] == 120


def test_search_ads_page_all_endpoints_fail_shows_paths(profile, monkeypatch):
    monkeypatch.setattr(api.time, "sleep", lambda s: None)
    monkeypatch.setattr(api, "http_get_text",
                        lambda url, params=None, timeout=30: (_ for _ in ()).throw(
                            api.ApiError(f"HTTP 404 ({api.short_url(url)})")))
    monkeypatch.setattr(api, "http_get_json",
                        lambda url, params=None, timeout=30: (_ for _ in ()).throw(
                            api.ApiError(f"HTTP 404 ({api.short_url(url)})")))
    with pytest.raises(api.ApiError) as excinfo:
        api.search_ads_page(profile)
    msg = str(excinfo.value)
    assert "/iad/kaufen-und-verkaufen/marktplatz" in msg
    assert "/iapi/search" in msg
    assert "keyword" not in msg


def test_backoff_respects_retry_after_on_429():
    from willhaben_dealbot.api import ApiError, fetch_with_backoff
    sleeps = []
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] == 1:
            raise ApiError("HTTP 429", retry_after=42.0)
        return {"ok": True}

    out = fetch_with_backoff(flaky, base_seconds=5, max_seconds=120, sleep=sleeps.append)
    assert out == {"ok": True}
    assert sleeps and sleeps[0] == 42.0  # Retry-After statt normalem Backoff


def test_empty_db_file_is_recreated(tmp_path):
    from willhaben_dealbot import db as db_module
    path = tmp_path / "leer.db"
    path.write_bytes(b"")  # 0-Byte-Datei
    conn = db_module.connect(str(path))
    db_module.migrate(conn)
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(ads)").fetchall()]
    assert "ad_id" in cols and "url" in cols

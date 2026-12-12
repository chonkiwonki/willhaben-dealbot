from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone

USER_AGENT = "willhaben-dealbot/1.0 (privater willhaben.at Preis-Monitor; lokaler Nutzer)"
SEARCH_URL = "https://www.willhaben.at/iapi/search"
SEARCH_PAGE_URL = "https://www.willhaben.at/iad/kaufen-und-verkaufen/marktplatz"
AD_DETAIL_URL = "https://publicapi.willhaben.at/api/v1.0/adDetail/{ad_id}"
AD_PAGE_URL = "https://www.willhaben.at/iad/{ad_id}"

DEFAULT_TIMEOUT = 30
MAX_RETRIES = 2  # => maximal 3 Versuche, dann Profil pausieren
BACKOFF_BASE_SECONDS = 5
BACKOFF_MAX_SECONDS = 120
ROWS_PER_PAGE = 50

LIST_KEYS = ("adsListAd", "advertSummary", "ads", "results", "searchResult", "items")
NO_PRICE_MARKERS = ("vb", "auf anfrage", "anfrage", "zu verschenken", "gratis", "tauschen", "kein preis")


class ApiError(RuntimeError):
    pass


class UnexpectedSchemaError(ApiError):
    pass


def short_url(url: str) -> str:
    """URL auf 'https://host/pfad' kürzen (ohne Query-Parameter) - kompakt, aber aussagekräftig."""
    try:
        parts = urllib.parse.urlsplit(url)
        path = parts.path.rstrip("/")
        return f"{parts.scheme}://{parts.netloc}{path}"
    except ValueError:
        return "<url>"


@dataclass
class Ad:
    ad_id: str
    title: str
    price: float | None
    created: datetime | None
    url: str
    description: str = ""


def http_get_json(url: str, params: dict | None = None, timeout: int = DEFAULT_TIMEOUT) -> dict:
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raise ApiError(f"HTTP {exc.code} ({short_url(url)})") from exc
    except urllib.error.URLError as exc:
        raise ApiError(f"Netzwerkfehler ({short_url(url)}): {exc.reason}") from exc
    try:
        return json.loads(payload)
    except json.JSONDecodeError as exc:
        raise ApiError(f"Ungültige JSON-Antwort ({short_url(url)})") from exc


def fetch_with_backoff(get_json, max_retries: int = MAX_RETRIES,
                       base_seconds: int = BACKOFF_BASE_SECONDS,
                       max_seconds: int = BACKOFF_MAX_SECONDS,
                       sleep=time.sleep):
    delay = base_seconds
    last_error: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            return get_json()
        except Exception as exc:
            last_error = exc
            if attempt >= max_retries:
                break
            sleep(delay)
            delay = min(delay * 2, max_seconds)
    raise ApiError(f"Anfrage nach {max_retries + 1} Versuchen fehlgeschlagen: {last_error}")  # noqa: E501


def build_search_params(profile, page: int = 1) -> dict:
    params = {
        "keywords": profile.keywords,
        "page": page,
        "rowsPerPage": ROWS_PER_PAGE,
    }
    if profile.category_id:
        params["categoryId"] = profile.category_id
    if profile.price_min is not None:
        params["priceMin"] = profile.price_min
    if profile.price_max is not None:
        params["priceMax"] = profile.price_max
    if profile.bundesland:
        params["bundesland"] = profile.bundesland.lower()
    return params


def _parse_price(value) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().lower()
    if not text or any(marker in text for marker in NO_PRICE_MARKERS):
        return None
    cleaned = text.replace("eur", " ").replace("€", " ").replace("chf", " ").strip()
    cleaned = cleaned.replace(".", "").replace(",", ".").rstrip(".-")
    cleaned = "".join(ch for ch in cleaned if ch.isdigit() or ch == ".")
    if not cleaned or cleaned == ".":
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def parse_created(value) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e12:
            ts /= 1000.0
        return datetime.fromtimestamp(ts, tz=timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return parse_created(int(text))
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _ad_attributes(entry: dict) -> dict:
    """advertSummary-Format: Attribute als name -> value abbilden."""
    attrs = {}
    raw = entry.get("attributes")
    if isinstance(raw, dict):
        for pair in raw.get("attribute", []) or []:
            if isinstance(pair, dict) and pair.get("name"):
                values = pair.get("values") or []
                attrs[str(pair["name"])] = values[0] if values else None
    return attrs


def _ad_page_url(entry: dict, ad_id: str) -> str:
    links = entry.get("contextLinkList")
    if isinstance(links, dict):
        for link in links.get("contextLink", []) or []:
            if isinstance(link, dict) and link.get("id") == "seoSelfLink" and link.get("relativePath"):
                path = link["relativePath"].replace("/atverz", "", 1)
                return f"https://www.willhaben.at/iad{path}"
    return AD_PAGE_URL.format(ad_id=ad_id)


def _parse_ad(entry: dict) -> Ad | None:
    ad_id = entry.get("id") or entry.get("adId") or entry.get("ad_id")
    if ad_id is None:
        return None
    ad_id = str(ad_id)
    attrs = _ad_attributes(entry)
    title = str(entry.get("title") or entry.get("name") or attrs.get("TITLE") or entry.get("description") or "(ohne Titel)")
    raw_price = entry.get("price", entry.get("priceAmount", entry.get("priceDisplay")))
    if raw_price is None:
        raw_price = attrs.get("PRICE")
    price = _parse_price(raw_price)
    raw_created = (entry.get("created") or entry.get("publishDate") or entry.get("publishedAt")
                   or entry.get("createdAt") or attrs.get("CHANGED_String") or attrs.get("CHANGED"))
    created = parse_created(raw_created)
    url = str(entry.get("url") or entry.get("link") or "") or _ad_page_url(entry, ad_id)
    description = str(entry.get("description") or entry.get("text") or attrs.get("BODY_DYN") or "")
    return Ad(ad_id=ad_id, title=title, price=price, created=created, url=url, description=description)


def _find_ad_list(node):
    """Rekursiv in einem JSON-Baum nach einer Anzeigenliste suchen (auch in __NEXT_DATA__)."""
    if isinstance(node, dict):
        for key in LIST_KEYS:
            value = node.get(key)
            if isinstance(value, list) and value and all(isinstance(v, dict) for v in value):
                return value
        for value in node.values():
            found = _find_ad_list(value)
            if found is not None:
                return found
    elif isinstance(node, list):
        for item in node:
            found = _find_ad_list(item)
            if found is not None:
                return found
    return None


def parse_search_response(data) -> list[Ad]:
    if not isinstance(data, dict):
        raise UnexpectedSchemaError(f"API-Antwort ist kein JSON-Objekt: {type(data).__name__}")
    entries = None
    for key in LIST_KEYS:
        if key in data:
            value = data[key]
            if not isinstance(value, list):
                raise UnexpectedSchemaError(f"Feld '{key}' ist keine Liste (API-Struktur geaendert?)")
            entries = value
            break
    if entries is None:
        entries = _find_ad_list(data)
    if entries is None:
        raise UnexpectedSchemaError("kein bekanntes Ergebnisfeld in der API-Antwort (Struktur geaendert?)")
    ads = [ad for ad in (_parse_ad(entry) for entry in entries if isinstance(entry, dict)) if ad]
    return ads


def http_get_text(url: str, params: dict | None = None, timeout: int = DEFAULT_TIMEOUT) -> str:
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        raise ApiError(f"HTTP {exc.code} ({short_url(url)})") from exc
    except urllib.error.URLError as exc:
        raise ApiError(f"Netzwerkfehler ({short_url(url)}): {exc.reason}") from exc


def _extract_bracketed_json(text: str, start: int) -> str | None:
    """Ab Position start (bei '[') per Klammer-Scan (string-aware) das JSON-Array ausschneiden."""
    depth = 0
    in_string = False
    escaped = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return None


def _extract_ad_lists_from_html(html: str):
    """Sucht Anzeigenlisten direkt im HTML: __NEXT_DATA__ (alt) oder next_f-Chunks / rohe JSON-Felder."""
    import re
    next_data = re.search(r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>', html, re.DOTALL)
    if next_data:
        try:
            data = json.loads(next_data.group(1))
            entries = _find_ad_list(data)
            if entries is not None:
                return entries
        except json.JSONDecodeError:
            pass
    for key in LIST_KEYS:
        pattern = re.compile(r'"' + re.escape(key) + r'"\s*:\s*\[')
        for match in pattern.finditer(html):
            raw = _extract_bracketed_json(html, match.end() - 1)
            if raw is None:
                continue
            try:
                value = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if isinstance(value, list) and value and all(isinstance(v, dict) for v in value):
                return value
    return None


def parse_search_html(html: str) -> list[Ad]:
    """Extrahiert die Anzeigenliste aus der öffentlichen Suchseite (HTML)."""
    entries = _extract_ad_lists_from_html(html)
    if entries is None:
        raise UnexpectedSchemaError("keine Anzeigenliste in der Suchseite gefunden (Struktur geaendert?)")
    ads = [ad for ad in (_parse_ad(entry) for entry in entries if isinstance(entry, dict)) if ad]
    return ads


def search_ads_page(profile, page: int = 1, get_json=None) -> list[Ad]:
    params = build_search_params(profile, page=page)
    if get_json is None:
        def get_json():
            errors = []
            html_param_sets = [
                {"keyword": profile.keywords, "page": page, "rows": ROWS_PER_PAGE},
                {"keyword": profile.keywords, "page": page},
                {"keyword": profile.keywords},
            ]
            if profile.category_id:
                html_param_sets[0]["categoryId"] = profile.category_id
            for html_params in html_param_sets:
                try:
                    html = http_get_text(SEARCH_PAGE_URL, params=html_params)
                    return parse_search_html(html)
                except ApiError as exc:
                    errors.append(str(exc))
            try:
                return http_get_json(SEARCH_URL, params=params)
            except ApiError as exc:
                errors.append(str(exc))
                raise ApiError("; ".join(errors)) from exc
    data = fetch_with_backoff(get_json)
    if isinstance(data, list):
        return data
    return parse_search_response(data)


def search_ads(profile, get_json=None) -> list[Ad]:
    return search_ads_page(profile, page=1, get_json=get_json)


def search_ads_paged(profile, max_ads: int = 300, get_json=None, progress=None,
                     max_workers: int = 3) -> list[Ad]:
    """Seiten parallel laden (default 3 Worker), bis max_ads erreicht oder eine Seite leer ist."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    max_pages = (max_ads + ROWS_PER_PAGE - 1) // ROWS_PER_PAGE
    ads: list[Ad] = []
    done = 0
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(search_ads_page, profile, page, get_json): page
                   for page in range(1, max_pages + 1)}
        for future in as_completed(futures):
            batch = future.result()
            if batch:
                ads.extend(batch)
            done += 1
            if progress is not None:
                progress(min(len(ads), max_ads), max_ads)
            if not batch and done >= 1:
                for f in futures:
                    f.cancel()
                break
    return ads[:max_ads]


def fetch_ad_detail(ad_id: str, get_json=None) -> dict:
    if get_json is None:
        url = AD_DETAIL_URL.format(ad_id=ad_id)
        get_json = lambda: http_get_json(url)
    return fetch_with_backoff(get_json)

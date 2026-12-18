from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime

USER_AGENT = "willhaben-dealbot/1.0 (privater willhaben.at Preis-Monitor; lokaler Nutzer)"
SEARCH_URL = "https://www.willhaben.at/iapi/search"
SEARCH_PAGE_URL = "https://www.willhaben.at/iad/kaufen-und-verkaufen/marktplatz"
AD_DETAIL_URL = "https://publicapi.willhaben.at/api/v1.0/adDetail/{ad_id}"
AD_PAGE_URL = "https://www.willhaben.at/iad/{ad_id}"

DEFAULT_TIMEOUT = 30
MAX_RETRIES = 2  # => maximal 3 Versuche, dann Profil pausieren
BACKOFF_BASE_SECONDS = 5
BACKOFF_MAX_SECONDS = 120
ROWS_PER_PAGE = 100

LIST_KEYS = ("adsListAd", "advertSummary", "ads", "results", "searchResult", "items")
NO_PRICE_MARKERS = ("vb", "auf anfrage", "anfrage", "zu verschenken", "gratis", "tauschen", "kein preis")


class ApiError(RuntimeError):
    def __init__(self, msg: str, retry_after: float | None = None):
        super().__init__(msg)
        self.retry_after = retry_after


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
    bundesland: str = ""      # z. B. "Wien" (Attribut STATE)
    location: str = ""        # z. B. "Wien, 21. Bezirk, Floridsdorf" (Attribut LOCATION)
    paylivery: bool = False   # PayLivery-Badge in der Suchseite (ad-paylivery-badge-<id>)


class _KeepAliveSession:
    """Prozessweite HTTPS-Verbindung mit Keep-Alive (Reconnect bei Fehler)."""

    def __init__(self):
        import http.client
        import threading
        self._http = http.client
        self._local = threading.local()  # ein Keep-Alive-Connection pro Thread (paged search ist parallel)

    def get(self, url: str, headers: dict, timeout: int):
        parts = urllib.parse.urlsplit(url)
        host = parts.netloc
        path = parts.path + (f"?{parts.query}" if parts.query else "")
        conn = getattr(self._local, "conn", None)
        conn_host = getattr(self._local, "host", None)
        for attempt in (1, 2):
            if conn is None or conn_host != host:
                conn = self._http.HTTPSConnection(host, timeout=timeout)
                self._local.conn = conn
                self._local.host = host
            try:
                conn.request("GET", path, headers=headers)
                resp = conn.getresponse()
                retry_after = resp.getheader("Retry-After") if resp.status == 429 else None
                return resp.status, resp.read(), retry_after
            except Exception:
                try:
                    conn.close()
                except Exception:
                    pass
                self._local.conn = None
                self._local.host = None
                conn = None
                if attempt == 2:
                    raise


_SESSION = _KeepAliveSession()


def http_get_json(url: str, params: dict | None = None, timeout: int = DEFAULT_TIMEOUT) -> dict:
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    try:
        status, body, retry_after = _SESSION.get(url, {"User-Agent": USER_AGENT, "Accept": "application/json"}, timeout)
    except Exception as exc:
        raise ApiError(f"Netzwerkfehler ({short_url(url)}): {exc}") from exc
    if status >= 400:
        raise ApiError(f"HTTP {status} ({short_url(url)})",
                       retry_after=(float(retry_after) if status == 429 and retry_after else None))
    try:
        return json.loads(body.decode("utf-8"))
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
            # 429: Retry-After respektieren, sonst normales Backoff
            retry_after = getattr(exc, "retry_after", None)
            wait = float(retry_after) if retry_after else delay
            sleep(min(max(wait, delay), max_seconds))
            delay = min(delay * 2, max_seconds)
    raise ApiError(f"Anfrage nach {max_retries + 1} Versuchen fehlgeschlagen: {last_error}")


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
        return datetime.fromtimestamp(ts, tz=UTC)
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        return parse_created(int(text))
    try:
        parsed = datetime.fromisoformat(text)  # ab Python 3.11 wird "Z" nativ verstanden
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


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
    if price is not None and price <= 0:
        price = None  # 0 EUR / gratis = kein Preis (kein Super-Deal, kein Median-Einfluss)
    raw_created = (entry.get("created") or entry.get("publishDate") or entry.get("publishedAt")
                   or entry.get("createdAt") or attrs.get("CHANGED_String") or attrs.get("CHANGED"))
    created = parse_created(raw_created)
    url = str(entry.get("url") or entry.get("link") or "") or _ad_page_url(entry, ad_id)
    description = str(entry.get("description") or entry.get("text") or attrs.get("BODY_DYN") or "")
    bundesland = str(attrs.get("STATE") or "").strip()
    location = str(attrs.get("LOCATION") or "").strip()
    return Ad(ad_id=ad_id, title=title, price=price, created=created, url=url,
              description=description, bundesland=bundesland, location=location)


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


def http_head_status(url: str, timeout: int = 10) -> int | None:
    """HEAD-Request auf eine Anzeigen-URL. 404/410 = Anzeige weg, 200 = existiert noch,
    None = Netzwerkfehler (dann nicht als 'weg' werten)."""
    import urllib.error
    import urllib.request
    try:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:
        return None


def http_get_text(url: str, params: dict | None = None, timeout: int = DEFAULT_TIMEOUT) -> str:
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    try:
        status, body, retry_after = _SESSION.get(url, {"User-Agent": USER_AGENT, "Accept": "text/html"}, timeout)
    except Exception as exc:
        raise ApiError(f"Netzwerkfehler ({short_url(url)}): {exc}") from exc
    if status >= 400:
        raise ApiError(f"HTTP {status} ({short_url(url)})",
                       retry_after=(float(retry_after) if status == 429 and retry_after else None))
    return body.decode("utf-8", errors="replace")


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
            if isinstance(value, list):
                return value
    return None


def parse_search_html(html: str) -> list[Ad]:
    """Extrahiert die Anzeigenliste aus der öffentlichen Suchseite (HTML)."""
    entries = _extract_ad_lists_from_html(html)
    if entries is None:
        raise UnexpectedSchemaError("keine Anzeigenliste in der Suchseite gefunden (Struktur geaendert?)")
    paylivery_ids = _extract_paylivery_ids(html)
    ads = [ad for ad in (_parse_ad(entry) for entry in entries if isinstance(entry, dict)) if ad]
    for ad in ads:
        ad.paylivery = ad.ad_id in paylivery_ids
    return ads


def _extract_paylivery_ids(html: str) -> set:
    """PayLivery-Badges in der gerenderten Suchseite: data-testid=\"ad-paylivery-badge-<adId>-paylivery-badge\"."""
    import re
    return set(re.findall(r"ad-paylivery-badge-(\d+)-paylivery-badge", html))


def search_ads_page(profile, page: int = 1, get_json=None) -> list[Ad]:
    params = build_search_params(profile, page=page)
    if get_json is None:
        def get_json():
            errors = []
            base = SEARCH_PAGE_URL
            if getattr(profile, "category_path", ""):
                base = f"{SEARCH_PAGE_URL}/{profile.category_path}"
            html_param_sets = [
                {"keyword": profile.keywords, "page": page, "rows": ROWS_PER_PAGE},
                {"keyword": profile.keywords, "page": page},
                {"keyword": profile.keywords},
            ]
            if profile.price_min is not None:
                html_param_sets[0]["price_from"] = profile.price_min
            if profile.price_max is not None:
                html_param_sets[0]["price_to"] = profile.price_max
            if profile.category_id:
                html_param_sets[0]["categoryId"] = profile.category_id
            for html_params in html_param_sets:
                try:
                    html = http_get_text(base, params=html_params)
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


def _dedup(ads: list[Ad]) -> list[Ad]:
    """Seitenuebergreifende Duplikate (kaputter page-Parameter) verwerfen."""
    seen, out = set(), []
    for ad in ads:
        if ad.ad_id not in seen:
            seen.add(ad.ad_id)
            out.append(ad)
    return out


def search_ads_paged(profile, max_ads: int = 300, get_json=None, progress=None,
                     max_workers: int = 3) -> list[Ad]:
    """Seiten parallel laden (default 3 Worker). Seiten-Fehler werden gezählt; bei
    Fehlquote > 10 % wird sequenziell nachgeladen (Community-Beobachtung: parallel
    kann willhaben leer/fehlerhaft antworten). Worker-Ausnahmen deadlocken nicht."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    max_pages = max(1, (max_ads + ROWS_PER_PAGE - 1) // ROWS_PER_PAGE)

    def fetch_sequential():
        ads, page = [], 1
        while len(ads) < max_ads and page <= max_pages:
            batch = search_ads_page(profile, page=page, get_json=get_json)
            if not batch:
                break
            ads.extend(batch)
            page += 1
            if progress is not None:
                progress(min(len(ads), max_ads), max_ads)
        return _dedup(ads)[:max_ads]

    if max_workers <= 1:
        return fetch_sequential()
    ads: list[Ad] = []
    failures = 0
    try:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {pool.submit(search_ads_page, profile, p, get_json): p
                       for p in range(1, max_pages + 1)}
            for future in as_completed(futures):
                try:
                    batch = future.result()
                except Exception:
                    failures += 1
                    continue
                if batch:
                    ads.extend(batch)
                if progress is not None:
                    progress(min(len(ads), max_ads), max_ads)
    except Exception:
        return fetch_sequential()
    ads = _dedup(ads)
    if failures and failures / max_pages > 0.10:
        return fetch_sequential()
    return ads[:max_ads] if ads else fetch_sequential()


def fetch_ad_detail(ad_id: str, get_json=None) -> dict:
    if get_json is None:
        url = AD_DETAIL_URL.format(ad_id=ad_id)

        def get_json():
            return http_get_json(url)
    return fetch_with_backoff(get_json)

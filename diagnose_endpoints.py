#!/usr/bin/env python3
"""
Willhaben-Endpunkt-Diagnose.
Zweck: Oeffentliche GET-Endpunkte OHNE Login pruefen (hoeflich, sequenziell,
1s Pause, max. ~20 Requests). Ausgabe: HTTP-Status, Content-Type, Body-Anfang
und Extraktions-Hinweise je Endpunkt. Nur stdlib (urllib).

Ausfuehren lokal (wo Internetzugang besteht):  python diagnose_endpoints.py
"""

import json
import re
import sys
import time
import urllib.error
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
HEADERS = {
    "User-Agent": UA,
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "de-AT,de;q=0.9,en;q=0.8",
    "Referer": "https://www.willhaben.at/",
}

SEARCH_HTML = ("https://www.willhaben.at/iad/kaufen-und-verkaufen/marktplatz"
               "?keyword=iphone&rows=5")

ENDPOINTS = [
    ("iapi (Pfad existiert?)",
     "https://www.willhaben.at/iapi/search?keywords=iphone&rows=5"),
    ("webapi (nur Basis)",
     "https://www.willhaben.at/webapi/search?keywords=iphone"),
    ("webapi ad-search (Frontend-Pfad)",
     "https://www.willhaben.at/webapi/ad-search/search/atz/kaufen-und-verkaufen/marktplatz?keyword=iphone&rows=5"),
    ("bbx-search",
     "https://www.willhaben.at/bbx-search?keyword=iphone"),
    ("publicapi adDetail (alte Form)",
     "https://publicapi.willhaben.at/api/v1.0/adDetail/1889167855"),
    ("publicapi adDetail (dokumentierte Form)",
     "https://publicapi.willhaben.at/atdetail/v1/1889167855"),
    ("publicapi userprofile (Verkaeufer-Signale)",
     "https://publicapi.willhaben.at/userprofile/trust-signals/26123355"),
    ("ad-search vertical config",
     "https://ad-search.willhaben.at/restapi/v2/searchconfig/kaufen-und-verkaufen/marktplatz"),
    ("api.willhaben.at ohne Cookies (Erwartung: 401/403)",
     "https://api.willhaben.at/restapi/v2/atverz/1889167855"),
    ("HTML-Suchseite (Referenz)", SEARCH_HTML),
]


def fetch(url, timeout=20):
    req = urllib.request.Request(url, headers=HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.headers.get("Content-Type", "?"), r.read(), None
    except urllib.error.HTTPError as e:
        body = b""
        try:
            body = e.read()
        except Exception:
            pass
        return e.code, e.headers.get("Content-Type", "?"), body, f"HTTP {e.code}"
    except Exception as e:
        return None, "?", b"", f"{type(e).__name__}: {e}"


def probe(name, url, delay=1.0):
    status, ctype, body, err = fetch(url)
    n = len(body)
    head = body[:160].decode("utf-8", "replace").replace("\n", " ")
    print(f"\n### {name}\nURL: {url}")
    if status is None:
        print(f"-> VERBINDUNGSFEHLER: {err}")
    else:
        print(f"-> Status: {status} | Content-Type: {ctype} | {n} Bytes")
        print(f"-> Body-Start: {head}")
    if b"__NEXT_DATA__" in body:
        print("-> [FUND] __NEXT_DATA__ im HTML eingebettet")
    if b"self.__next_f.push" in body:
        print("-> [FUND] React-Streaming-Chunks (self.__next_f.push)")
    if b"adsListAd" in body:
        print("-> [FUND] adsListAd-Struktur im Body")
    if status == 403:
        print("-> 403: Bot-Schutz aktiv. Header/Cookies noetig?")
    if status == 429:
        print("-> 429: Rate-Limit erreicht")
    time.sleep(delay)
    return status, ctype, body


def analyse_next_data(html):
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.DOTALL)
    if not m:
        chunks = re.findall(r'self\.__next_f\.push\(\[1,\s*"(.*?)"\]', html, re.DOTALL)
        print(f"\n== __NEXT_DATA__ nicht gefunden. {len(chunks)} next_f-Streaming-Chunks gefunden.")
        print("   Rekonstruktion: Chunks unescapen, aneinanderhaengen, JSON parsen.")
        return
    try:
        data = json.loads(m.group(1))
    except json.JSONDecodeError as e:
        print(f"\n== __NEXT_DATA__ gefunden, aber JSON unleserlich: {e}")
        return
    print("\n== __NEXT_DATA__ gefunden. Top-Level-Keys:")
    print("  " + ", ".join(list(data.keys())))
    found = []

    def walk(obj, path="", depth=0):
        if depth > 6 or len(found) >= 5:
            return
        if isinstance(obj, dict):
            keys = {k.lower() for k in obj}
            if any("price" in k for k in keys) and any(k in {"id", "adid", "advertid", "ad_id"} for k in keys):
                found.append(path)
            for k, v in obj.items():
                walk(v, f"{path}.{k}", depth + 1)
        elif isinstance(obj, list) and obj:
            walk(obj[0], f"{path}[0]", depth + 1)

    walk(data)
    if found:
        print("  Kandidaten-Pfade fuer Anzeigenobjekte:")
        for p in found:
            print(f"   - {p}")
    else:
        print("  Keine offensichtliche Anzeigenliste direkt im __NEXT_DATA__.")


def main():
    print("=" * 70)
    print("WILLHABEN ENDPOINT-DIAGNOSE | " + time.strftime("%Y-%m-%d %H:%M"))
    print("Nur oeffentliche GETs, kein Login, sequenziell, 1s Pause.")
    print("=" * 70)

    html_body = None
    for name, url in ENDPOINTS:
        status, _ctype, body = probe(name, url)
        if url == SEARCH_HTML and status == 200:
            html_body = body

    if html_body:
        analyse_next_data(html_body.decode("utf-8", "replace"))
    else:
        print("\nHTML-Suchseite nicht abrufbar - Bot-Schutz/Netzwerk pruefen.")

    print("\n" + "=" * 70)
    print("BEWERTUNG")
    print("=" * 70)
    print("1. Status 200 + application/json => bester Poller-Kandidat.")
    print("2. HTML mit __NEXT_DATA__/next_f => stabiler Fallback: normale")
    print("   Such-URL als Anfrage, Extraktion aus dem eingebetteten JSON.")
    print("3. 403/Fehler ueberall => Bot-Schutz: vollstaendigen Header-Satz")
    print("   (Accept-Language, Referer) + ggf. Cookies eines vorherigen")
    print("   Seitenaufrufs mitnehmen.")
    print("4. Nur sequenzielle Requests mit Jitter; parallel kann leer")
    print("   antworten (Community-Beobachtung).")
    return 0


if __name__ == "__main__":
    sys.exit(main())

from __future__ import annotations

import re

_URL_RE = re.compile(r"https?://\S+")


def clean_detail(text: str) -> str:
    """Query-Parameter aus URLs in Fehlertexten entfernen, Pfad bleibt sichtbar."""
    return _URL_RE.sub(lambda m: m.group(0).split("?")[0], str(text))


def run_selftest(cfg, api_check=None) -> dict[str, tuple[bool, str]]:
    """Selbsttest beim Start: config, API, ntfy. Ergebnis: Name -> (ok, detail)."""
    results: dict[str, tuple[bool, str]] = {}
    results["config"] = (True, f"{len(cfg.profiles)} Profile geladen") if cfg.profiles else (
        False, "keine Suchprofile in config.ini")
    if api_check is None:
        results["api"] = (True, "nicht geprüft")
    else:
        try:
            api_check()
            results["api"] = (True, "willhaben-API erreichbar")
        except Exception as exc:
            results["api"] = (False, clean_detail(f"API-Fehler: {exc}"))
    if cfg.ntfy_topic:
        results["ntfy"] = (True, f"Topic konfiguriert ({cfg.ntfy_topic})")
    else:
        results["ntfy"] = (True, "ntfy-Push aus (leer) - nur Windows-Toast; Topic im Tab Einstellungen eintragen")
    return results


def ampel(results: dict[str, tuple[bool, str]]) -> str:
    icons = {True: "🟢", False: "🔴"}
    return "  ".join(f"{icons[ok]} {name}: {detail}" for name, (ok, detail) in results.items())

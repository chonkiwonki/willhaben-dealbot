from __future__ import annotations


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
            results["api"] = (False, f"API-Fehler: {exc}")
    if cfg.ntfy_topic:
        results["ntfy"] = (True, f"Topic konfiguriert ({cfg.ntfy_topic})")
    else:
        results["ntfy"] = (False, "kein ntfy_topic gesetzt (nur Toast aktiv)")
    return results


def ampel(results: dict[str, tuple[bool, str]]) -> str:
    icons = {True: "🟢", False: "🔴"}
    return "  ".join(f"{icons[ok]} {name}: {detail}" for name, (ok, detail) in results.items())

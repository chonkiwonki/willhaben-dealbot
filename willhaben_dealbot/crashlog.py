"""Fruehester Crash-Handler: nur stdlib, ohne Projekt-Imports (damit er auch
bei Import-Fehlern greift). Schreibt Start-/Ende-Marker und jeden unbehandelten
Stacktrace in data/dealbot.log. Lauft der Prozess hart ab (Segfault, Kill),
fehlt der Ende-Marker - daran erkennt man den harten Absturz."""
from __future__ import annotations

import atexit
import os
import sys
import threading
import traceback
from datetime import datetime
from pathlib import Path

_installed = False
_log_path: Path | None = None


def crash_log_path() -> Path:
    """data/dealbot.log neben der exe (gefroren) bzw. im Repo-Root; Fallback %LOCALAPPDATA%."""
    if getattr(sys, "frozen", False):
        base = Path(sys.executable).resolve().parent
    else:
        base = Path(__file__).resolve().parent.parent
    candidates = [base / "data"]
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        candidates.append(Path(local_app) / "WillhabenDealbot" / "data")
    for candidate in candidates:
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            probe = candidate / ".write_test"
            with open(probe, "w", encoding="utf-8") as fh:
                fh.write("ok")
            probe.unlink(missing_ok=True)
            return candidate / "dealbot.log"
        except OSError:
            continue
    return base / "dealbot.log"


def _append(line: str) -> None:
    if _log_path is None:
        return
    try:
        with open(_log_path, "a", encoding="utf-8") as fh:
            fh.write(line)
    except OSError:
        pass


def _stamp() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def install_crash_handler(log_path: Path | None = None) -> Path:
    """Installiert sys.excepthook + threading.excepthook (idempotent). Gibt den Log-Pfad zurueck."""
    global _installed, _log_path
    if _installed:
        return _log_path  # type: ignore[return-value]
    _log_path = Path(log_path) if log_path else crash_log_path()
    _installed = True
    try:
        _log_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    _append(f"\n{_stamp()} === START willhaben-dealbot (python {sys.version.split()[0]}, "
            f"frozen={getattr(sys, 'frozen', False)}) ===\n")

    def hook(exc_type, exc, tb):
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        _append(f"{_stamp()} UNBEHANDELTER FEHLER:\n{text}\n")
        try:
            import logging
            logging.getLogger("willhaben_dealbot").error("UNBEHANDELTER FEHLER:\n" + text)
        except Exception:
            pass
        try:
            import tkinter.messagebox as mb
            mb.showerror("willhaben-dealbot — Fehler",
                         f"{exc_type.__name__}: {exc}\n\nDetails siehe {_log_path}")
        except Exception:
            pass

    sys.excepthook = hook
    threading.excepthook = lambda args: hook(args.exc_type, args.exc_value, args.exc_traceback)

    def _clean_exit():
        _append(f"{_stamp()} === SAUBERES ENDE ===\n")

    atexit.register(_clean_exit)
    return _log_path

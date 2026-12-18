from __future__ import annotations

import argparse
import logging
import logging.handlers
import random
import sys
import time
from pathlib import Path

from . import db as db_module
from .api import search_ads, search_ads_paged
from .config import PROGRAM_DIR, load_config, resolve_data_dir
from .monitor import run_once
from .notify import MultiNotifier, Notifier, NtfyNotifier, WindowsToastNotifier, format_price

log = logging.getLogger("willhaben_dealbot")

DEFAULT_CONFIG = PROGRAM_DIR / "config.ini"
def default_log_file() -> Path:
    try:
        return resolve_data_dir() / "dealbot.log"
    except RuntimeError:
        return PROGRAM_DIR / "dealbot.log"
LOG_MAX_BYTES = 5 * 1024 * 1024
LOG_BACKUPS = 3


def setup_logging(verbose: bool = False, log_file: Path | None = None) -> None:
    if log_file is None:
        log_file = default_log_file()
    handlers: list = [logging.StreamHandler(sys.stderr)]
    try:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.handlers.RotatingFileHandler(
            log_file, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8"))
    except OSError:
        pass
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s",
                        handlers=handlers, force=True)


def _resolve_db_path(cfg, args) -> str:
    db_path = getattr(args, "db", None) or cfg.db_path
    path = Path(db_path)
    if not path.is_absolute():
        try:
            path = resolve_data_dir() / path.name
        except RuntimeError as exc:
            log.warning("⚠️ %s - DB landet im Programmordner.", exc)
            path = PROGRAM_DIR / path.name
    return str(path)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="willhaben-dealbot",
        description="Überwacht willhaben.at-Suchen und meldet neue Anzeigen sowie Preissenkungen (Toast/ntfy).",
    )
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help="Pfad zur config.ini")
    parser.add_argument("--db", default=None, help="Pfad zur SQLite-Datenbank (Standard: db_path aus config.ini)")
    parser.add_argument("--verbose", "-v", action="store_true", help="Ausführliche Log-Ausgabe")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="Überwachung starten")
    run.add_argument("--once", action="store_true", help="Nur einen einzigen Prüfdurchlauf ausführen")

    sub.add_parser("test-notify", help="Testnachricht über alle aktiven Kanäle senden")
    sub.add_parser("list", help="Gespeicherte Anzeigen anzeigen")
    sub.add_parser("recalc-medians", help="Mediane aus gültigen Anzeigen (Preis > 0) neu berechnen")
    return parser


def _make_notifier(cfg) -> MultiNotifier | None:
    if not cfg.notify_enabled:
        log.info("Benachrichtigungen deaktiviert (notify_enabled = nein) - Treffer werden nur protokolliert.")
        return None
    notifiers: list[Notifier] = []
    if cfg.ntfy_topic:
        notifiers.append(NtfyNotifier(cfg.ntfy_topic))
    notifiers.append(WindowsToastNotifier(sound=cfg.sound_enabled))
    if not notifiers:
        log.warning("Kein Benachrichtigungskanal konfiguriert (ntfy_topic fehlt) - Treffer werden nur protokolliert.")
        return None
    return MultiNotifier(notifiers)


def cmd_run(cfg, args) -> int:
    conn = db_module.connect(_resolve_db_path(cfg, args))
    notifier = _make_notifier(cfg)
    if not cfg.profiles:
        log.error("Keine Suchprofile in config.ini gefunden (Abschnitte [search:...]).")
        return 2
    try:
        while True:
            between = None if getattr(args, "once", False) else (lambda: time.sleep(random.uniform(0, 60)))
            warnings: list[str] = []
            results = run_once(cfg, conn, search_ads, notifier=notifier, between_profiles=between,
                               warnings=warnings,
                               progress_cb=lambda p, d, t: log.info("Profil %s: Warm-up läuft... %d/%d", p, d, t),
                               paged_search_fn=lambda p, cb, m: search_ads_paged(p, max_ads=m, progress=cb))
            for warning in warnings:
                log.warning("⚠️ %s", warning)
            for profile_name, hits in results.items():
                for hit in hits:
                    score = f" | Deal-Score {hit.deal_score:.0f}%" if hit.deal_score is not None else ""
                    if hit.kind == "price_drop":
                        log.info("[%s] Preissenkung: %s -> %s (vorher %s)%s",
                                 profile_name, hit.ad.title, format_price(hit.ad.price), format_price(hit.old_price), score)
                    else:
                        log.info("[%s] Neue Anzeige: %s (%s)%s", profile_name, hit.ad.title, format_price(hit.ad.price), score)
                if not hits:
                    log.info("[%s] keine neuen Treffer", profile_name)
            if getattr(args, "once", False):
                return 0
            jitter = random.uniform(0, 60)
            log.info("Nächster Durchlauf in %d Sekunden (+ Jitter %.0f s, Strg+C zum Beenden).",
                     cfg.min_interval_seconds, jitter)
            time.sleep(cfg.min_interval_seconds + jitter)
    except KeyboardInterrupt:
        log.info("Beendet durch Strg+C.")
        return 0


def cmd_test_notify(cfg, args) -> int:
    notifier = _make_notifier(cfg)
    if notifier is None:
        if not cfg.notify_enabled:
            log.error("Benachrichtigungen sind aus (notify_enabled = nein in config.ini).")
        else:
            log.error("Kein Kanal konfiguriert (ntfy_topic in config.ini).")
        return 2
    ok = notifier.send_message("✅ willhaben-dealbot: Benachrichtigungs-Test OK!")
    log.info("Testnachricht gesendet: %s", "OK" if ok else "FEHLER")
    return 0 if ok else 1


def cmd_list(cfg, args) -> int:
    conn = db_module.connect(_resolve_db_path(cfg, args))
    rows = db_module.list_ads(conn)
    if not rows:
        print("Noch keine Anzeigen gespeichert.")
        return 0
    for row in rows:
        print(f"[{row['profile']}] {row['title']} | {format_price(row['price'])} "
              f"(zuletzt gesehen: {format_price(row['last_price'])}) | {row['ad_id']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    setup_logging(verbose=args.verbose)
    try:
        cfg = load_config(args.config)
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.command == "run":
        return cmd_run(cfg, args)
    if args.command == "test-notify":
        return cmd_test_notify(cfg, args)
    if args.command == "list":
        return cmd_list(cfg, args)
    if args.command == "recalc-medians":
        from .monitor import recompute_price_stats
        conn = db_module.connect(_resolve_db_path(cfg, args))
        for name, (old, new) in recompute_price_stats(conn, db_module.utcnow()).items():
            print(f"[{name}] Median vorher: {old} -> nachher: {new}")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

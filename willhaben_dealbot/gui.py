from __future__ import annotations

import queue
import random
import threading
import webbrowser
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import db as db_module
from .api import Ad, search_ads, search_ads_paged
from .cli import setup_logging
from .config import (
    BUNDESLAENDER,
    PAYLIVERY_MODES,
    PROGRAM_DIR,
    Config,
    SearchProfile,
    bundled_file,
    load_config,
    resolve_data_dir,
    save_config,
    seed_config_from_example,
    validate_config,
)
from .monitor import buy_probability, calibration_hint, median_trend, run_once
from .notify import (
    ICON_PATH,
    AcousticAlert,
    MultiNotifier,
    Notifier,
    NtfyNotifier,
    WindowsToastNotifier,
    flash_window,
    vienna_now,
)
from .selftest import ampel, run_selftest

try:
    from tkinter import ttk

    import customtkinter as ctk
except ImportError:
    ctk = None  # type: ignore[assignment]
    ttk = None  # type: ignore[assignment]

LOG_MAX_LINES = 200
DEFAULT_CONFIG = PROGRAM_DIR / "config.ini"
try:
    from ._version import VERSION as _V  # wird vom CI aus dem Tag generiert
    VERSION = _V
except Exception:
    VERSION = "3.8.1"  # Fallback (Auto-Update-Check vergleicht damit)


def deal_row_visible(row: dict, min_score: float | None, profile_filter: str, search: str,
                     only_deals: bool = False, min_profit: float = 30.0) -> bool:
    """Sichtbarkeit einer Deal-Zeile. min_score=None (leeres Feld) = ALLE Scores zeigen,
    auch negative (ueber Median) - sonst waeren gefundene Items unsichtbar."""
    if row.get("gone"):
        return True  # "nicht mehr verfügbar" immer anzeigen (grau), nie filtern
    if only_deals:
        is_deal = (row["score_val"] is not None and row["score_val"] >= 30) or                   (row["gewinn_val"] is not None and row["gewinn_val"] >= min_profit)
        if not is_deal:
            return False
    if profile_filter != "Alle" and row["profil"] != profile_filter:
        return False
    if min_score is not None and row["score_val"] is not None and row["score_val"] < min_score:
        return False
    return not (search and search not in row["titel"].lower())


def row_is_today(row: dict, today_prefix: str | None) -> bool:
    return not today_prefix or row.get("zeit", "").startswith(today_prefix)


class QueueNotifier:
    def __init__(self, out_queue: queue.Queue, notifier: MultiNotifier | None):
        self.out_queue = out_queue
        self.notifier = notifier

    def notify(self, hit) -> bool:
        self.out_queue.put(("alert", hit))
        if self.notifier is not None:
            try:
                return self.notifier.notify(hit)
            except Exception as exc:
                self.out_queue.put(("log", f"Benachrichtigungs-Fehler: {exc}"))
        return False

    def send_message(self, text: str) -> bool:
        self.out_queue.put(("log", text))
        if self.notifier is not None and hasattr(self.notifier, "send_message"):
            try:
                return bool(self.notifier.send_message(text))
            except Exception as exc:
                self.out_queue.put(("log", f"Benachrichtigungs-Fehler: {exc}"))
        return False


class MonitorThread(threading.Thread):
    def __init__(self, cfg: Config, db_path: str, out_queue: queue.Queue,
                 notifier: MultiNotifier | None):
        super().__init__(daemon=True)
        self.cfg = cfg
        self.db_path = db_path
        self.out_queue = out_queue
        self.notifier = notifier
        self.stop_event = threading.Event()

    def run(self):
        conn = db_module.connect(self.db_path)
        notifier = QueueNotifier(self.out_queue, self.notifier)
        self.out_queue.put(("status", "läuft"))
        try:
            conn = db_module.connect(self.db_path)
        except Exception as exc:
            self.out_queue.put(("log", f"DB-Fehler im Monitor-Thread: {exc}"))
            self.out_queue.put(("status", "gestoppt"))
            return
        while not self.stop_event.is_set():
            try:
                warnings: list[str] = []
                gone_ids: list = []
                results = run_once(self.cfg, conn, search_ads, notifier=notifier, now=None,
                                   gone_ids=gone_ids,
                                   between_profiles=lambda: self._sleep_jitter(), warnings=warnings,
                                   progress_cb=lambda p, d, t: self.out_queue.put(
                                       ("log", f"Profil {p}: Warm-up läuft... {d}/{t}")),
                                   paged_search_fn=lambda p, cb, m: search_ads_paged(p, max_ads=m, progress=cb))
                for warning in warnings:
                    self.out_queue.put(("log", f"⚠️ {warning}"))
                for ad_id in gone_ids:
                    self.out_queue.put(("gone", ad_id))
                for profile_name, hits in results.items():
                    for hit in hits:
                        self.out_queue.put(("hit", hit))
                        self.out_queue.put(("log", f"[{profile_name}] {hit.kind}: {hit.ad.title}"))
            except Exception as exc:
                self.out_queue.put(("log", f"Fehler: {exc}"))
            interval = self.cfg.min_interval_seconds + random.uniform(0, 60)
            self.out_queue.put(("next", interval))
            self.stop_event.wait(interval)
        conn.close()
        self.out_queue.put(("status", "gestoppt"))

    def _sleep_jitter(self):
        self.stop_event.wait(random.uniform(0, 60))

    def stop(self):
        self.stop_event.set()


class DealbotApp(ctk.CTk if ctk else object):  # type: ignore[misc]  # Basisklasse ist Laufzeit- abhaengig
    def __init__(self, config_path: str | Path = DEFAULT_CONFIG):
        super().__init__()
        self.config_path = Path(config_path)
        self.cfg: Config | None = None
        self.thread: MonitorThread | None = None
        self.out_queue: queue.Queue = queue.Queue()
        self.countdown = 0
        self.tray_icon = None
        self._tray_running = False

        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")
        self.title("willhaben-dealbot")
        self.geometry("1100x700")
        self.minsize(1024, 640)
        try:
            self.iconbitmap(str(bundled_file("icon.ico")))
        except Exception:
            pass
        self.header_font = ctk.CTkFont(size=20, weight="bold")
        self.mono_font = ctk.CTkFont(family="Consolas", size=11)
        self.base_font = ctk.CTkFont(size=13)

        if not self.config_path.is_file():
            seed_config_from_example(self.config_path)  # Erststart: 8 Fertigprofile, alle deaktiviert
        self._load_and_build()

    def _load_and_build(self, cfg: Config | None = None):
        self.cfg = cfg or load_config(self.config_path)
        db_path = self._resolve_db_path()
        self.conn = db_module.connect(db_path)
        notifiers: list[Notifier] = []
        self.ntfy = None
        if self.cfg.ntfy_topic:
            try:
                self.ntfy = NtfyNotifier(self.cfg.ntfy_topic)
                notifiers.append(self.ntfy)
            except ValueError:
                self.ntfy = None
        self.toast = WindowsToastNotifier(sound=self.cfg.sound_enabled)
        if self.cfg.notify_enabled:
            notifiers.append(self.toast)
        self.notifier = MultiNotifier(notifiers) if (notifiers and self.cfg.notify_enabled) else None
        self.acoustic = AcousticAlert(enabled=self.cfg.sound_enabled, volume=self.cfg.sound_volume)
        self._build_widgets()
        self._bind_shortcuts()
        self._restore_geometry()
        theme = db_module.get_state(self.conn, "theme") if hasattr(self, "conn") else None
        if theme in ("System", "dunkel", "hell"):
            self.theme_var.set(theme)
            ctk.set_appearance_mode({"System": "system", "dunkel": "dark", "hell": "light"}[theme])
        else:
            ctk.set_appearance_mode("system")  # Default: Windows-Theme folgen
        for problem in validate_config(self.cfg):
            self._log(f"⚠️ Config: {problem}")
        self._load_recent_deals()
        self._poll_queue()
        threading.Thread(target=self._check_update, daemon=True).start()

    def _check_update(self):
        """Prueft GitHub auf neuere Release-Version (read-only, nie blockierend)."""
        import json as _json
        import urllib.request as _rq
        try:
            req = _rq.Request("https://api.github.com/repos/chonkiwonki/willhaben-dealbot/releases/latest",
                              headers={"User-Agent": "willhaben-dealbot/1.0"})
            with _rq.urlopen(req, timeout=10) as r:
                latest = _json.load(r)["tag_name"].lstrip("v")
            current = VERSION
            def key(v):
                return tuple(int(x) for x in v.split(".") if x.isdigit())
            if key(latest) > key(current):
                self.out_queue.put(("log",
                    f"🆕 Neue Version v{latest} verfügbar: https://github.com/chonkiwonki/willhaben-dealbot/releases/tag/v{latest}"))
        except Exception:
            pass  # offline/Fehler -> ignorieren
        self._tick_countdown()
        self._run_selftest()
        self._setup_tray()

    ACCENT = "#1f6feb"

    def _build_widgets(self):
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(1, weight=1)

        sidebar = ctk.CTkFrame(self, width=220, corner_radius=0, fg_color="#171717")
        sidebar.grid(row=0, column=0, rowspan=2, sticky="nsew")
        sidebar.grid_propagate(False)
        logo_frame = ctk.CTkFrame(sidebar, fg_color="transparent")
        logo_frame.pack(pady=(20, 2), padx=18, anchor="w")
        try:
            from PIL import Image
            logo = Image.open(str(bundled_file("icon.ico")))
            logo.load()
            self._logo_img = ctk.CTkImage(light_image=logo, size=(40, 40))
            ctk.CTkLabel(logo_frame, text="", image=self._logo_img).pack(side="left", padx=(0, 10))
        except Exception:
            pass
        ctk.CTkLabel(logo_frame, text="dealbot", font=ctk.CTkFont(size=26, weight="bold")
                     ).pack(side="left")
        ctk.CTkLabel(sidebar, text="willhaben Preis-Monitor", font=ctk.CTkFont(size=11),
                     text_color="#777777").pack(padx=18, anchor="w", pady=(0, 14))
        self.nav_buttons = {}
        for key, label in [("deals", "📊  Deals"), ("profiles", "🔍  Suchprofile"),
                           ("portfolio", "💰  Portfolio"), ("stats", "📈  Statistik"),
                           ("settings", "⚙️  Einstellungen")]:
            btn = ctk.CTkButton(sidebar, text=label, width=188, height=42, corner_radius=8,
                                fg_color="transparent", hover_color="#2b2b2b",
                                font=self.base_font, anchor="w",
                                command=lambda k=key: self._show_tab(k))
            btn.pack(pady=3, padx=14)
            self.nav_buttons[key] = btn

        header = ctk.CTkFrame(self, height=64, corner_radius=0, fg_color="transparent")
        header.grid(row=0, column=1, sticky="ew", padx=16, pady=(12, 4))
        header.grid_columnconfigure(1, weight=1)
        header.grid_rowconfigure(0, weight=1)
        self.start_btn = ctk.CTkButton(header, text="▶  Start", width=120, height=38, corner_radius=10,
                                       fg_color=self.ACCENT, hover_color="#3b82f6",
                                       font=ctk.CTkFont(size=14, weight="bold"),
                                       command=self.toggle_monitoring)
        self.start_btn.grid(row=0, column=0, sticky="w", padx=(0, 14), pady=13)  # vertikal zentriert in 64px-Zeile
        self.status_label = ctk.CTkLabel(header, text="● gestoppt",
                                         font=ctk.CTkFont(size=16, weight="bold"),
                                         text_color="#ff5f57")
        self.status_label.place(x=150, rely=0.5, anchor="w")  # direkt neben Start, gleiche Höhe
        self.next_label = ctk.CTkLabel(header, text="", font=ctk.CTkFont(size=11),
                                       text_color="#999999")
        self.next_label.place(x=150, rely=0.5, y=22, anchor="w")
        ctk.CTkButton(header, text="↺ Reset", width=90, height=38, corner_radius=10,
                      fg_color="transparent", hover_color="#3a3a3a",
                      text_color="#ff5f57", font=ctk.CTkFont(size=13),
                      command=self._full_reset).grid(row=0, column=2, sticky="e", pady=13)

        self.content = ctk.CTkFrame(self, corner_radius=12)
        self.content.grid(row=1, column=1, sticky="nsew", padx=16, pady=8)
        self.content.grid_columnconfigure(0, weight=1)
        self.content.grid_rowconfigure(0, weight=1)
        self.tab_deals = ctk.CTkFrame(self.content, corner_radius=12, fg_color="transparent")
        self.tab_profiles = ctk.CTkFrame(self.content, corner_radius=12, fg_color="transparent")
        self.tab_stats = ctk.CTkFrame(self.content, corner_radius=12, fg_color="transparent")
        self.tab_settings = ctk.CTkFrame(self.content, corner_radius=12, fg_color="transparent")
        self.tab_portfolio = ctk.CTkFrame(self.content, corner_radius=12, fg_color="transparent")
        for frame in (self.tab_deals, self.tab_profiles, self.tab_portfolio, self.tab_stats, self.tab_settings):
            frame.grid(row=0, column=0, sticky="nsew")
        self._build_deals_tab()
        self._build_profiles_tab()
        self._build_portfolio_tab()
        self._build_stats_tab()
        self._build_settings_tab()
        self._show_tab("deals")

        footer = ctk.CTkFrame(self, height=32, corner_radius=0, fg_color="#171717")
        footer.grid(row=2, column=0, columnspan=2, sticky="ew")
        self.ampel_label = ctk.CTkLabel(footer, text="Selbsttest läuft ...", anchor="w",
                                        font=ctk.CTkFont(size=11), text_color="#aaaaaa")
        self.ampel_label.pack(side="left", padx=14)
        self.version_label = ctk.CTkLabel(footer, text=f"v{VERSION}", anchor="e",
                                          font=ctk.CTkFont(size=11, weight="bold"),
                                          text_color="#1f6feb")
        self.version_label.pack(side="right", padx=14)

    def _build_settings_tab(self):
        ctk.CTkLabel(self.tab_settings, text="Einstellungen & Diagnose",
                     font=ctk.CTkFont(size=16, weight="bold")).pack(anchor="w", padx=14, pady=(14, 10))
        scroll = ctk.CTkScrollableFrame(self.tab_settings)
        scroll.pack(fill="both", expand=True, padx=6, pady=(0, 6))
        self.notify_var = ctk.BooleanVar(value=self.cfg.notify_enabled)
        ctk.CTkCheckBox(scroll, text="\U0001f514 Toast/ntfy-Benachrichtigungen bei Deals (Liste zeigt alle Deals sowieso)",
                        variable=self.notify_var, command=self._save_settings,
                        font=self.base_font).pack(anchor="w", padx=16, pady=6)
        self.scam_var = ctk.BooleanVar(value=self.cfg.scam_check_enabled)
        ctk.CTkCheckBox(scroll, text="⚠️ Scam-/Risiko-Warnung bei Anzeigen (Preis weit unter Median, Rotflaggen)",
                        variable=self.scam_var, command=self._save_settings,
                        font=self.base_font).pack(anchor="w", padx=16, pady=6)
        self.sound_var = ctk.BooleanVar(value=self.cfg.sound_enabled)
        ctk.CTkCheckBox(scroll, text="🔊 Akustik-Alert bei Deals (Windows-Systemsound)",
                        variable=self.sound_var, command=self._save_settings,
                        font=self.base_font).pack(anchor="w", padx=16, pady=6)
        ctk.CTkLabel(scroll, text="Lautstärke über die Windows-Lautstärke.",
                     font=ctk.CTkFont(size=11), text_color="#888888").pack(anchor="w", padx=16)
        ctk.CTkFrame(scroll, height=1, fg_color="#333333").pack(fill="x", padx=14, pady=14)
        ctk.CTkLabel(scroll, text="ntfy.sh Topic (Push aufs Handy, leer = aus):",
                     font=self.base_font).pack(anchor="w", padx=16)
        self.ntfy_entry = ctk.CTkEntry(scroll, width=320, height=30, corner_radius=6,
                                       placeholder_text="z. B. willhaben-dana-x7k2p")
        self.ntfy_entry.insert(0, self.cfg.ntfy_topic)
        self.ntfy_entry.pack(anchor="w", padx=16, pady=(2, 4))
        ctk.CTkButton(scroll, text="Topic speichern", height=30, corner_radius=8,
                      command=self._save_settings).pack(anchor="w", padx=16, pady=(0, 10))
        ctk.CTkFrame(scroll, height=1, fg_color="#333333").pack(fill="x", padx=14, pady=14)
        ctk.CTkFrame(scroll, height=1, fg_color="#333333").pack(fill="x", padx=14, pady=14)
        ctk.CTkLabel(scroll, text="Netto-Gewinn-Alarm (Ranking in EUR statt %):",
                     font=ctk.CTkFont(size=13, weight="bold")).pack(anchor="w", padx=14)
        profit_row = ctk.CTkFrame(scroll, fg_color="transparent")
        profit_row.pack(anchor="w", padx=16, pady=8)
        self.profit_entries = {}
        for label, key in [("Verhandlungsrabatt beim Wiederverkauf (%):", "resale_negotiation_discount_percent"),
                           ("Fahrt-/Aufwandspauschale (EUR):", "travel_flat_cost_eur"),
                           ("Alarm ab erwartetem Gewinn (EUR):", "min_expected_profit_eur")]:
            ctk.CTkLabel(profit_row, text=label, font=self.base_font).pack(side="left", padx=(0, 4))
            e = ctk.CTkEntry(profit_row, width=60, height=28, corner_radius=6)
            e.pack(side="left", padx=(0, 12))
            self.profit_entries[key] = e
        self.profit_entries["resale_negotiation_discount_percent"].insert(0, str(self.cfg.resale_negotiation_discount_percent))
        self.profit_entries["travel_flat_cost_eur"].insert(0, str(self.cfg.travel_flat_cost_eur))
        self.profit_entries["min_expected_profit_eur"].insert(0, str(self.cfg.min_expected_profit_eur))
        ctk.CTkButton(scroll, text="Gewinn-Einstellungen speichern", height=30, corner_radius=8,
                      command=self._save_settings).pack(anchor="w", padx=16, pady=(0, 10))
        ctk.CTkFrame(scroll, height=1, fg_color="#333333").pack(fill="x", padx=14, pady=14)
        ctk.CTkLabel(scroll, text="Globale Filter (gelten fuer alle Profile, ab naechstem Scan):",
                     font=ctk.CTkFont(size=13, weight="bold")).pack(anchor="w", padx=14)
        filter_row = ctk.CTkFrame(scroll, fg_color="transparent")
        filter_row.pack(anchor="w", padx=16, pady=8)
        ctk.CTkLabel(filter_row, text="Bundesland:", font=self.base_font).pack(side="left", padx=(0, 6))
        self.filter_bl_var = ctk.StringVar(value=self.cfg.filter_bundesland or "Alle")
        ctk.CTkOptionMenu(filter_row, values=BUNDESLAENDER, variable=self.filter_bl_var,
                          command=lambda _: self._save_settings()).pack(side="left", padx=4)
        ctk.CTkLabel(filter_row, text="PayLivery:", font=self.base_font).pack(side="left", padx=(16, 6))
        self.filter_pay_var = ctk.StringVar(value=self.cfg.filter_paylivery or "egal")
        ctk.CTkOptionMenu(filter_row, values=PAYLIVERY_MODES, variable=self.filter_pay_var,
                          command=lambda _: self._save_settings()).pack(side="left", padx=4)
        ctk.CTkFrame(scroll, height=1, fg_color="#333333").pack(fill="x", padx=14, pady=14)
        ctk.CTkLabel(scroll, text="Benachrichtigungen testen",
                     font=ctk.CTkFont(size=13, weight="bold")).pack(anchor="w", padx=14)
        btns = ctk.CTkFrame(scroll, fg_color="transparent")
        btns.pack(anchor="w", padx=14, pady=8)
        ctk.CTkButton(btns, text="🪟 Toast-Test", height=36, corner_radius=10,
                      command=lambda: self._test_channel(self.toast, "Windows-Toast")).pack(side="left", padx=4)
        ctk.CTkButton(btns, text="📣 ntfy-Test", height=36, corner_radius=10,
                      command=lambda: self._test_channel(self.ntfy, "ntfy")).pack(side="left", padx=4)
        ctk.CTkButton(btns, text="📋 Diagnose kopieren (letzte 100 Log-Zeilen)", height=36,
                      corner_radius=10, command=self.copy_diagnosis).pack(side="left", padx=4)
        ctk.CTkFrame(scroll, height=1, fg_color="#333333").pack(fill="x", padx=14, pady=14)
        ctk.CTkLabel(scroll, text="Darstellung & Daten", font=ctk.CTkFont(size=13, weight="bold")).pack(anchor="w", padx=14)
        theme_row = ctk.CTkFrame(scroll, fg_color="transparent")
        theme_row.pack(anchor="w", padx=16, pady=8)
        ctk.CTkLabel(theme_row, text="Theme:", font=self.base_font).pack(side="left", padx=(0, 6))
        self.theme_var = ctk.StringVar(value="System")
        ctk.CTkOptionMenu(theme_row, values=["System", "dunkel", "hell"], variable=self.theme_var,
                          command=self._switch_theme).pack(side="left", padx=4)
        ctk.CTkButton(theme_row, text="💾 DB-Backup speichern", height=30, corner_radius=8,
                      command=self.backup_database).pack(side="left", padx=12)

    def _show_tab(self, key):
        frames = {"deals": self.tab_deals, "profiles": self.tab_profiles,
                  "portfolio": self.tab_portfolio, "stats": self.tab_stats,
                  "settings": self.tab_settings}
        for name, frame in frames.items():
            if name == key:
                frame.grid()
            else:
                frame.grid_remove()
        for name, btn in self.nav_buttons.items():
            btn.configure(fg_color="#1f6feb" if name == key else "transparent")
        if key == "stats":
            try:
                self._refresh_stats()          # sofort aktualisieren beim Wechsel
                self.after(120, self._refresh_stats)  # nochmal nach Layout (anti "Ecke")
            except Exception as exc:
                self._log(f"⚠️ Statistik konnte nicht aktualisiert werden: {exc}")
        if key == "portfolio":
            self._refresh_portfolio()

    def _style_tree(self, tree):
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("Treeview", background="#2b2b2b", foreground="#e0e0e0",
                        fieldbackground="#2b2b2b", rowheight=26, font=("Segoe UI", 11))
        style.configure("Treeview.Heading", background="#1f6feb", foreground="#ffffff",
                        font=("Segoe UI", 11, "bold"))
        style.map("Treeview", background=[("selected", "#1f6feb")])
        if tree is not None:
            tree.tag_configure("profit", foreground="#30d158")

    def _build_deals_tab(self):
        self._style_tree(None)
        self.tab_deals.grid_columnconfigure(0, weight=1)
        self.tab_deals.grid_rowconfigure(2, weight=3)
        self.tab_deals.grid_rowconfigure(4, weight=1)
        self._deal_rows = []          # alle Deals: dict(zeit, titel, profil, preis, score, fb, url, hit)
        self._render_pending = False
        self._sort_col = "zeit"
        self._sort_reverse = True

        filter_bar = ctk.CTkFrame(self.tab_deals, fg_color="transparent")
        filter_bar.grid(row=0, column=0, sticky="ew", padx=8, pady=(8, 0))
        filter_bar2 = ctk.CTkFrame(self.tab_deals, fg_color="transparent")
        filter_bar2.grid(row=1, column=0, sticky="ew", padx=8, pady=(2, 0))  # kleiner Abstand zur ersten Zeile
        ctk.CTkLabel(filter_bar, text="Filter:", font=self.base_font).pack(side="left", padx=(0, 12))
        profile_names = ["Alle"] + [p.name for p in self.cfg.profiles]
        self.filter_profile_var = ctk.StringVar(value="Alle")
        ctk.CTkOptionMenu(filter_bar, values=profile_names, variable=self.filter_profile_var,
                          width=140, command=lambda _: self._render_deals()).pack(side="left", padx=12)
        ctk.CTkLabel(filter_bar, text="Score ab %:", font=self.base_font).pack(side="left", padx=(24, 6))
        self.filter_score_entry = ctk.CTkEntry(filter_bar, width=60, placeholder_text="0")
        self.filter_score_entry.pack(side="left", padx=4)
        self.filter_score_entry.bind("<KeyRelease>", lambda _: self._render_deals())
        ctk.CTkLabel(filter_bar, text="Suche:", font=self.base_font).pack(side="left", padx=(24, 6))
        self.filter_search_entry = ctk.CTkEntry(filter_bar, width=160, placeholder_text="Titel ...")
        self.filter_search_entry.bind("<KeyRelease>", lambda _: self._render_deals())
        self.filter_search_entry.pack(side="left", padx=2)
        self.filter_search_entry.bind("<Return>", lambda _: self._render_deals())
        ctk.CTkButton(filter_bar, text="📄 CSV", height=28, width=70, corner_radius=8,
                      command=self.export_csv).pack(side="right", padx=4)


        table_frame = ctk.CTkFrame(self.tab_deals, corner_radius=10)
        table_frame.grid(row=2, column=0, sticky="nsew", padx=8, pady=4)
        table_frame.grid_columnconfigure(0, weight=1)
        table_frame.grid_rowconfigure(0, weight=1)
        columns = ("zeit", "online", "titel", "preis", "score", "gewinn", "kauf", "risiko", "fb")
        self.deal_tree = ttk.Treeview(table_frame, columns=columns, show="headings")
        for col, text, width in [("zeit", "Zeit", 100), ("online", "Online", 80), ("titel", "Titel", 240), ("preis", "Preis", 85),
                                 ("score", "Score", 70), ("gewinn", "Gewinn", 95),
                                 ("kauf", "Kauf %", 65), ("risiko", "Risiko", 70), ("fb", "Notes", 80)]:
            self.deal_tree.heading(col, text=text, command=lambda c=col: self._sort_deals(c))
            self._deal_col_widths = getattr(self, "_deal_col_widths", {})
            self._deal_col_widths[col] = width
            self.deal_tree.column(col, width=width, anchor="w",
                                  stretch=(col == "titel"))  # Titel dehnt sich proportional
        scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=self.deal_tree.yview)
        self.deal_tree.configure(yscrollcommand=scrollbar.set)
        self.deal_tree.grid(row=0, column=0, sticky="nsew", padx=(6, 0), pady=6)
        scrollbar.grid(row=0, column=1, sticky="ns", pady=6, padx=(0, 6))
        self.deal_tree.tag_configure("profit", foreground="#30d158")
        self.deal_tree.tag_configure("risk", foreground="#ff5f57")
        self.deal_tree.tag_configure("gone", foreground="#777777")
        self.deal_tree.tag_configure("fresh", foreground="#30d158")
        self.deal_tree.tag_configure("dup", foreground="#777777")
        self.active_filter_label = ctk.CTkLabel(filter_bar2, text="", font=ctk.CTkFont(size=11),
                                                text_color="#ffcc66")
        self.active_filter_label.pack(side="left", padx=8)
        self.only_deals_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(filter_bar2, text="Nur Deals", variable=self.only_deals_var,
                        command=self._render_deals, font=self.base_font).pack(side="left", padx=10)
        ctk.CTkButton(filter_bar2, text="Filter", height=28, width=90, corner_radius=8,
                      command=lambda: self._show_tab("settings")).pack(side="left", padx=4)
        for label, fn in [("Heute", self._quick_today), ("PayLivery ✓", self._quick_paylivery),
                          ("Score ≥ 30", self._quick_score30)]:
            ctk.CTkButton(filter_bar2, text=label, height=28, width=95, corner_radius=8,
                          fg_color="transparent", border_width=1, command=fn).pack(side="left", padx=3)
        self._build_column_menu(filter_bar2)  # erst nach deal_tree-Erzeugung
        self.deal_tree.bind("<Double-1>", self._open_selected_ad)
        self.deal_tree.bind("<Button-3>", self._on_row_rightclick)
        self.deal_urls = {}
        ctk.CTkLabel(self.tab_deals, text="Log (letzte Meldungen):",
                     font=self.base_font).grid(row=3, column=0, sticky="w", padx=10, pady=(4, 0))
        self.log_box = ctk.CTkTextbox(self.tab_deals, font=self.mono_font, corner_radius=10)
        self.log_box.grid(row=4, column=0, sticky="nsew", padx=8, pady=(2, 8))
        self.log_box.configure(state="disabled")

    def _sort_deals(self, col):
        if self._sort_col == col:
            self._sort_reverse = not self._sort_reverse
        else:
            self._sort_col = col
            self._sort_reverse = col == "zeit"
        self._render_deals()

    def _load_recent_deals(self, limit: int = 200, max_age_hours: int = 24):
        """Beim Start nur AKTIVE Anzeigen laden: Events der letzten 24h, deren Anzeige
        noch in der DB mit frischem last_seen existiert (alte/abgelaufene bleiben draußen)."""
        cutoff = (db_module.utcnow() - timedelta(hours=max_age_hours)).isoformat()
        rows = self.conn.execute(
            "SELECT e.ad_id, e.profile, e.kind, e.price, e.old_price, e.created_at, a.title,"
            " a.bundesland, a.paylivery, COALESCE(a.created, a.first_seen) AS created, a.url FROM events e"
            " JOIN ads a ON a.ad_id = e.ad_id"
            " WHERE e.kind IN ('new','price_drop') AND e.created_at >= ?"
            " AND a.last_seen >= ? AND a.title IS NOT NULL"
            " ORDER BY e.created_at DESC LIMIT ?",
            (cutoff, cutoff, limit)).fetchall()
        for r in reversed(rows):
            try:
                ts = datetime.fromisoformat(r["created_at"])
                zeit = ts.astimezone().strftime("%d.%m. %H:%M")
            except (ValueError, TypeError):
                zeit = ""
            price = r["price"]
            gone = r["kind"] == "gone"
            # Score/Gewinn beim Laden neu berechnen (sonst "-" nach Neustart)
            from .monitor import (
                MIN_SAMPLE_FOR_SCORE,
                compute_deal_score,
                expected_net_profit,
            )
            stat = db_module.get_price_stat(self.conn, r["profile"])
            if stat and stat["sample_size"] >= MIN_SAMPLE_FOR_SCORE and price:
                score_val = compute_deal_score(price, stat["median"])
                gewinn_val = expected_net_profit(price, stat["median"], self.cfg)
            else:
                score_val, gewinn_val = None, None
            self._deal_rows.append({
                "gone": gone,
                "zeit": zeit, "online": "?", "online_val": 9999, "online_min": 9999,
                "created_iso": r["created"], "kauf": "-", "kauf_val": -1.0,
                "titel": r["title"] or f"Anzeige {r['ad_id']}", "profil": r["profile"],
                "preis": f"{price:.2f} €" if price is not None else "k. A.",
                "preis_val": price if price is not None else -1,
                "score": f"{score_val:.0f} %" if score_val is not None else "-",
                "score_val": score_val, "fb": "",
                "gewinn": f"{gewinn_val:+.0f} €" if gewinn_val is not None else "-",
                "gewinn_val": gewinn_val,
                "risiko": 0, "risiko_txt": "",
                "bundesland": r["bundesland"] or "", "paylivery": "✓" if r["paylivery"] else "",
                "paylivery_val": bool(r["paylivery"]),
                "url": db_module.ad_url(r["ad_id"], r["title"], r["url"]), "ad_id": r["ad_id"],
            })
        # Risiko + Notes (Feedback) nach dem Laden nachberechnen
        from .monitor import risk_assessment
        for r in self._deal_rows:
            stat = db_module.get_price_stat(self.conn, r["profil"])
            median = stat["median"] if stat else None
            ss = stat["sample_size"] if stat else 0
            ad_like = Ad(ad_id=r["ad_id"], title=r["titel"], price=r["preis_val"] if r["preis_val"] >= 0 else None,
                         created=None, url=r["url"])
            scam_enabled = self.cfg.scam_check_enabled if self.cfg is not None else True
            r["risiko"], _flags = risk_assessment(ad_like, median, ss, enabled=scam_enabled)
            r["risiko_txt"] = f"⚠{r['risiko']}" if r["risiko"] >= 1 else ""
            fb = db_module.get_feedback_for_ad(self.conn, r["ad_id"])
            r["fb"] = fb["verdict"] if fb else ""
            prob = buy_probability(self.conn, r["profil"], db_module.utcnow())
            r["kauf"] = f"{prob:.0%}" if prob is not None else "-"
            r["kauf_val"] = prob if prob is not None else -1.0
        if self._deal_rows:
            self._render_deals()

    def _render_deals(self):
        bl = self.cfg.filter_bundesland or "Alle"
        pay = self.cfg.filter_paylivery or "egal"
        parts = []
        if bl and bl != "Alle":
            parts.append(bl)
        if pay and pay != "egal":
            parts.append(f"PayLivery:{'mit' if pay == 'mit' else 'ohne'}")
        self.active_filter_label.configure(
            text=("⚠ " + " | ".join(parts)) if parts else "")
        self.deal_tree.delete(*self.deal_tree.get_children())
        self.deal_urls = {}
        raw_score = self.filter_score_entry.get().strip()
        try:
            min_score = float(raw_score) if raw_score else None  # leer = kein Score-Filter
        except ValueError:
            min_score = None
        profile_filter = self.filter_profile_var.get()
        search = self.filter_search_entry.get().strip().lower()
        rows = [r for r in self._deal_rows
                if deal_row_visible(r, min_score, profile_filter, search,
                                    only_deals=bool(self.only_deals_var.get()),
                                    min_profit=self.cfg.min_expected_profit_eur)
                and row_is_today(r, getattr(self, "_quick_date", None))
                and (self.cfg.filter_paylivery != "mit" or r.get("paylivery_val"))]
        # sofort entfernen: reserviert/verkauft/nicht mehr verfuegbar im Titel
        from .monitor import matches_excludes
        gone_markers = ("reserviert", "verkauft", "nicht mehr verfügbar", "nicht mehr verfuegbar")
        before = len(self._deal_rows)
        self._deal_rows = [r for r in self._deal_rows
                           if not matches_excludes(r["titel"], list(gone_markers))]
        if len(self._deal_rows) < before:
            self._log(f"\U0001f5d1 {before - len(self._deal_rows)} reservierte/verkaufte Anzeige(n) entfernt.")
        # "Online seit" live aktualisieren (aus gespeichertem Erstellungsdatum)
        now_render = vienna_now()
        for r in self._deal_rows:
            cr = r.get("created_iso")
            if cr:
                try:
                    age_min = max(0, int((now_render - datetime.fromisoformat(cr)).total_seconds() // 60))
                    r["online"] = (f"{age_min // 60}h {age_min % 60}m" if age_min < 1440
                                   else f"{age_min // 1440}d")
                    r["online_val"] = age_min
                    r["online_min"] = age_min
                except (ValueError, TypeError):
                    pass
        key_fn = {
            "zeit": lambda r: r["zeit"], "online": lambda r: r["online_val"], "titel": lambda r: r["titel"],
 "preis": lambda r: r["preis_val"],
            "score": lambda r: r["score_val"] if r["score_val"] is not None else -1,
            "gewinn": lambda r: r["gewinn_val"] if r["gewinn_val"] is not None else -1e9,
            "kauf": lambda r: r["kauf_val"],
            "risiko": lambda r: r["risiko"],
            "fb": lambda r: r["fb"],
        }[self._sort_col]
        rows.sort(key=key_fn, reverse=self._sort_reverse)
        # Duplikate erkennen (gleicher Titel + aehnlicher Preis) -> grau
        seen = {}
        for r in rows:
            k = self._dup_key(r["titel"], r["preis_val"])
            r["dup"] = k in seen
            seen.setdefault(k, True)
        for r in rows[:500]:
            tags = []
            if r["gewinn_val"] is not None and r["gewinn_val"] >= self.cfg.min_expected_profit_eur:
                tags.append("profit")
            if r["risiko"] >= 2:
                tags.append("risk")
            if r.get("gone"):
                tags.append("gone")
            elif r.get("dup"):
                tags.append("dup")
            elif (r.get("online_min", 9999) < 60
                  and ((r["score_val"] is not None and r["score_val"] >= 30)
                       or (r["gewinn_val"] is not None and r["gewinn_val"] >= self.cfg.min_expected_profit_eur))):
                tags.append("fresh")  # frisch UND guter Deal -> gruen
            iid = self.deal_tree.insert("", "end", values=(r["zeit"], r["online"], r["titel"],
                                                           r["preis"], r["score"], r["gewinn"], r["kauf"], r["risiko_txt"], r["fb"]),
                                        tags=tuple(tags))  # leeres Tupel ist ok, None wuerde werfen
            self.deal_urls[iid] = r["url"]
            r["iid"] = iid

    def _build_column_menu(self, parent):
        import tkinter as tk
        self._col_vars = {}
        btn = ctk.CTkButton(parent, text="Spalten ▾", height=28, width=80, corner_radius=8)
        btn.pack(side="right", padx=4)
        menu = tk.Menu(self, tearoff=0)
        for col in self.deal_tree["columns"]:
            if col == "titel":
                continue
            var = tk.BooleanVar(value=True)
            self._col_vars[col] = var
            menu.add_checkbutton(label=col, variable=var,
                                 command=lambda c=col, v=var: self._toggle_column(c, v))
        btn.configure(command=lambda: menu.tk_popup(btn.winfo_rootx(), btn.winfo_rooty() + btn.winfo_height()))

    def _toggle_column(self, col, var):
        if var.get():
            self.deal_tree.column(col, width=self._deal_col_widths.get(col, 80), stretch=False)
        else:
            self.deal_tree.column(col, width=0, stretch=False)

    def _show_price_history(self, row):
        import tkinter.messagebox as mb

        from . import db as dbm
        hist = dbm.price_history(self.conn, row["ad_id"])
        if not hist:
            mb.showinfo("Preisverlauf", "Keine Verlaufsdaten vorhanden.", parent=self)
            return
        lines = []
        for h in hist:
            ts = h["at"][:16].replace("T", " ") if h["at"] else "?"
            old = f" (vorher {h['old_price']:.2f} EUR)" if h.get("old_price") else ""
            price = f"{h['price']:.2f} EUR" if h["price"] is not None else "k. A."
            lines.append(f"{ts}  {h['kind']}: {price}{old}")
        mb.showinfo(f"Preisverlauf - {row['titel'][:60]}", "\n".join(lines), parent=self)

    def backup_database(self):
        import shutil
        from tkinter import filedialog
        src = self._resolve_db_path()
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        path = filedialog.asksaveasfilename(
            parent=self, initialdir=str(Path.home() / "Downloads"),
            initialfile=f"dealbot-backup-{stamp}.db", defaultextension=".db",
            filetypes=[("SQLite-DB", "*.db")])
        if not path:
            return
        shutil.copy2(src, path)
        self._log(f"DB-Backup gespeichert: {path}")

    def _watch_add(self, row):
        import tkinter.simpledialog as sd
        val = sd.askfloat("Beobachten", f"Alarm wenn Preis <= Schwelle (aktuell {row['preis']}):",
                          parent=self, minvalue=0)
        if val is None:
            return
        db_module.watch_add(self.conn, row["ad_id"], row["profil"], val, db_module.utcnow())
        self._log(f"👁 Watchlist aktiv: {row['titel'][:40]} – Alarm bei ≤ {val:.2f} €")

    def _show_deal_details(self, row):
        import tkinter.messagebox as mb

        from . import db as dbm
        hist = dbm.price_history(self.conn, row["ad_id"])
        fb = dbm.get_feedback_for_ad(self.conn, row["ad_id"])
        wl = self.conn.execute("SELECT threshold, alerted FROM watchlist WHERE ad_id=?",
                               (row["ad_id"],)).fetchone()
        lines = [f"Titel: {row['titel']}", f"Profil: {row['profil']}", f"Preis: {row['preis']}",
                 f"Score: {row['score']}", f"Gewinn (erw.): {row['gewinn']}", f"Risiko: {row['risiko_txt'] or '-'}",
                 f"Online seit: {row['online']}", f"URL: {row['url']}",
                 f"Preisverlauf: {len(hist)} Eintraege", f"Feedback: {fb['verdict'] if fb else '-'}",
                 f"Watchlist: <= {wl['threshold']:.2f} EUR (alarmiert)" if wl and wl["alerted"]
                 else (f"Watchlist: <= {wl['threshold']:.2f} EUR" if wl else "Watchlist: -")]
        mb.showinfo("Deal-Details", "\n".join(lines), parent=self)

    def export_monthly_report(self):
        from tkinter import filedialog

        from .notify import VIENNA
        month = datetime.now(VIENNA).strftime("%Y-%m")
        month_start = datetime.now(VIENNA).replace(day=1, hour=0, minute=0).astimezone(UTC)
        path = filedialog.asksaveasfilename(
            parent=self, initialfile=f"dealbot-report-{month}.txt", defaultextension=".txt",
            filetypes=[("Text", "*.txt"), ("CSV", "*.csv")])
        if not path:
            return
        deals = self.conn.execute(
            "SELECT COUNT(*) n FROM events WHERE kind IN ('new','price_drop') AND created_at >= ?",
            (month_start.isoformat(),)).fetchone()["n"]
        sold = self.conn.execute(
            "SELECT COALESCE(SUM(sold_price - buy_price - COALESCE(fees_eur,0)),0) s, COUNT(*) n"
            " FROM deal_feedback WHERE verdict='gekauft' AND sold_price IS NOT NULL AND sold_date >= ?",
            (month_start.date().isoformat(),)).fetchone()
        hours = self.conn.execute(
            "SELECT substr(created_at,12,2) h, COUNT(*) n FROM events WHERE kind IN ('new','price_drop')"
            " AND created_at >= ? GROUP BY h ORDER BY n DESC LIMIT 5",
            (month_start.isoformat(),)).fetchall()
        lines = [f"willhaben-dealbot Monats-Report {month}", "=" * 40,
                 f"Deals (new/price_drop): {deals}",
                 f"Verkaufe: {sold['n']}  |  Netto: {sold['s']:.2f} EUR",
                 "Beste Kauf-Zeiten: " + ", ".join(f"{h['h']}:00 ({h['n']})" for h in hours),
                 "", "Profile nach Deal-Quote (Feedback 30d):"]
        since30 = db_module.utcnow() - timedelta(days=30)
        for pr in self.cfg.profiles:
            st = db_module.feedback_stats_since(self.conn, pr.name, since30)
            tot = sum(st.values())
            if tot >= 4:
                real = st.get("echter_deal", 0) + st.get("gekauft", 0)
                lines.append(f"  {pr.name}: {real}/{tot} ({real/tot:.0%})")
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))
        self._log(f"Monats-Report gespeichert: {path}")

    def _quick_today(self):
        today = vienna_now().strftime("%d.%m.")
        if getattr(self, "_quick_date", None) == today:
            self._quick_date = None  # nochmal klicken = Filter aus
        else:
            self._quick_date = today
        self._render_deals()

    def _quick_paylivery(self):
        self.cfg.filter_paylivery = "mit" if self.cfg.filter_paylivery != "mit" else "egal"
        self._render_deals()

    def _quick_score30(self):
        self.filter_score_entry.delete(0, "end")
        self.filter_score_entry.insert(0, "30")
        self._render_deals()

    @staticmethod
    def _dup_key(titel: str, preis_val: float) -> str:
        import re
        norm = re.sub(r"[^a-z0-9]+", "", titel.lower())[:40]
        return f"{norm}|{int(preis_val // 10) * 10}"

    def _safe(self, fn):
        """Callback-Wrapper: ein kaputter Rechtsklick/Aktion darf die App nicht killen."""
        def wrapper(*a, **kw):
            try:
                return fn(*a, **kw)
            except Exception as exc:
                try:
                    self._log(f"⚠️ Aktion fehlgeschlagen: {exc}")
                except Exception:
                    pass
        return wrapper

    def _on_row_rightclick(self, event):
        iid = self.deal_tree.identify_row(event.y)
        if not iid:
            return
        self.deal_tree.selection_set(iid)
        row = next((r for r in self._deal_rows if r.get("iid") == iid), None)
        if row is None:
            return
        import tkinter as tk
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label="✅ Echter Deal", command=self._safe(lambda: self._mark_feedback(row, "echter_deal", None)))
        menu.add_command(label="❌ Fehlalarm", command=self._safe(lambda: self._mark_feedback(row, "fehlalarm", None)))
        menu.add_command(label="💰 Gekauft ...", command=self._safe(lambda: self._mark_feedback(row, "gekauft", self._ask_buy_price())))
        menu.add_command(label="💵 Verkauft (Preis, Datum) ...", command=lambda: self._mark_sold(row))
        menu.add_command(label="📦 Eingestellt (Datum) ...", command=self._safe(lambda: self._mark_listed(row)))
        menu.add_command(label="📈 Preisverlauf", command=self._safe(lambda: self._show_price_history(row)))
        menu.add_command(label="👁 Beobachten bis … €", command=self._safe(lambda: self._watch_add(row)))
        menu.add_command(label="ℹ️ Details", command=self._safe(lambda: self._show_deal_details(row)))
        menu.tk_popup(event.x_root, event.y_root)

    def _ask_buy_price(self):
        import tkinter.simpledialog as sd
        val = sd.askstring("Gekauft", "Eingekaufter Preis (EUR):", parent=self)
        try:
            return float(val.replace(",", ".")) if val else None
        except ValueError:
            return None

    def _mark_feedback(self, row, verdict, buy_price):
        from . import db as dbm
        dbm.record_feedback(self.conn, row["ad_id"], row["profil"], verdict, buy_price,
                            dbm.utcnow())
        row["fb"] = {"echter_deal": "✅", "fehlalarm": "❌", "gekauft": "💰"}[verdict]
        self._render_deals()
        self._log(f"Feedback: {row['titel'][:40]} -> {verdict}")

    def _mark_sold_selected(self):
        sel = self.portfolio_tree.selection() if hasattr(self, "portfolio_tree") else ()
        if not sel:
            self._log("Bitte zuerst eine Portfolio-Zeile auswählen.")
            return
        row = self.portfolio_tree.item(sel[0], "values")
        self._mark_sold({"ad_id": row[0] if row else None, "titel": row[1] if len(row) > 1 else ""})

    def _mark_sold(self, row):
        import tkinter.simpledialog as sd

        from . import db as dbm
        price = sd.askstring("Verkauft", "Verkaufspreis (EUR):", parent=self)
        date = sd.askstring("Verkauft", "Verkaufsdatum (JJJJ-MM-TT, leer = heute):", parent=self)
        try:
            sold_price = float(price.replace(",", ".")) if price else None
        except ValueError:
            sold_price = None
        if sold_price is None:
            self._log("Verkauf abgebrochen: ungueltiger Preis.")
            return
        sold_date = (date or "").strip() or dbm.utcnow().date().isoformat()
        fees = sd.askstring("Verkauft", "Gebuehren (EUR, leer = 0):", parent=self)
        try:
            fees_val = float(fees.replace(",", ".")) if fees else 0.0
        except ValueError:
            fees_val = 0.0
        try:
            dbm.mark_sold(self.conn, row["ad_id"], sold_price, sold_date, fees_val)
        except ValueError:
            # noch kein "Gekauft" mit Kaufpreis -> jetzt nachtragen
            ad = dbm.get_ad(self.conn, row["ad_id"])
            default_buy = f"{ad['price']:.2f}" if ad and ad["price"] else ""
            buy = sd.askstring("Gekauft", "Kaufpreis (EUR) – wird als Gekauft vorgemerkt:",
                               parent=self, initialvalue=default_buy)
            try:
                buy_price = float(buy.replace(",", ".")) if buy else None
            except ValueError:
                buy_price = None
            if buy_price is None:
                self._log("⚠️ Abgebrochen: ohne Kaufpreis kein Verkauf möglich.")
                return
            dbm.record_feedback(self.conn, row["ad_id"], ad["profile"] if ad else "?",
                                "gekauft", buy_price, dbm.utcnow())
            dbm.mark_sold(self.conn, row["ad_id"], sold_price, sold_date, fees_val)
        self._log(f"💵 Verkauft erfasst: {row['titel'][:40]} -> {sold_price:.2f} EUR (Netto wird berechnet)")
        self._refresh_portfolio()  # sofort aktualisieren

    def _mark_listed(self, row):
        import tkinter.simpledialog as sd

        from . import db as dbm
        date = sd.askstring("Eingestellt", "Eingestellt am (JJJJ-MM-TT, leer = heute):", parent=self)
        listed_date = (date or "").strip() or dbm.utcnow().date().isoformat()
        try:
            dbm.mark_listed(self.conn, row["ad_id"], listed_date)
            self._log(f"Eingestellt erfasst: {row['titel'][:40]} -> {listed_date}")
        except ValueError as exc:
            self._log(f"⚠️ {exc}")

    def _build_portfolio_tab(self):
        self.tab_portfolio.grid_columnconfigure(0, weight=1)
        self.tab_portfolio.grid_rowconfigure(2, weight=1)
        ctk.CTkLabel(self.tab_portfolio, text="Portfolio (gekaufte Deals)",
                     font=ctk.CTkFont(size=16, weight="bold")).grid(row=0, column=0, sticky="w", padx=14, pady=(14, 4))
        self.portfolio_summary_label = ctk.CTkLabel(self.tab_portfolio, text="", font=self.base_font, justify="left")
        self.portfolio_summary_label.grid(row=1, column=0, sticky="w", padx=14)
        bar = ctk.CTkFrame(self.tab_portfolio, fg_color="transparent")
        bar.grid(row=1, column=0, sticky="e", padx=14)
        ctk.CTkButton(bar, text="↻ Aktualisieren", height=28, corner_radius=8,
                      command=self._refresh_portfolio).pack(side="right", padx=4)

        ctk.CTkButton(bar, text="📄 Portfolio-CSV", height=28, corner_radius=8,
                      command=self.export_portfolio_csv).pack(side="right", padx=4)
        pf = ctk.CTkFrame(self.tab_portfolio, corner_radius=10)
        pf.grid(row=2, column=0, sticky="nsew", padx=8, pady=4)
        pf.grid_columnconfigure(0, weight=1)
        pf.grid_rowconfigure(0, weight=1)
        cols = ("titel", "profil", "status", "kauf", "verkauf", "gebuehren", "netto", "tage")
        self.portfolio_tree = ttk.Treeview(pf, columns=cols, show="headings")
        for col, text, w in [("titel", "Titel", 220), ("profil", "Profil", 90), ("status", "Status", 115),
                             ("kauf", "Kauf", 75), ("verkauf", "Verkauf", 80),
                             ("gebuehren", "Gebühr.", 70), ("netto", "Netto", 80), ("tage", "Tage", 55)]:
            self.portfolio_tree.heading(col, text=text)
            self.portfolio_tree.column(col, width=w, anchor="w", stretch=(col == "titel"))
        sb = ttk.Scrollbar(pf, orient="vertical", command=self.portfolio_tree.yview)
        self.portfolio_tree.configure(yscrollcommand=sb.set)
        self.portfolio_tree.grid(row=0, column=0, sticky="nsew", padx=(6, 0), pady=6)
        sb.grid(row=0, column=1, sticky="ns", pady=6, padx=(0, 6))
        self.portfolio_tree.tag_configure("plus", foreground="#30d158")
        self.portfolio_tree.tag_configure("minus", foreground="#ff5f57")
        self.portfolio_tree.tag_configure("sold", foreground="#30d158")  # verkauft = gruen

    def _refresh_portfolio(self):
        from . import db as dbm
        rows = dbm.portfolio_rows(self.conn)
        summ = dbm.portfolio_summary(self.conn)
        top = ", ".join(f"{pr}: +{v:.0f} EUR" for pr, v in summ["top_profiles"]) or "-"
        avg = f"{summ['avg_hold_days']:.0f}" if summ["avg_hold_days"] is not None else "-"
        self.portfolio_summary_label.configure(
            text=f"Gesamtnetto (verkauft): {summ['total_net']:.2f} EUR   |   gebundenes Kapital: "
                 f"{summ['bound_capital']:.2f} EUR   |   aktiv: {summ['active_count']}   |   verkauft: {summ['sold_count']}"
                 f"\nØ Haltedauer: {avg} Tage   |   Top-Profile: {top}")
        self.portfolio_tree.delete(*self.portfolio_tree.get_children())
        for r in rows:
            net = f"{r['net']:+.2f}" if r["net"] is not None else "-"
            if r["status"] == "verkauft":
                tags = ("sold",) + (("plus",) if (r["net"] or 0) >= 0 else ("minus",))
            elif r["net"] is not None:
                tags = ("plus",) if r["net"] >= 0 else ("minus",)
            else:
                tags = ()
            self.portfolio_tree.insert("", "end", tags=tags, values=(
                r["title"], r["profile"], r["status"],
                f"{r['buy_price']:.2f}" if r["buy_price"] is not None else "-",
                f"{r['sold_price']:.2f}" if r["sold_price"] is not None else "-",
                f"{r['fees']:.2f}", net,
                str(r["hold_days"]) if r["hold_days"] is not None else "-"))

    def export_portfolio_csv(self):
        import csv
        from tkinter import filedialog

        from . import db as dbm
        path = filedialog.asksaveasfilename(
            parent=self, initialdir=str(Path.home() / "Downloads"), initialfile="willhaben-portfolio.csv",
            defaultextension=".csv", filetypes=[("CSV", "*.csv")])
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh, delimiter=";")
            w.writerow(["Titel", "Profil", "Status", "Kaufpreis", "Verkaufspreis", "Gebuehren",
                        "Netto", "Haltedauer Tage", "Gekauft am", "Verkauft am", "URL"])
            for r in dbm.portfolio_rows(self.conn):
                w.writerow([r["title"], r["profile"], r["status"], r["buy_price"], r["sold_price"],
                            r["fees"], r["net"], r["hold_days"], r["created_at"], r["sold_date"], r["url"]])
        self._log(f"Portfolio-CSV exportiert: {path}")

    def export_csv(self):
        import csv
        from tkinter import filedialog
        default_dir = str(Path.home() / "Downloads")
        path = filedialog.asksaveasfilename(
            parent=self, initialdir=default_dir, initialfile="willhaben-deals.csv",
            defaultextension=".csv", filetypes=[("CSV", "*.csv")])
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8-sig") as fh:
            writer = csv.writer(fh, delimiter=";")
            writer.writerow(["Zeit", "Titel", "Profil", "Preis", "Deal-Score %", "EUR-Gewinn (erw.)",
                             "Bundesland", "PayLivery", "Feedback", "Kaufpreis", "URL"])
            for r in self._deal_rows:
                writer.writerow([r["zeit"], r["titel"], r["profil"], r["preis"], r["score"], r["gewinn"],
                                 r["bundesland"], r["paylivery"], r["fb"], "", r["url"]])
        self._log(f"CSV exportiert: {path} ({len(self._deal_rows)} Zeilen)")

    def _build_profiles_tab(self):
        left = ctk.CTkFrame(self.tab_profiles)
        left.pack(side="left", fill="y", padx=5, pady=5)
        ctk.CTkLabel(left, text="Suchprofile", font=ctk.CTkFont(size=14, weight="bold")).pack(pady=6)
        self.profile_counter = ctk.CTkLabel(left, text="", font=self.base_font)
        self.profile_counter.pack(pady=(0, 4))
        self.profile_list = ttk.Treeview(left, columns=("name", "keywords", "enabled"), show="headings", height=18)
        self.profile_list.column("name", stretch=False)
        self.profile_list.column("enabled", stretch=False)
        self.profile_list.heading("name", text="Name")
        self.profile_list.heading("keywords", text="Suchbegriff")
        self.profile_list.heading("enabled", text="Aktiv")
        self.profile_list.column("name", width=120)
        self.profile_list.column("keywords", width=180, stretch=True)
        self.profile_list.column("enabled", width=60)
        self.profile_list.pack(fill="both", expand=True, padx=5, pady=5)
        self.profile_list.bind("<<TreeviewSelect>>", self._load_selected_profile)
        btns = ctk.CTkFrame(left, fg_color="transparent")
        btns.pack(fill="x", padx=5, pady=5)
        ctk.CTkButton(btns, text="➕ Neu", width=90, corner_radius=8,
                      command=self._new_profile).pack(side="left", padx=2)
        ctk.CTkButton(btns, text="🗑 Löschen", width=90, corner_radius=8,
                      command=self._delete_profile).pack(side="left", padx=2)

        right = ctk.CTkFrame(self.tab_profiles)
        right.pack(side="left", fill="both", expand=True, padx=5, pady=5)  # kompakt, keine Scrollbar
        self.form = {}
        fields = [("Name", "name"), ("Suchbegriff", "keywords"), ("Kategorie-Pfad", "category_path"),
                  ("Preis min (EUR)", "price_min"), ("Preis max (EUR)", "price_max"),
                  ("Ausschlusswoerter (Komma)", "exclude_keywords"), ("Bundesland", "bundesland"),
                  ("Deal-Schwelle (%)", "deal_threshold_percent")]
        grid = ctk.CTkFrame(right, fg_color="transparent")
        grid.pack(fill="x", padx=10, pady=6)
        grid.columnconfigure(0, weight=0, minsize=170)
        grid.columnconfigure(1, weight=1)
        for idx, (label, key) in enumerate(fields):
            ctk.CTkLabel(grid, text=label, font=self.base_font, anchor="w").grid(
                row=idx, column=0, sticky="w", padx=(0, 10), pady=3)
            entry = ctk.CTkEntry(grid, height=28, corner_radius=6)
            entry.grid(row=idx, column=1, sticky="ew", pady=3)
            self.form[key] = entry
        self.enabled_var = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(grid, text="Profil aktiv (wird gescannt)", variable=self.enabled_var,
                        font=self.base_font, command=self._toggle_selected_enabled).grid(
            row=len(fields), column=0, columnspan=2, sticky="w", padx=0, pady=(10, 4))
        ctk.CTkButton(grid, text="\U0001f4be In config.ini speichern", height=34, corner_radius=8,
                      command=self._save_profiles).grid(row=len(fields) + 1, column=0, columnspan=2,
                                                       sticky="w", pady=(4, 10))
        self._reload_profile_list()

    def _build_stats_tab(self):
        top = ctk.CTkFrame(self.tab_stats)
        top.pack(fill="x", padx=5, pady=(10, 6))
        names = [p.name for p in self.cfg.profiles]
        self.stats_profile_var = ctk.StringVar(value=names[0] if names else "")
        ctk.CTkOptionMenu(top, values=names or ["-"], variable=self.stats_profile_var,
                          command=lambda _: self._refresh_stats()).pack(side="left", padx=5)  # auto-refresh
        ctk.CTkButton(top, text="📊 Monats-Report", corner_radius=8,
                      command=self.export_monthly_report).pack(side="right", padx=6)

        self.counter_label = ctk.CTkLabel(top, text="", font=self.base_font, wraplength=520, justify="left")
        self.counter_label.pack(side="left", padx=20)
        self.calibration_label = ctk.CTkLabel(self.tab_stats, text="", font=ctk.CTkFont(size=12),
                                              text_color="#ffcc66", wraplength=760, justify="left")
        self.calibration_label.pack(fill="x", padx=10, pady=(0, 6))
        bottom = ctk.CTkFrame(self.tab_stats, fg_color="transparent")
        bottom.pack(fill="both", expand=True, padx=5, pady=5)
        self.chart_canvas = ctk.CTkCanvas(bottom, bg="#212121", highlightthickness=1,
                                         highlightbackground="#3a3a3a")
        self.chart_canvas.pack(side="left", fill="both", expand=True, padx=(0, 5))
        self.chart_canvas.bind("<Configure>", lambda _e: self._draw_chart())  # bei Groessenaenderung neu
        right = ctk.CTkFrame(bottom, width=340, corner_radius=10)
        right.pack(side="right", fill="y", padx=(5, 0))
        right.pack_propagate(False)
        ctk.CTkLabel(right, text="Alle Preise (aktuell)", font=ctk.CTkFont(size=13, weight="bold")).pack(anchor="w", padx=8, pady=(6, 2))
        self.price_list_box = ctk.CTkTextbox(right, font=self.mono_font, width=330)
        self.price_list_box.pack(fill="both", expand=True, padx=8, pady=(0, 6))
        self.after(300, self._refresh_stats)

    def _bind_shortcuts(self):
        self.bind("<F5>", lambda _e: self._refresh_stats())
        self.bind("<Control-f>", lambda _e: self.filter_search_entry.focus_set())
        self.bind("<Control-s>", lambda _e: self._save_profiles())

    def _restore_geometry(self):
        geo = db_module.get_state(self.conn, "window_geometry")
        if geo and "x" in geo:
            try:
                self.geometry(geo)
            except Exception:
                pass

    def _save_geometry(self):
        try:
            db_module.set_state(self.conn, "window_geometry", self.winfo_geometry())
            self.conn.commit()
        except Exception:
            pass

    def _resolve_db_path(self) -> str:
        cfg = self.cfg
        path = Path(cfg.db_path if cfg is not None else "data/dealbot.db")
        if not path.is_absolute():
            try:
                path = resolve_data_dir() / path.name
            except RuntimeError as exc:
                self._log(f"⚠️ {exc} - DB landet im Programmordner.")
                path = PROGRAM_DIR / path.name
        return str(path)

    def toggle_monitoring(self):
        if self.thread and self.thread.is_alive():
            self.thread.stop()
            self.start_btn.configure(text="▶ Start")
            self._set_status("● stoppt …", "#ffcc66")  # Thread meldet danach selbst "gestoppt"
            self._log("⏹ Stoppe Monitoring …")
            return
        self.thread = MonitorThread(self.cfg, self._resolve_db_path(),
                                    self.out_queue, self.notifier)
        self.thread.start()
        self.start_btn.configure(text="⏹ Stop")
        self._set_status("● läuft", "#30d158")
        self._log("▶ Monitoring gestartet – scanne alle Profile …")

    def _full_reset(self):
        import tkinter.messagebox as mb
        if self.thread and self.thread.is_alive():
            self.thread.stop()
            self.start_btn.configure(text="▶ Start")
            self._log("Monitoring vor Reset gestoppt.")
        if not mb.askyesno("Reset", "Wirklich ALLES zurücksetzen?\n\n"
                                     "- Deal-Liste leeren\n- Datenbank (Anzeigen, Events, Mediane, Feedback) löschen\n"
                                     "- Filter auf Alle/egal, Benachrichtigungen aus", parent=self):
            return
        for table in ("ads", "events", "price_stats", "deal_feedback", "state", "watchlist"):
            self.conn.execute(f"DELETE FROM {table}")
        self.conn.commit()
        self._deal_rows = []
        self._render_deals()
        self.cfg.filter_bundesland = "Alle"
        self.cfg.filter_paylivery = "egal"
        self.cfg.notify_enabled = False
        self.filter_bl_var.set("Alle")
        self.filter_pay_var.set("egal")
        self.notify_var.set(False)
        notifiers = []
        if self.cfg.ntfy_topic and self.ntfy is not None:
            notifiers.append(self.ntfy)
        if self.cfg.notify_enabled:
            notifiers.append(self.toast)
        self.notifier = MultiNotifier(notifiers) if notifiers else None
        try:
            save_config(self.cfg, self.config_path)
        except Exception as exc:
            self._log(f"config.ini konnte nicht gespeichert werden: {exc}")
        self._log("↺ Vollständiger Reset durchgeführt (DB geleert, Filter/Notifications zurückgesetzt).")

    def _switch_theme(self, mode):
        ctk.set_appearance_mode({"System": "system", "dunkel": "dark", "hell": "light"}[mode])
        try:
            db_module.set_state(self.conn, "theme", mode)  # Persistenz in der state-Tabelle
            self.conn.commit()
        except Exception:
            pass

    def _test_channel(self, channel, name):
        if channel is None:
            self._log(f"{name} ist nicht konfiguriert (ntfy_topic fehlt).")
            return
        try:
            ok = channel.send_message("✅ willhaben-dealbot GUI: Test OK!")
            self._log(f"{name}-Test: {'OK' if ok else 'FEHLGESCHLAGEN'}.")
        except Exception as exc:
            self._log(f"{name}-Fehler: {exc}")

    def _save_settings(self, _value=None):
        self.cfg.notify_enabled = bool(self.notify_var.get())
        self.cfg.sound_enabled = bool(self.sound_var.get())
        self.cfg.scam_check_enabled = bool(self.scam_var.get())
        self.cfg.filter_bundesland = self.filter_bl_var.get()
        self.cfg.filter_paylivery = self.filter_pay_var.get()
        if hasattr(self, "profit_entries"):
            try:
                self.cfg.resale_negotiation_discount_percent = float(
                    self.profit_entries["resale_negotiation_discount_percent"].get().strip().replace(",", ".") or 10)
                self.cfg.travel_flat_cost_eur = float(
                    self.profit_entries["travel_flat_cost_eur"].get().strip().replace(",", ".") or 5)
                self.cfg.min_expected_profit_eur = float(
                    self.profit_entries["min_expected_profit_eur"].get().strip().replace(",", ".") or 30)
            except ValueError:
                self._log("Gewinn-Einstellungen: ungueltige Zahl - nicht uebernommen.")
        if hasattr(self, "ntfy_entry"):
            self.cfg.ntfy_topic = self.ntfy_entry.get().strip()
            if self.cfg.ntfy_topic:
                try:
                    self.ntfy = NtfyNotifier(self.cfg.ntfy_topic)
                except ValueError:
                    self.ntfy = None
            else:
                self.ntfy = None
        self.acoustic.enabled = self.cfg.sound_enabled
        self.toast.sound = self.cfg.sound_enabled
        notifiers = []
        if self.cfg.ntfy_topic and self.ntfy is not None:
            notifiers.append(self.ntfy)
        if self.cfg.notify_enabled:
            notifiers.append(self.toast)
        self.notifier = MultiNotifier(notifiers) if notifiers else None
        try:
            save_config(self.cfg, self.config_path)
        except Exception as exc:
            self._log(f"Einstellungen konnten nicht gespeichert werden: {exc}")

    def copy_diagnosis(self):
        self.log_box.configure(state="normal")
        lines = self.log_box.get("1.0", "end").splitlines()
        self.log_box.configure(state="disabled")
        text = "\n".join(lines[-100:])
        self.clipboard_clear()
        self.clipboard_append(text)
        self._log("Diagnose (letzte 100 Log-Zeilen) in Zwischenablage kopiert.")

    def _run_selftest(self):
        def work():
            def api_check():
                if self.cfg.profiles:
                    from .api import search_ads_page
                    search_ads_page(self.cfg.profiles[0], page=1)
            results = run_selftest(self.cfg, api_check=api_check)
            self.out_queue.put(("ampel", ampel(results)))
        threading.Thread(target=work, daemon=True).start()

    def _setup_tray(self):
        try:
            import pystray
            from PIL import Image
            if ICON_PATH.is_file():
                image = Image.open(str(ICON_PATH))
                image.load()
            else:
                image = Image.new("RGB", (32, 32), (31, 111, 235))
            menu = pystray.Menu(
                pystray.MenuItem("Öffnen", lambda: self.out_queue.put(("tray_open", None)), default=True),
                pystray.MenuItem("Beenden", lambda: self.out_queue.put(("tray_quit", None))),
            )
            self.tray_icon = pystray.Icon("willhaben-dealbot", image, "willhaben-dealbot", menu)
        except Exception as exc:
            self.tray_icon = None
            self._log(f"Systray nicht verfügbar ({exc}) - App läuft normal weiter.")

    def _show_from_tray(self):
        self.deiconify()
        self.lift()

    def _quit_from_tray(self):
        if self.thread and self.thread.is_alive():
            self.thread.stop()
            self.thread.join(timeout=5)
        if self.tray_icon is not None:
            self.tray_icon.stop()
        self.destroy()

    def on_close(self):
        self._save_geometry()
        monitoring_running = self.thread is not None and self.thread.is_alive()
        if monitoring_running and self.tray_icon is not None:
            self.withdraw()
            if not self._tray_running:
                self._tray_running = True
                threading.Thread(target=self.tray_icon.run, daemon=True).start()
            self._log("Monitoring läuft -> Fenster minimiert (Systray). Toasts laufen weiter.")
            return
        self._quit_from_tray()

    def _open_selected_ad(self, _event):
        selection = self.deal_tree.selection()
        if selection and selection[0] in self.deal_urls:
            webbrowser.open(self.deal_urls[selection[0]])

    def _log(self, message: str):
        timestamp = vienna_now().strftime("%H:%M:%S")
        self.log_box.configure(state="normal")
        self.log_box.insert("end", f"{timestamp}  {message}\n")
        lines = int(self.log_box.index("end-1c").split(".")[0])
        if lines > LOG_MAX_LINES:
            self.log_box.delete("1.0", f"{lines - LOG_MAX_LINES}.0")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _poll_queue(self):
        try:
            while True:
                try:
                    kind, payload = self.out_queue.get_nowait()
                except queue.Empty:
                    break
                try:
                    self._handle_queue_message(kind, payload)
                except Exception as exc:
                    try:
                        self._log(f"GUI-Queue-Fehler ({kind}): {exc}")
                    except Exception:
                        pass
            if self._render_pending:
                self._render_pending = False
                self._render_deals()
        except Exception as exc:
            try:
                self._log(f"GUI-Render-Fehler: {exc}")
            except Exception:
                pass
        finally:
            self.after(200, self._poll_queue)  # Schleife stoppt nie wegen Einzelfehlern

    def _set_status(self, text, color):
        self.status_label.configure(text=text, text_color=color)

    def _handle_queue_message(self, kind, payload):
        if kind == "hit":
            self._add_deal_row(payload)
        elif kind == "alert":
            self._alert_feedback()
        elif kind == "log":
            self._log(payload)
        elif kind == "gone":
            self._deal_rows = [r for r in self._deal_rows if r["ad_id"] != payload]
            self._render_pending = True
            self._log(f"🗑 Weg (verkauft/gelöscht, 2 Scans nicht mehr gesehen): Anzeige {payload} aus Liste entfernt")
        elif kind == "status":
            running = payload == "läuft"
            self._set_status("● läuft" if running else "● gestoppt",
                             "#30d158" if running else "#ff5f57")
        elif kind == "next":
            self.countdown = int(payload)
        elif kind == "ampel":
            self.ampel_label.configure(text=payload)
        elif kind == "tray_open":
            self._show_from_tray()
        elif kind == "tray_quit":
            self._quit_from_tray()

    def _tick_countdown(self):
        if self.thread and not self.thread.is_alive() and "läuft" in self.status_label.cget("text"):
            self._set_status("● gestoppt", "#ff5f57")
            self.start_btn.configure(text="▶ Start")
        if self.thread and self.thread.is_alive() and self.countdown > 0:
            self.countdown -= 1
            self.next_label.configure(text=f"nächste Abfrage in {self.countdown} s")
        else:
            self.next_label.configure(text="")
        self.after(1000, self._tick_countdown)

    def _add_deal_row(self, hit):
        now = vienna_now()
        zeit = now.strftime("%d.%m. %H:%M")
        created = getattr(hit.ad, "created", None)
        if created is None or created > now:
            created = now  # first_seen: Anzeige ist neu fuer uns -> "0m" und zaehlt hoch
        age_min = max(0, int((now - created).total_seconds() // 60))
        online = f"{age_min // 60}h {age_min % 60}m" if age_min < 1440 else f"{age_min // 1440}d"
        preis = f"{hit.ad.price:.2f} €" if hit.ad.price is not None else "k. A."
        score = f"{hit.deal_score:.0f} %" if hit.deal_score is not None else "-"
        self._deal_rows.append({
            "zeit": zeit, "online": online, "online_val": age_min, "online_min": age_min,
            "created_iso": created.isoformat() if created is not None else None,
            "titel": hit.ad.title, "profil": hit.profile, "preis": preis,
            "preis_val": hit.ad.price if hit.ad.price is not None else -1,
            "score": score, "score_val": hit.deal_score, "fb": "",
            "gewinn": f"+{hit.expected_profit:.0f} \u20ac" if getattr(hit, "expected_profit", None) is not None else "-",
            "gewinn_val": getattr(hit, "expected_profit", None),
            "gone": False,
            "kauf": "-", "kauf_val": -1.0,
            "risiko": getattr(hit, "risk_score", 0),
            "risiko_txt": f"⚠️{getattr(hit, 'risk_score', 0)}" if getattr(hit, "risk_score", 0) >= 2 else
                          (f"⚠{getattr(hit, 'risk_score', 0)}" if getattr(hit, "risk_score", 0) == 1 else ""),
            "bundesland": getattr(hit.ad, "bundesland", "") or "",
            "paylivery": "\u2713" if getattr(hit.ad, "paylivery", False) else "",
            "paylivery_val": bool(getattr(hit.ad, "paylivery", False)),
            "url": db_module.ad_url(hit.ad.ad_id, hit.ad.title, getattr(hit.ad, "url", None)), "ad_id": hit.ad.ad_id,
        })
        if len(self._deal_rows) > 2000:
            self._deal_rows = self._deal_rows[-2000:]
        self._render_pending = True  # Rendern gebündelt in _poll_queue (ein Rebuild pro Batch)
        prob = buy_probability(self.conn, hit.profile, now)
        for r in self._deal_rows:
            if r["ad_id"] == hit.ad.ad_id:
                r["kauf"] = f"{prob:.0%}" if prob is not None else "-"
                r["kauf_val"] = prob if prob is not None else -1.0
        self._log(f"🎯 Neuer Treffer [{hit.profile}] ({hit.kind}): {hit.ad.title[:60]} | {preis} | Score {score}")

    def _alert_feedback(self):
        try:
            self.acoustic.play()
            flash_window(self.winfo_id())
        except Exception:
            pass

    def _reload_profile_list(self):
        self.profile_list.delete(*self.profile_list.get_children())
        for p in self.cfg.profiles:
            self.profile_list.insert("", "end", iid=p.name,
                                     values=(p.name, p.keywords, "an" if p.enabled else "aus"))
        active = sum(1 for p in self.cfg.profiles if p.enabled)
        self.profile_counter.configure(text=f"{active}/{len(self.cfg.profiles)} aktiv")

    def _load_selected_profile(self, _event):
        selection = self.profile_list.selection()
        if not selection:
            return
        profile = next((p for p in self.cfg.profiles if p.name == selection[0]), None)
        if profile is None:
            return
        values = {"name": profile.name, "keywords": profile.keywords,
                  "category_path": profile.category_path,
                  "price_min": "" if profile.price_min is None else str(profile.price_min),
                  "price_max": "" if profile.price_max is None else str(profile.price_max),
                  "exclude_keywords": ", ".join(profile.exclude_keywords),
                  "bundesland": profile.bundesland,
                  "deal_threshold_percent": str(profile.deal_threshold_percent)}
        for key, entry in self.form.items():
            entry.delete(0, "end")
            entry.insert(0, values[key])
        self.enabled_var.set(profile.enabled)

    def _new_profile(self):
        base = "profil"
        name = base
        i = 2
        while any(p.name == name for p in self.cfg.profiles):
            name = f"{base}{i}"
            i += 1
        profile = SearchProfile(name=name, keywords="")
        self.cfg.profiles.append(profile)
        self._reload_profile_list()
        self.profile_list.selection_set(name)
        self._load_selected_profile(None)

    def _delete_profile(self):
        selection = self.profile_list.selection()
        if not selection:
            return
        name = selection[0]
        self.cfg.profiles = [p for p in self.cfg.profiles if p.name != name]
        self._reload_profile_list()

    def _toggle_selected_enabled(self):
        selection = self.profile_list.selection()
        if not selection:
            return
        profile = next((p for p in self.cfg.profiles if p.name == selection[0]), None)
        if profile is None:
            return
        profile.enabled = bool(self.enabled_var.get())  # sofort wirksam (naechster Scan-Zyklus)
        try:
            save_config(self.cfg, self.config_path)
        except Exception as exc:
            self._log(f"config.ini konnte nicht gespeichert werden: {exc}")
        self._reload_profile_list()
        self._log(f"Profil {profile.name}: {'aktiviert' if profile.enabled else 'deaktiviert'}.")

    def _save_profiles(self):
        name = self.form["name"].get().strip()
        if not name or not self.form["keywords"].get().strip():
            self._log("Name und Suchbegriff dürfen nicht leer sein.")
            return
        existing = next((p for p in self.cfg.profiles if p.name == name), None)
        if existing is None:
            existing = SearchProfile(name=name, keywords="")
            self.cfg.profiles.append(existing)
        existing.keywords = self.form["keywords"].get().strip()
        existing.category_path = self.form["category_path"].get().strip()
        pmin = self.form["price_min"].get().strip().replace(",", ".")
        pmax = self.form["price_max"].get().strip().replace(",", ".")
        existing.price_min = float(pmin) if pmin else None
        existing.price_max = float(pmax) if pmax else None
        existing.exclude_keywords = [w.strip().lower() for w in
                                     self.form["exclude_keywords"].get().split(",") if w.strip()]
        existing.bundesland = self.form["bundesland"].get().strip()
        existing.enabled = bool(self.enabled_var.get())
        thr = self.form["deal_threshold_percent"].get().strip().replace(",", ".")
        existing.deal_threshold_percent = float(thr) if thr else 35.0
        save_config(self.cfg, self.config_path)
        self._reload_profile_list()
        self._log(f"config.ini gespeichert ({len(self.cfg.profiles)} Profile).")

    def _refresh_stats(self):
        from .notify import VIENNA
        today = datetime.now(VIENNA).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
        deals_today = db_module.count_events_since(self.conn, today)  # nur new/price_drop
        active = sum(1 for p in self.cfg.profiles if p.enabled)
        profile = self.stats_profile_var.get() if hasattr(self, "stats_profile_var") else ""
        trend = ""
        if profile and profile != "-":
            m7, m30 = median_trend(self.conn, profile, db_module.utcnow())
            if m7 is not None and m30 is not None and m30 > 0:
                delta = (m7 - m30) / m30 * 100
                trend = f"   |   Trend 7d: {'▲ +' if delta > 2 else ('▼ ' if delta < -2 else '→ ')}" \
                        f"{delta:+.0f}%"
        bl_median = ""
        bl = (self.cfg.filter_bundesland or "").strip()
        if bl and bl != "Alle" and profile and profile != "-":
            from . import db as dbm
            mb = dbm.median_by_bundesland(self.conn, profile, bl)
            if mb is not None:
                bl_median = f"   |   Median {bl}: {mb:.2f} EUR"
        # Netto-Report: verkaufte Portfolio-Positionen diesen Monat
        from .notify import VIENNA as _V
        month_start = datetime.now(_V).replace(day=1, hour=0, minute=0, second=0).astimezone(UTC)
        row = self.conn.execute(
            "SELECT COALESCE(SUM(sold_price - buy_price - COALESCE(fees_eur,0)),0) AS s, COUNT(*) AS n"
            " FROM deal_feedback WHERE verdict='gekauft' AND sold_price IS NOT NULL AND sold_date >= ?",
            (month_start.date().isoformat(),)).fetchone()
        net_month = f"   |   Netto {datetime.now(_V).strftime('%m/%Y')}: {row['s']:.0f} EUR ({row['n']} Verkäufe)"
        # beste Kauf-Zeiten (Top-3 Stunden der Events, letzte 30 Tage)
        since30 = db_module.utcnow() - timedelta(days=30)
        hours = self.conn.execute(
            "SELECT CAST(substr(created_at, 12, 2) AS INTEGER) AS h, COUNT(*) AS n FROM events"
            " WHERE kind IN ('new','price_drop') AND created_at >= ? GROUP BY h ORDER BY n DESC LIMIT 3",
            (since30.isoformat(),)).fetchall()
        best_hours = f"   |   beste Zeiten: {', '.join(f'{h[chr(104)]}:00 ({h[chr(110)]})' for h in hours)}" if hours else ""
        last_scan = db_module.get_state(self.conn, "last_scan_ok")
        if last_scan:
            try:
                age_min = max(0, int((db_module.utcnow() - datetime.fromisoformat(last_scan)).total_seconds() // 60))
                health = f"   |   letzter Scan: vor {age_min} min"
            except (ValueError, TypeError):
                health = ""
        else:
            health = "   |   letzter Scan: -"
        errs = db_module.get_state(self.conn, "errors_today") or "0"
        if db_module.get_state(self.conn, "errors_today_date") != db_module.utcnow().date().isoformat():
            errs = "0"
        health += f"   |   Fehler heute: {errs}"
        self.counter_label.configure(
            text=f"Deals heute: {deals_today}   |   aktiv: {active}/{len(self.cfg.profiles)}"
                 f"{trend}{bl_median}{net_month}{best_hours}{health}")
        self._update_calibration()
        try:
            self._draw_chart()
            self._update_price_list(profile)
        except Exception as exc:
            self._log(f"⚠️ Statistik-Render: {exc}")
        self.after(15000, self._refresh_stats)

    def _update_price_list(self, profile):
        """Alle aktuellen Preise des Profils + Durchschnitt/Median."""
        if not hasattr(self, "price_list_box"):
            return
        self.price_list_box.configure(state="normal")
        self.price_list_box.delete("1.0", "end")
        if not profile or profile == "-":
            self.price_list_box.configure(state="disabled")
            return
        rows = self.conn.execute(
            "SELECT title, price FROM ads WHERE profile = ? AND price IS NOT NULL AND price > 0"
            " ORDER BY last_seen DESC LIMIT 500", (profile,)).fetchall()
        prices = [r["price"] for r in rows]
        if prices:
            import statistics
            avg = sum(prices) / len(prices)
            med = statistics.median(prices)
            head = f"\u00d8 Durchschnitt: {avg:.2f} EUR | Median: {med:.2f} EUR | {len(prices)} Anzeigen\n\n"
            self.price_list_box.insert("end", head)
            for r in rows:
                self.price_list_box.insert("end", f"{r['price']:>8.2f} EUR  {r['title'][:60]}\n")
        else:
            self.price_list_box.insert("end", "Noch keine Preisdaten f\u00fcr dieses Profil.")
        self.price_list_box.configure(state="disabled")

    def _update_calibration(self):
        """Trefferquote (echte Deals / Feedback) der letzten 30 Tage je Profil + Hinweis."""
        since = db_module.utcnow() - timedelta(days=30)
        lines = []
        for p in self.cfg.profiles:
            stats = db_module.feedback_stats_since(self.conn, p.name, since)
            total = sum(stats.values())
            if total < 4:
                continue
            real = stats.get("echter_deal", 0) + stats.get("gekauft", 0)
            quote = real / total
            hint = calibration_hint(real, total, threshold=p.deal_threshold_percent)
            lines.append((quote, f"{p.name}: {real}/{total} echte Deals ({quote:.0%}) - {hint}"))
        lines.sort(key=lambda t: t[0], reverse=True)  # bestes Profil zuerst
        lines = [t[1] for t in lines]
        self.calibration_label.configure(
            text="Kalibrierung (letzte 30 Tage):\n" + ("\n".join(lines) if lines else "noch kein Feedback vorhanden"))

    def _draw_chart(self):
        canvas = self.chart_canvas
        canvas.delete("all")
        profile = self.stats_profile_var.get()
        if not profile or profile == "-":
            return
        history = db_module.get_price_stat_history_daily(self.conn, profile, days=30)  # taeglich geglaettet
        width = max(canvas.winfo_width(), 400)
        height = max(canvas.winfo_height(), 200)
        if not history:
            canvas.create_text(width // 2, height // 2,
                               text="Noch keine Daten für dieses Profil.",
                               fill="#aaaaaa", font=("Segoe UI", 13))
            return
        values = [row["median"] for row in history]
        vmin, vmax = min(values), max(values)
        if vmax == vmin:
            vmax = vmin + 1
        pad = 50
        for frac in (0.25, 0.5, 0.75):
            y = height - pad - frac * (height - 2 * pad)
            canvas.create_line(pad, y, width - pad, y, fill="#3a3a3a", dash=(2, 4))
            canvas.create_text(pad - 8, y, anchor="e",
                               text=f"{vmin + frac * (vmax - vmin):.0f} €", fill="#888888",
                               font=("Segoe UI", 10))
        points = []
        for i, value in enumerate(values):
            x = pad + (i * (width - 2 * pad) / (len(values) - 1) if len(values) > 1 else (width - 2 * pad) / 2)
            y = height - pad - (value - vmin) / (vmax - vmin) * (height - 2 * pad)
            points.append((x, y))
        for i in range(len(points) - 1):
            canvas.create_line(points[i], points[i + 1], fill="#1f6feb", width=3)
        for x, y in points:
            canvas.create_oval(x - 3, y - 3, x + 3, y + 3, fill="#1f6feb", outline="")
        canvas.create_text(pad, 18, anchor="w", text=f"Median-Preisverlauf: {profile}",
                           fill="#e0e0e0", font=("Segoe UI", 13, "bold"))
        canvas.create_text(width - pad, height - 12, anchor="e",
                           text=f"aktuell: {values[-1]:.2f} € ({len(values)} Messungen)",
                           fill="#aaaaaa", font=("Segoe UI", 11))


def _install_crash_handler():
    """Delegiert an crashlog (stdlib-only, auch vor den GUI-Imports aktiv)."""
    from .crashlog import install_crash_handler as _install
    try:
        log_path = resolve_data_dir()[0] / "dealbot.log"
    except Exception:
        log_path = None
    _install(log_path)


def main():
    if ctk is None:
        raise SystemExit("customtkinter ist nicht installiert: pip install customtkinter")
    setup_logging(verbose=False)
    _install_crash_handler()
    app = DealbotApp()
    app.protocol("WM_DELETE_WINDOW", app.on_close)
    app.mainloop()


if __name__ == "__main__":
    main()

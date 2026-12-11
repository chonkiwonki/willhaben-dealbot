from __future__ import annotations

import queue
import random
import threading
import webbrowser
from datetime import datetime, timezone
from pathlib import Path

from . import db as db_module
from .api import search_ads, search_ads_paged
from .config import (PROGRAM_DIR, Config, SearchProfile, bundled_file, load_config,
                     load_example_profiles, save_config)
from .monitor import run_once
from .notify import (ICON_PATH, AcousticAlert, MultiNotifier, NtfyNotifier,
                     WindowsToastNotifier, flash_window)
from .cli import setup_logging
from .notify import vienna_now
from .selftest import ampel, run_selftest

try:
    import customtkinter as ctk
    from tkinter import ttk
except ImportError:
    ctk = None
    ttk = None

LOG_MAX_LINES = 200
DEFAULT_CONFIG = PROGRAM_DIR / "config.ini"


class QueueNotifier:
    def __init__(self, out_queue: queue.Queue, notifier: "MultiNotifier | None"):
        self.out_queue = out_queue
        self.notifier = notifier

    def notify(self, hit) -> bool:
        self.out_queue.put(("hit", hit))
        if self.notifier is not None:
            try:
                return self.notifier.notify(hit)
            except Exception as exc:
                self.out_queue.put(("log", f"Benachrichtigungs-Fehler: {exc}"))
        return False


class MonitorThread(threading.Thread):
    def __init__(self, cfg: Config, db_path: str, out_queue: queue.Queue,
                 notifier: "MultiNotifier | None"):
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
        while not self.stop_event.is_set():
            try:
                warnings: list[str] = []
                results = run_once(self.cfg, conn, search_ads, notifier=notifier, now=None,
                                   between_profiles=lambda: self._sleep_jitter(), warnings=warnings,
                                   progress_cb=lambda p, d, t: self.out_queue.put(
                                       ("log", f"Profil {p}: Warm-up läuft... {d}/{t}")),
                                   paged_search_fn=lambda p, cb, m: search_ads_paged(p, max_ads=m, progress=cb))
                for warning in warnings:
                    self.out_queue.put(("log", f"⚠️ {warning}"))
                for profile_name, hits in results.items():
                    for hit in hits:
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


DEFAULT_SETUP_PROFILES = ("thermomix", "skitouren", "dewalt_set", "iphone13")


def default_setup_selection(examples: list[SearchProfile]) -> list[str]:
    return [p.name for p in examples if p.name in DEFAULT_SETUP_PROFILES]


def build_setup_config(topic: str, selected_names: list[str],
                       examples: list[SearchProfile]) -> Config:
    profiles = [p for p in examples if p.name in selected_names]
    if not profiles:
        profiles = [SearchProfile(name="profil1", keywords="willhaben")]
    return Config(ntfy_topic=topic, profiles=profiles)


class SetupDialog(ctk.CTkToplevel if ctk else object):
    def __init__(self, master, on_save):
        super().__init__(master)
        self.on_save = on_save
        self.title("Erst-Einrichtung - willhaben-dealbot")
        self.geometry("560x560")
        ctk.CTkLabel(self, text="🛒 Willkommen beim willhaben-dealbot!",
                     font=ctk.CTkFont(size=16, weight="bold")).pack(pady=(16, 4))
        ctk.CTkLabel(self, text="ntfy.sh Topic (Push aufs Handy):",
                     font=ctk.CTkFont(size=12)).pack(anchor="w", padx=25)
        self.topic_entry = ctk.CTkEntry(self, width=500, height=32, corner_radius=6,
                                       placeholder_text="z. B. willhaben-dana-x7k2p")
        self.topic_entry.pack(padx=25, pady=(0, 10))
        ctk.CTkLabel(self, text="Vorgefertigte Suchprofile übernehmen:",
                     font=ctk.CTkFont(size=12, weight="bold")).pack(anchor="w", padx=25)
        self.examples = load_example_profiles()
        defaults = default_setup_selection(self.examples)
        box = ctk.CTkScrollableFrame(self, width=500, height=260)
        box.pack(padx=25, pady=5, fill="x")
        self.checks = {}
        for p in self.examples:
            var = ctk.BooleanVar(value=p.name in defaults)
            cb = ctk.CTkCheckBox(box, text=f"{p.name}  ({p.keywords}, {p.price_min}-{p.price_max} €)",
                                variable=var)
            cb.pack(anchor="w", pady=2)
            self.checks[p.name] = var
        ctk.CTkButton(self, text="Speichern und starten", height=36, corner_radius=8,
                      command=self._save).pack(pady=12)

    def _save(self):
        try:
            selected = [name for name, var in self.checks.items() if var.get()]
            cfg = build_setup_config(self.topic_entry.get().strip(), selected, self.examples)
            save_config(cfg, DEFAULT_CONFIG)
            self.on_save(cfg)
        except Exception as exc:
            import traceback
            traceback.print_exc()
            ctk.CTkLabel(self, text=f"Fehler: {exc}", text_color="#ff6b6b").pack(pady=5)
        finally:
            self.destroy()


class DealbotApp(ctk.CTk if ctk else object):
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
        self.minsize(900, 560)
        self.header_font = ctk.CTkFont(size=20, weight="bold")
        self.mono_font = ctk.CTkFont(family="Consolas", size=11)
        self.base_font = ctk.CTkFont(size=13)

        if not self.config_path.is_file():
            self.withdraw()
            SetupDialog(self, self._after_setup)
        else:
            self._load_and_build()

    def _after_setup(self, cfg: Config):
        self.deiconify()
        self._load_and_build(cfg)

    def _load_and_build(self, cfg: Config | None = None):
        self.cfg = cfg or load_config(self.config_path)
        db_path = str(PROGRAM_DIR / self.cfg.db_path)
        self.conn = db_module.connect(db_path)
        notifiers = []
        self.ntfy = None
        if self.cfg.ntfy_topic:
            try:
                self.ntfy = NtfyNotifier(self.cfg.ntfy_topic)
                notifiers.append(self.ntfy)
            except ValueError:
                self.ntfy = None
        self.toast = WindowsToastNotifier(sound=self.cfg.sound_enabled)
        notifiers.append(self.toast)
        self.notifier = MultiNotifier(notifiers)
        self.acoustic = AcousticAlert(enabled=self.cfg.sound_enabled, volume=self.cfg.sound_volume)
        self._build_widgets()
        self._poll_queue()
        self._tick_countdown()
        self._run_selftest()
        self._setup_tray()

    def _build_widgets(self):
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=12, pady=(10, 0))
        ctk.CTkLabel(header, text="🛒 willhaben-dealbot", font=self.header_font).pack(side="left")
        self.ampel_label = ctk.CTkLabel(header, text="Selbsttest läuft ...", anchor="e",
                                        font=ctk.CTkFont(size=12))
        self.ampel_label.pack(side="right")

        top = ctk.CTkFrame(self)
        top.pack(fill="x", padx=10, pady=8)
        self.start_btn = ctk.CTkButton(top, text="▶ Start", width=110, height=34, corner_radius=8,
                                       font=self.base_font, command=self.toggle_monitoring)
        self.start_btn.pack(side="left", padx=5)
        self.status_label = ctk.CTkLabel(top, text="Status: gestoppt",
                                         font=ctk.CTkFont(size=13, weight="bold"))
        self.status_label.pack(side="left", padx=15)
        self.next_label = ctk.CTkLabel(top, text="", font=ctk.CTkFont(size=12))
        self.next_label.pack(side="left", padx=15)
        for text, cmd in [("📋 Diagnose kopieren", self.copy_diagnosis),
                          ("📣 ntfy-Test", lambda: self._test_channel(self.ntfy, "ntfy")),
                          ("🪟 Toast-Test", lambda: self._test_channel(self.toast, "Windows-Toast"))]:
            ctk.CTkButton(top, text=text, height=34, corner_radius=8, font=self.base_font,
                          command=cmd).pack(side="right", padx=5)

        settings = ctk.CTkFrame(self)
        settings.pack(fill="x", padx=10, pady=(0, 6))
        ctk.CTkLabel(settings, text="Einstellungen:", font=self.base_font).pack(side="left", padx=8)
        self.sound_var = ctk.BooleanVar(value=self.cfg.sound_enabled)
        ctk.CTkCheckBox(settings, text="🔊 Akustik-Alert", variable=self.sound_var,
                        command=self._save_settings, font=self.base_font).pack(side="left", padx=10)
        ctk.CTkLabel(settings, text="Lautstärke", font=self.base_font).pack(side="left", padx=(15, 0))
        self.volume_slider = ctk.CTkSlider(settings, from_=0, to=100, width=140,
                                           command=lambda v: self._save_settings())
        self.volume_slider.set(self.cfg.sound_volume)
        self.volume_slider.pack(side="left", padx=5)
        self.volume_value = ctk.CTkLabel(settings, text=f"{self.cfg.sound_volume} %",
                                         font=ctk.CTkFont(size=12), width=40)
        self.volume_value.pack(side="left")

        self.tabview = ctk.CTkTabview(self, segmented_button_fg_color="#1f6feb")
        self.tabview.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        self.tab_deals = self.tabview.add("Deals")
        self.tab_profiles = self.tabview.add("Suchprofile")
        self.tab_stats = self.tabview.add("Statistik")
        self._build_deals_tab()
        self._build_profiles_tab()
        self._build_stats_tab()

    def _style_tree(self, tree):
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("Treeview", background="#2b2b2b", foreground="#e0e0e0",
                        fieldbackground="#2b2b2b", rowheight=26, font=("Segoe UI", 11))
        style.configure("Treeview.Heading", background="#1f6feb", foreground="#ffffff",
                        font=("Segoe UI", 11, "bold"))
        style.map("Treeview", background=[("selected", "#1f6feb")])

    def _build_deals_tab(self):
        self._style_tree(None)
        columns = ("zeit", "titel", "preis", "score")
        self.deal_tree = ttk.Treeview(self.tab_deals, columns=columns, show="headings", height=12)
        for col, text, width in [("zeit", "Zeit", 140), ("titel", "Titel", 560),
                                 ("preis", "Preis", 110), ("score", "Deal-Score", 110)]:
            self.deal_tree.heading(col, text=text)
            self.deal_tree.column(col, width=width, anchor="w")
        scrollbar = ttk.Scrollbar(self.tab_deals, orient="vertical", command=self.deal_tree.yview)
        self.deal_tree.configure(yscrollcommand=scrollbar.set)
        self.deal_tree.pack(side="left", fill="both", expand=True, padx=(5, 0), pady=5)
        scrollbar.pack(side="right", fill="y", pady=5, padx=(0, 5))
        self.deal_tree.bind("<Double-1>", self._open_selected_ad)
        self.deal_urls = {}
        ctk.CTkLabel(self.tab_deals, text="Log (letzte Meldungen):",
                     font=self.base_font).pack(anchor="w", padx=6, pady=(2, 0))
        self.log_box = ctk.CTkTextbox(self.tab_deals, height=10, font=self.mono_font)
        self.log_box.pack(fill="both", expand=True, padx=5, pady=5)
        self.log_box.configure(state="disabled")

    def _build_profiles_tab(self):
        left = ctk.CTkFrame(self.tab_profiles)
        left.pack(side="left", fill="y", padx=5, pady=5)
        ctk.CTkLabel(left, text="Suchprofile", font=ctk.CTkFont(size=14, weight="bold")).pack(pady=6)
        self.profile_list = ttk.Treeview(left, columns=("name", "keywords"), show="headings", height=18)
        self.profile_list.heading("name", text="Name")
        self.profile_list.heading("keywords", text="Suchbegriff")
        self.profile_list.column("name", width=120)
        self.profile_list.column("keywords", width=190)
        self.profile_list.pack(fill="both", expand=True, padx=5, pady=5)
        self.profile_list.bind("<<TreeviewSelect>>", self._load_selected_profile)
        btns = ctk.CTkFrame(left, fg_color="transparent")
        btns.pack(fill="x", padx=5, pady=5)
        ctk.CTkButton(btns, text="➕ Neu", width=90, corner_radius=8,
                      command=self._new_profile).pack(side="left", padx=2)
        ctk.CTkButton(btns, text="🗑 Löschen", width=90, corner_radius=8,
                      command=self._delete_profile).pack(side="left", padx=2)

        right = ctk.CTkScrollableFrame(self.tab_profiles)
        right.pack(side="left", fill="both", expand=True, padx=5, pady=5)
        self.form = {}
        fields = [("Name", "name"), ("Suchbegriff", "keywords"), ("Kategorie-ID", "category_id"),
                  ("Preis min (€)", "price_min"), ("Preis max (€)", "price_max"),
                  ("Ausschlusswörter (Komma)", "exclude_keywords"), ("Bundesland", "bundesland"),
                  ("Deal-Schwelle (%)", "deal_threshold_percent")]
        for label, key in fields:
            ctk.CTkLabel(right, text=label, font=self.base_font).pack(anchor="w", padx=10, pady=(8, 0))
            entry = ctk.CTkEntry(right, width=440, height=30, corner_radius=6)
            entry.pack(padx=10)
            self.form[key] = entry
        ctk.CTkButton(right, text="💾 In config.ini speichern", height=36, corner_radius=8,
                      font=self.base_font, command=self._save_profiles).pack(pady=14)
        self._reload_profile_list()

    def _build_stats_tab(self):
        top = ctk.CTkFrame(self.tab_stats)
        top.pack(fill="x", padx=5, pady=5)
        names = [p.name for p in self.cfg.profiles]
        self.stats_profile_var = ctk.StringVar(value=names[0] if names else "")
        ctk.CTkOptionMenu(top, values=names or ["-"], variable=self.stats_profile_var,
                          command=lambda _: self._draw_chart()).pack(side="left", padx=5)
        ctk.CTkButton(top, text="↻ Aktualisieren", corner_radius=8,
                      command=self._refresh_stats).pack(side="left", padx=5)
        self.counter_label = ctk.CTkLabel(top, text="", font=self.base_font)
        self.counter_label.pack(side="left", padx=20)
        self.chart_canvas = ctk.CTkCanvas(self.tab_stats, bg="#212121", highlightthickness=1,
                                         highlightbackground="#3a3a3a")
        self.chart_canvas.pack(fill="both", expand=True, padx=5, pady=5)
        self.after(300, self._refresh_stats)

    def toggle_monitoring(self):
        if self.thread and self.thread.is_alive():
            self.thread.stop()
            self.start_btn.configure(text="▶ Start")
            self._log("Monitoring wird beendet ...")
            return
        self.thread = MonitorThread(self.cfg, str(PROGRAM_DIR / self.cfg.db_path),
                                    self.out_queue, self.notifier)
        self.thread.start()
        self.start_btn.configure(text="⏹ Stop")
        self._log("Monitoring gestartet.")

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
        self.cfg.sound_enabled = bool(self.sound_var.get())
        self.cfg.sound_volume = int(self.volume_slider.get())
        self.volume_value.configure(text=f"{self.cfg.sound_volume} %")
        self.acoustic.enabled = self.cfg.sound_enabled
        self.acoustic.volume = self.cfg.sound_volume
        self.toast.sound = self.cfg.sound_enabled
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
                    from .api import SEARCH_URL, build_search_params, http_get_json
                    params = build_search_params(self.cfg.profiles[0])
                    params["rowsPerPage"] = 1
                    http_get_json(SEARCH_URL, params=params, timeout=15)
            results = run_selftest(self.cfg, api_check=api_check)
            self.out_queue.put(("ampel", ampel(results)))
        threading.Thread(target=work, daemon=True).start()

    def _setup_tray(self):
        try:
            import pystray
            from PIL import Image
            image = Image.open(str(ICON_PATH)) if ICON_PATH.is_file() else Image.new("RGB", (32, 32), (31, 111, 235))
            menu = pystray.Menu(
                pystray.MenuItem("Öffnen", lambda: self.after(0, self._show_from_tray)),
                pystray.MenuItem("Monitoring Start/Stopp", lambda: self.after(0, self.toggle_monitoring)),
                pystray.MenuItem("Beenden", lambda: self.after(0, self._quit_from_tray)),
            )
            self.tray_icon = pystray.Icon("willhaben-dealbot", image, "willhaben-dealbot", menu)
        except ImportError:
            self.tray_icon = None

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
        if self.tray_icon is not None:
            self.withdraw()
            if not self._tray_running:
                self._tray_running = True
                threading.Thread(target=self.tray_icon.run, daemon=True).start()
            self._log("Fenster minimiert (Systray). Toasts laufen weiter.")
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
                kind, payload = self.out_queue.get_nowait()
                if kind == "hit":
                    self._add_deal_row(payload)
                elif kind == "log":
                    self._log(payload)
                elif kind == "status":
                    self.status_label.configure(text=f"Status: {payload}")
                elif kind == "next":
                    self.countdown = int(payload)
                elif kind == "ampel":
                    self.ampel_label.configure(text=payload)
        except queue.Empty:
            pass
        self.after(200, self._poll_queue)

    def _tick_countdown(self):
        if self.thread and self.thread.is_alive() and self.countdown > 0:
            self.countdown -= 1
            self.next_label.configure(text=f"nächste Abfrage in {self.countdown} s")
        else:
            self.next_label.configure(text="")
        self.after(1000, self._tick_countdown)

    def _add_deal_row(self, hit):
        now = datetime.now(timezone.utc)
        zeit = now.strftime("%d.%m. %H:%M")
        preis = f"{hit.ad.price:.2f} €" if hit.ad.price is not None else "k. A."
        score = f"{hit.deal_score:.0f} %" if hit.deal_score is not None else "-"
        iid = self.deal_tree.insert("", "end", values=(zeit, hit.ad.title, preis, score))
        self.deal_urls[iid] = hit.ad.url
        self._log(f"Deal ({hit.kind}): {hit.ad.title} | {preis} | Score {score}")
        try:
            self.acoustic.play()
            flash_window(self.winfo_id())
        except Exception:
            pass

    def _reload_profile_list(self):
        self.profile_list.delete(*self.profile_list.get_children())
        for p in self.cfg.profiles:
            self.profile_list.insert("", "end", iid=p.name, values=(p.name, p.keywords))

    def _load_selected_profile(self, _event):
        selection = self.profile_list.selection()
        if not selection:
            return
        profile = next((p for p in self.cfg.profiles if p.name == selection[0]), None)
        if profile is None:
            return
        values = {"name": profile.name, "keywords": profile.keywords,
                  "category_id": profile.category_id,
                  "price_min": "" if profile.price_min is None else str(profile.price_min),
                  "price_max": "" if profile.price_max is None else str(profile.price_max),
                  "exclude_keywords": ", ".join(profile.exclude_keywords),
                  "bundesland": profile.bundesland,
                  "deal_threshold_percent": str(profile.deal_threshold_percent)}
        for key, entry in self.form.items():
            entry.delete(0, "end")
            entry.insert(0, values[key])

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
        existing.category_id = self.form["category_id"].get().strip()
        pmin = self.form["price_min"].get().strip().replace(",", ".")
        pmax = self.form["price_max"].get().strip().replace(",", ".")
        existing.price_min = float(pmin) if pmin else None
        existing.price_max = float(pmax) if pmax else None
        existing.exclude_keywords = [w.strip().lower() for w in
                                     self.form["exclude_keywords"].get().split(",") if w.strip()]
        existing.bundesland = self.form["bundesland"].get().strip()
        thr = self.form["deal_threshold_percent"].get().strip().replace(",", ".")
        existing.deal_threshold_percent = float(thr) if thr else 35.0
        save_config(self.cfg, self.config_path)
        self._reload_profile_list()
        self._log(f"config.ini gespeichert ({len(self.cfg.profiles)} Profile).")

    def _refresh_stats(self):
        today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        deals_today = db_module.count_events_since(self.conn, today)
        active = len(self.cfg.profiles)
        self.counter_label.configure(
            text=f"Deals heute: {deals_today}   |   aktive Profile: {active}")
        self._draw_chart()

    def _draw_chart(self):
        canvas = self.chart_canvas
        canvas.delete("all")
        profile = self.stats_profile_var.get()
        if not profile or profile == "-":
            return
        history = db_module.get_price_stat_history(self.conn, profile)
        width = max(canvas.winfo_width(), 400)
        height = max(canvas.winfo_height(), 200)
        if len(history) < 2:
            canvas.create_text(width // 2, height // 2,
                               text="Noch nicht genug Daten für ein Diagramm.",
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
            x = pad + i * (width - 2 * pad) / (len(values) - 1)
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


def main():
    if ctk is None:
        raise SystemExit("customtkinter ist nicht installiert: pip install customtkinter")
    setup_logging(verbose=False)
    app = DealbotApp()
    app.protocol("WM_DELETE_WINDOW", app.on_close)
    app.mainloop()


if __name__ == "__main__":
    main()

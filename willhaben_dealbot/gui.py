from __future__ import annotations

import queue
import random
import threading
import webbrowser
from datetime import datetime, timezone
from pathlib import Path

from . import db as db_module
from .api import search_ads
from .config import Config, SearchProfile, load_config, save_config
from .monitor import run_once
from .notify import (ICON_PATH, AcousticAlert, MultiNotifier, NtfyNotifier,
                     WindowsToastNotifier, flash_window)
from .selftest import ampel, run_selftest

try:
    import customtkinter as ctk
    from tkinter import ttk
except ImportError:
    ctk = None
    ttk = None

LOG_MAX_LINES = 200
PROGRAM_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = PROGRAM_DIR / "config.ini"


class QueueNotifier:
    def __init__(self, out_queue: queue.Queue, notifier: MultiNotifier | None):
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
        while not self.stop_event.is_set():
            try:
                warnings: list[str] = []
                results = run_once(self.cfg, conn, search_ads, notifier=notifier, now=None,
                                   between_profiles=lambda: self._sleep_jitter(), warnings=warnings)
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
        delay = random.uniform(0, 60)
        self.stop_event.wait(delay)

    def stop(self):
        self.stop_event.set()


class SetupDialog(ctk.CTkToplevel if ctk else object):
    def __init__(self, master, on_save):
        super().__init__(master)
        self.on_save = on_save
        self.title("Erst-Einrichtung - willhaben-dealbot")
        self.geometry("480x430")
        ctk.CTkLabel(self, text="Willkommen! Bitte einmalig ausfüllen:",
                     font=ctk.CTkFont(size=15, weight="bold")).pack(pady=(15, 10))
        self.entries = {}
        for label, key in [("ntfy.sh Topic (z. B. willhaben-dana-x7k2p)", "topic"),
                           ("Suchbegriff (z. B. iPhone 14)", "keywords"),
                           ("Preis von (EUR, leer = egal)", "pmin"),
                           ("Preis bis (EUR, leer = egal)", "pmax")]:
            ctk.CTkLabel(self, text=label).pack(anchor="w", padx=20)
            entry = ctk.CTkEntry(self, width=440)
            entry.pack(padx=20, pady=(0, 6))
            self.entries[key] = entry
        ctk.CTkButton(self, text="Speichern und starten", command=self._save).pack(pady=12)

    def _save(self):
        def val(key):
            return self.entries[key].get().strip()
        cfg = Config(
            ntfy_topic=val("topic"),
            profiles=[SearchProfile(
                name="profil1", keywords=val("keywords") or "willhaben",
                price_min=float(val("pmin").replace(",", ".")) if val("pmin") else None,
                price_max=float(val("pmax").replace(",", ".")) if val("pmax") else None,
            )],
        )
        save_config(cfg, DEFAULT_CONFIG)
        self.on_save(cfg)
        self.destroy()


class DealbotApp(ctk.CTk if ctk else object):
    def __init__(self, config_path: str | Path = DEFAULT_CONFIG):
        super().__init__()
        self.config_path = Path(config_path)
        self.cfg: Config | None = None
        self.thread: MonitorThread | None = None
        self.out_queue: queue.Queue = queue.Queue()
        self.countdown = 0

        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")
        self.title("willhaben-dealbot")
        self.geometry("1100x700")

        if not self.config_path.is_file():
            self.withdraw()
            SetupDialog(self, self._after_setup)
            self.mainloop_hook = True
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
        top = ctk.CTkFrame(self)
        top.pack(fill="x", padx=10, pady=10)
        self.start_btn = ctk.CTkButton(top, text="▶ Start", width=120, command=self.toggle_monitoring)
        self.start_btn.pack(side="left", padx=5)
        self.status_label = ctk.CTkLabel(top, text="Status: gestoppt")
        self.status_label.pack(side="left", padx=15)
        self.next_label = ctk.CTkLabel(top, text="")
        self.next_label.pack(side="left", padx=15)
        ctk.CTkButton(top, text="🪟 Toast-Test", command=lambda: self._test_channel(self.toast, "Windows-Toast")).pack(side="right", padx=5)
        ctk.CTkButton(top, text="📣 ntfy-Test", command=lambda: self._test_channel(self.ntfy, "ntfy")).pack(side="right", padx=5)

        settings = ctk.CTkFrame(self)
        settings.pack(fill="x", padx=10, pady=(0, 5))
        ctk.CTkLabel(settings, text="Einstellungen:").pack(side="left", padx=5)
        self.sound_var = ctk.BooleanVar(value=self.cfg.sound_enabled)
        ctk.CTkCheckBox(settings, text="🔊 Akustik-Alert", variable=self.sound_var,
                        command=self._save_settings).pack(side="left", padx=10)
        ctk.CTkLabel(settings, text="Lautstärke").pack(side="left", padx=(15, 0))
        self.volume_slider = ctk.CTkSlider(settings, from_=0, to=100, width=120,
                                           command=lambda v: self._save_settings())
        self.volume_slider.set(self.cfg.sound_volume)
        self.volume_slider.pack(side="left", padx=5)

        self.tabview = ctk.CTkTabview(self)
        self.tabview.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        self.tab_deals = self.tabview.add("Deals")
        self.tab_profiles = self.tabview.add("Suchprofile")
        self.tab_stats = self.tabview.add("Statistik")
        self._build_deals_tab()
        self._build_profiles_tab()
        self._build_stats_tab()

    def _build_deals_tab(self):
        columns = ("zeit", "titel", "preis", "score")
        self.deal_tree = ttk.Treeview(self.tab_deals, columns=columns, show="headings", height=12)
        for col, text, width in [("zeit", "Zeit", 150), ("titel", "Titel", 560),
                                 ("preis", "Preis", 100), ("score", "Deal-Score", 110)]:
            self.deal_tree.heading(col, text=text)
            self.deal_tree.column(col, width=width)
        self.deal_tree.pack(fill="both", expand=True, padx=5, pady=5)
        self.deal_tree.bind("<Double-1>", self._open_selected_ad)
        self.deal_urls = {}
        ctk.CTkLabel(self.tab_deals, text="Log (letzte Meldungen):").pack(anchor="w", padx=5)
        self.log_box = ctk.CTkTextbox(self.tab_deals, height=10)
        self.log_box.pack(fill="both", expand=True, padx=5, pady=5)
        self.log_box.configure(state="disabled")

    def _build_profiles_tab(self):
        left = ctk.CTkFrame(self.tab_profiles)
        left.pack(side="left", fill="y", padx=5, pady=5)
        ctk.CTkLabel(left, text="Suchprofile").pack(pady=5)
        self.profile_list = ttk.Treeview(left, columns=("name", "keywords"), show="headings", height=18)
        self.profile_list.heading("name", text="Name")
        self.profile_list.heading("keywords", text="Suchbegriff")
        self.profile_list.column("name", width=120)
        self.profile_list.column("keywords", width=180)
        self.profile_list.pack(fill="both", expand=True, padx=5, pady=5)
        self.profile_list.bind("<<TreeviewSelect>>", self._load_selected_profile)
        btns = ctk.CTkFrame(left)
        btns.pack(fill="x", padx=5, pady=5)
        ctk.CTkButton(btns, text="Neu", command=self._new_profile).pack(side="left", padx=2)
        ctk.CTkButton(btns, text="Löschen", command=self._delete_profile).pack(side="left", padx=2)

        right = ctk.CTkFrame(self.tab_profiles)
        right.pack(side="left", fill="both", expand=True, padx=5, pady=5)
        self.form = {}
        fields = [("Name", "name"), ("Suchbegriff", "keywords"), ("Kategorie-ID", "category_id"),
                  ("Preis min", "price_min"), ("Preis max", "price_max"),
                  ("Ausschlusswörter (Komma)", "exclude_keywords"), ("Bundesland", "bundesland"),
                  ("Deal-Schwelle %", "deal_threshold_percent")]
        for label, key in fields:
            ctk.CTkLabel(right, text=label).pack(anchor="w", padx=10, pady=(6, 0))
            entry = ctk.CTkEntry(right, width=420)
            entry.pack(padx=10)
            self.form[key] = entry
        ctk.CTkButton(right, text="💾 In config.ini speichern", command=self._save_profiles).pack(pady=12)
        self._reload_profile_list()

    def _build_stats_tab(self):
        top = ctk.CTkFrame(self.tab_stats)
        top.pack(fill="x", padx=5, pady=5)
        self.stats_profile_var = ctk.StringVar(value=self.cfg.profiles[0].name if self.cfg.profiles else "")
        ctk.CTkOptionMenu(top, values=[p.name for p in self.cfg.profiles],
                          variable=self.stats_profile_var, command=lambda _: self._draw_chart()).pack(side="left", padx=5)
        ctk.CTkButton(top, text="Aktualisieren", command=self._refresh_stats).pack(side="left", padx=5)
        self.counter_label = ctk.CTkLabel(top, text="")
        self.counter_label.pack(side="left", padx=20)
        self.chart_canvas = ctk.CTkCanvas(self.tab_stats, bg="#2b2b2b", highlightthickness=0)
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
        self.acoustic.enabled = self.cfg.sound_enabled
        self.acoustic.volume = self.cfg.sound_volume
        self.toast.sound = self.cfg.sound_enabled
        try:
            save_config(self.cfg, self.config_path)
        except Exception as exc:
            self._log(f"Einstellungen konnten nicht gespeichert werden: {exc}")

    def _open_selected_ad(self, _event):
        selection = self.deal_tree.selection()
        if selection and selection[0] in self.deal_urls:
            webbrowser.open(self.deal_urls[selection[0]])

    def _log(self, message: str):
        timestamp = datetime.now().strftime("%H:%M:%S")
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
        if not profile:
            return
        history = db_module.get_price_stat_history(self.conn, profile)
        width = max(canvas.winfo_width(), 400)
        height = max(canvas.winfo_height(), 200)
        if len(history) < 2:
            canvas.create_text(width // 2, height // 2,
                               text="Noch nicht genug Daten für ein Diagramm.",
                               fill="#aaaaaa")
            return
        values = [row["median"] for row in history]
        vmin, vmax = min(values), max(values)
        if vmax == vmin:
            vmax = vmin + 1
        pad = 40
        points = []
        for i, value in enumerate(values):
            x = pad + i * (width - 2 * pad) / (len(values) - 1)
            y = height - pad - (value - vmin) / (vmax - vmin) * (height - 2 * pad)
            points.append((x, y))
        for i in range(len(points) - 1):
            canvas.create_line(points[i], points[i + 1], fill="#1f6feb", width=2)
        canvas.create_text(pad, 15, anchor="w", text=f"Median-Preis {profile}: {vmax:.2f} €",
                           fill="#aaaaaa")
        canvas.create_text(width - pad, height - 10, anchor="e",
                           text=f"aktuell: {values[-1]:.2f} € ({len(values)} Messungen)",
                           fill="#aaaaaa")

    def on_close(self):
        if self.tray_icon is not None:
            self.withdraw()
            if not self._tray_running:
                self._tray_running = True
                threading.Thread(target=self.tray_icon.run, daemon=True).start()
            self._log("Fenster minimiert (Systray). Toasts laufen weiter.")
            return
        self._quit_from_tray()


def main():
    if ctk is None:
        raise SystemExit("customtkinter ist nicht installiert: pip install customtkinter")
    app = DealbotApp()
    app.protocol("WM_DELETE_WINDOW", app.on_close)
    app.mainloop()


if __name__ == "__main__":
    main()

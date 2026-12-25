from __future__ import annotations

from pathlib import Path
from collections import deque
import queue
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
import os
import uuid

from .config import APP_DIR, CONFIG_PATH, LOBBY_PHASE, PHASES, load_config, save_config
from .event_history import EventHistory
from .gameplay_sessions import GameplaySessionStore
from .log_monitor import RobloxLogMonitor
from .log_parser import parse_level_value
from .log_replay import replay_log_file
from .pixel_detector import PixelMonitor, PixelReading
from .state_engine import StateEngine
from .scenario_music import MusicPlaybackError, ScenarioMusicManager, JustPlaybackPlayer
from .scenario_engine import ScenarioEngine


class DetectorApp:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("Nullscape State Detector")
        self.root.geometry("1120x790")
        self.root.minsize(860, 640)
        self.config = load_config()
        self.events: queue.Queue = queue.Queue()
        self.debug_entries = deque(maxlen=1500)
        self._debug_revision = 0
        self._debug_rendered_revision = -1
        self._debug_last_summary = None
        self._debug_paused = False
        self._debug_window = None
        self._debug_tree = None
        self._debug_summary = None
        self._debug_filter = None
        self.engine = StateEngine()
        self.scenario_engine = ScenarioEngine()
        self._scenario_snapshot = None
        self.history = EventHistory(APP_DIR / "event_history.json")
        self.sessions = GameplaySessionStore(APP_DIR / "gameplay_sessions.json")
        self.scenario_music = None
        self.scenario_music_status = tk.StringVar(value="Scenario music: no matching rule")
        if os.name == "nt":
            try:
                self.scenario_music = ScenarioMusicManager(
                    self.config.get("music_rules", []),
                    JustPlaybackPlayer(
                        audio_fallback=self.config.get("audio_fallback", "disabled"),
                        vlc_path=self.config.get("vlc_path", ""),
                    ),
                    self._set_music_rule_status,
                )
            except (OSError, MusicPlaybackError) as exc:
                self.scenario_music_status.set(f"Scenario music unavailable: {exc}")
        self._active_session_id: str | None = None
        self._active_log_path: str | None = None
        self._active_log_token: str | None = None
        self._last_recorded_phase: str | None = None
        self._celestial_encounter = None
        self._celestial_fight_active = False
        self.log_monitor = RobloxLogMonitor(self.config["log_folders"], self._post)
        self.pixel_monitor = PixelMonitor(self.config, self._post)
        self._running = False
        self._last_pixel: PixelReading | None = None
        self._build_ui()
        self._apply_theme()
        self._bind_shortcuts()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(100, self._drain_events)

    def _build_ui(self):
        outer = ttk.Frame(self.root, padding=16)
        outer.pack(fill="both", expand=True)
        header = ttk.Frame(outer)
        header.pack(fill="x")
        ttk.Label(header, text="Nullscape State Detector", font=("Segoe UI", 19, "bold")).pack(side="left")
        self.theme_button = ttk.Button(header, text="Enable dark mode", command=self.toggle_theme)
        self.theme_button.pack(side="right")
        ttk.Label(outer, text="Lobby is assumed until a gameplay phase is detected · Pixel phase + Roblox log detection",
                  style="Subtitle.TLabel").pack(anchor="w", pady=(2, 10))

        self.pages = ttk.Notebook(outer)
        self.pages.pack(fill="both", expand=True)
        self.dashboard_page = ttk.Frame(self.pages, padding=(4, 8))
        self.music_page = ttk.Frame(self.pages, padding=(4, 8))
        self.activity_page = ttk.Frame(self.pages, padding=(4, 8))
        self.tools_page = ttk.Frame(self.pages, padding=(4, 8))
        self.pages.add(self.dashboard_page, text="Dashboard")
        self.pages.add(self.music_page, text="Music")
        self.pages.add(self.activity_page, text="Activity")
        self.pages.add(self.tools_page, text="Tools")

        top = ttk.Frame(self.dashboard_page)
        top.pack(fill="x", pady=(0, 10))
        for column in range(3):
            top.columnconfigure(column, weight=1, uniform="status")
        self._status_card_count = 0
        self.phase_value = self._status_card(top, "GAMEPLAY PHASE", LOBBY_PHASE)
        self.music_value = self._status_card(top, "FINAL STAND MUSIC", "No identifier detected")
        self.level_value = self._status_card(top, "ROBLOX LEVEL", "No level detected")
        self.difficulty_value = self._status_card(top, "DIFFICULTY", "Not detected")
        self.celestial_encounter_value = self._status_card(top, "CELESTIAL ENCOUNTER", "Not detected")
        self.celestial_value = self._status_card(top, "CELESTIAL FIGHT", "Not detected")
        self.scenario_value = tk.StringVar(value="Lobby · waiting for gameplay detection")
        scenario_strip = ttk.Frame(self.dashboard_page)
        scenario_strip.pack(fill="x", pady=(0, 8))
        ttk.Label(scenario_strip, text="ROBLOX:", font=("Segoe UI", 9, "bold")).pack(side="left")
        self.connection_value = tk.StringVar(value="Not connected")
        ttk.Label(scenario_strip, textvariable=self.connection_value, style="Muted.TLabel").pack(side="left", padx=(5, 14))
        ttk.Label(scenario_strip, text="CURRENT SCENARIO:", font=("Segoe UI", 9, "bold")).pack(side="left")
        ttk.Label(scenario_strip, textvariable=self.scenario_value, wraplength=720).pack(side="left", padx=(8, 0))

        pixel = ttk.LabelFrame(self.dashboard_page, text="Pixel detector", padding=12)
        pixel.pack(fill="x", pady=6)
        self.pixel_rgb = tk.StringVar(value="RGB: —")
        self.pixel_info = tk.StringVar(value="Coordinate: not configured")
        self.pixel_match = tk.StringVar(value="Calibration required")
        ttk.Label(pixel, textvariable=self.pixel_rgb, font=("Consolas", 12, "bold")).grid(row=0, column=0, sticky="w")
        ttk.Label(pixel, textvariable=self.pixel_info).grid(row=1, column=0, sticky="w", pady=(4, 0))
        ttk.Label(pixel, textvariable=self.pixel_match).grid(row=2, column=0, sticky="w", pady=(4, 0))
        ttk.Button(pixel, text="Calibrate pixel", command=self.open_calibration).grid(row=0, column=1, rowspan=3, padx=12)
        pixel.columnconfigure(0, weight=1)

        logs = ttk.LabelFrame(self.dashboard_page, text="Roblox log detector", padding=12)
        logs.pack(fill="x", pady=6)
        self.log_status = tk.StringVar(value="Waiting for Roblox log")
        self.log_path = tk.StringVar(value="No log selected")
        self.log_match = tk.StringVar(value="Last match: none")
        ttk.Label(logs, textvariable=self.log_status).pack(anchor="w")
        ttk.Label(logs, textvariable=self.log_path, wraplength=690).pack(anchor="w", pady=(4, 4))
        ttk.Label(logs, textvariable=self.log_match).pack(anchor="w")
        controls = ttk.Frame(logs)
        controls.pack(anchor="w", pady=(12, 0))
        self.run_button = ttk.Button(controls, text="Start detection", command=self.toggle_detection)
        self.run_button.pack(side="left")
        ttk.Label(controls, text="Use the Music and Tools tabs for additional controls.",
                  style="Muted.TLabel").pack(side="left", padx=10)
        music_frame = ttk.LabelFrame(self.music_page, text="Music playback", padding=12)
        music_frame.pack(fill="x", pady=6)
        self.playback_indicator = tk.StringVar(value="Stopped")
        ttk.Label(music_frame, textvariable=self.playback_indicator,
                  font=("Segoe UI", 10, "bold")).pack(anchor="w")
        self.now_playing = tk.StringVar(value="No automatic track selected")
        self.playback_progress = tk.StringVar(value="—")
        ttk.Label(music_frame, textvariable=self.now_playing).pack(anchor="w", pady=(3, 0))
        ttk.Label(music_frame, textvariable=self.playback_progress, style="Muted.TLabel").pack(anchor="w")
        self._seek_dragging = False
        self.seek_position = tk.DoubleVar(value=0)
        self.seek_scale = ttk.Scale(music_frame, from_=0, to=1, variable=self.seek_position)
        self.seek_scale.pack(fill="x", pady=(7, 2))
        self.seek_scale.bind("<ButtonPress-1>", self._begin_seek)
        self.seek_scale.bind("<ButtonRelease-1>", self._finish_seek)
        self.seek_hint = tk.StringVar(value="Seeking is available for built-in audio playback.")
        ttk.Label(music_frame, textvariable=self.seek_hint, style="Muted.TLabel").pack(anchor="w")
        ttk.Label(music_frame, textvariable=self.scenario_music_status,
                  style="Muted.TLabel").pack(anchor="w", pady=(3, 0))
        ttk.Button(music_frame, text="Manage music rules", command=self.open_music_rules).pack(anchor="w", pady=(8, 0))
        music_controls = ttk.Frame(music_frame)
        music_controls.pack(fill="x", pady=(9, 0))
        ttk.Button(music_controls, text="Pause music", command=self.pause_music).pack(side="left")
        ttk.Button(music_controls, text="Resume music", command=self.resume_music).pack(side="left", padx=6)
        ttk.Button(music_controls, text="Stop music", command=self.stop_music).pack(side="left")
        ttk.Label(music_controls, text="Auto volume").pack(side="left", padx=(14, 5))
        self.music_volume = tk.IntVar(value=70)
        self.music_volume_label = tk.StringVar(value="70%")
        ttk.Scale(music_controls, from_=0, to=100, variable=self.music_volume,
                  command=self._change_music_volume, length=125).pack(side="left")
        ttk.Label(music_controls, textvariable=self.music_volume_label, width=4).pack(side="left")
        ttk.Label(music_controls, text="Fade ms").pack(side="left", padx=(10, 5))
        self.fade_duration = tk.StringVar(value="1200")
        fade_input = ttk.Spinbox(music_controls, from_=0, to=5000, increment=100, width=6,
                                 textvariable=self.fade_duration, command=self._change_fade_duration)
        fade_input.pack(side="left")
        fade_input.bind("<Return>", self._change_fade_duration)
        fade_input.bind("<FocusOut>", self._change_fade_duration)
        ttk.Label(music_controls, text="Preview").pack(side="left", padx=(10, 5))
        self.preview_volume = tk.IntVar(value=50)
        self.preview_volume_label = tk.StringVar(value="50%")
        ttk.Scale(music_controls, from_=0, to=100, variable=self.preview_volume,
                  command=self._change_preview_volume, length=125).pack(side="left")
        ttk.Label(music_controls, textvariable=self.preview_volume_label, width=4).pack(side="left")
        history_frame = ttk.LabelFrame(self.activity_page, text="Gameplay event timeline", padding=10)
        history_frame.pack(fill="both", expand=True, pady=(6, 0))
        history_controls = ttk.Frame(history_frame)
        history_controls.pack(fill="x", pady=(0, 7))
        ttk.Label(history_controls, text="Show:").pack(side="left")
        self.history_filter = tk.StringVar(value="All events")
        filter_box = ttk.Combobox(
            history_controls, textvariable=self.history_filter,
            values=("All events", "Phase", "Final Stand", "Celestial Fight", "Level", "Difficulty", "Connection", "Scenario"),
            state="readonly", width=16
        )
        filter_box.pack(side="left", padx=(6, 12))
        filter_box.bind("<<ComboboxSelected>>", lambda _event: self._render_event_history())
        ttk.Button(history_controls, text="Clear history", command=self.clear_event_history).pack(side="right")
        self.history_count = tk.StringVar(value="0 events")
        ttk.Label(history_controls, textvariable=self.history_count, style="Muted.TLabel").pack(side="right", padx=10)
        columns = ("time", "event", "details", "session")
        self.history_tree = ttk.Treeview(history_frame, columns=columns, show="headings", height=8)
        self.history_tree.heading("time", text="TIME")
        self.history_tree.heading("event", text="EVENT")
        self.history_tree.heading("details", text="DETAILS")
        self.history_tree.heading("session", text="SESSION")
        self.history_tree.column("time", width=145, minwidth=125, stretch=False)
        self.history_tree.column("event", width=175, minwidth=125, stretch=False)
        self.history_tree.column("details", width=400, minwidth=140, stretch=True)
        self.history_tree.column("session", width=85, minwidth=70, stretch=False)
        history_scroll = ttk.Scrollbar(history_frame, orient="vertical", command=self.history_tree.yview)
        self.history_tree.configure(yscrollcommand=history_scroll.set)
        self.history_tree.pack(side="left", fill="both", expand=True)
        history_scroll.pack(side="right", fill="y")
        self._render_event_history()
        ttk.Label(self.dashboard_page, text="Final Stand music is read from Roblox logs; it does not replace the pixel phase.",
                  style="Muted.TLabel").pack(anchor="w", pady=(8, 0))

        tools_intro = ttk.Label(self.tools_page, text="Utilities and configuration",
                                font=("Segoe UI", 13, "bold"))
        tools_intro.pack(anchor="w", pady=(0, 10))
        tool_cards = ttk.Frame(self.tools_page)
        tool_cards.pack(fill="x")
        tool_actions = (
            ("Settings", self.open_settings, "Configure log folders, audio fallback, and appearance."),
            ("Music rules", self.open_music_rules, "Create, test, prioritize, and organize scenario tracks."),
            ("Gameplay sessions", self.open_sessions, "Browse saved gameplay session summaries."),
            ("Replay log", self.open_log_replay, "Replay a saved Roblox log in an isolated session."),
            ("Debug console", self.open_debug_console, "Inspect live detections, freshness, and diagnostic traces."),
            ("Save configuration", self.save, "Write current settings and music rules to config.json."),
        )
        for index, (label, command, description) in enumerate(tool_actions):
            card = ttk.LabelFrame(tool_cards, text=label, padding=12)
            card.grid(row=index // 2, column=index % 2, sticky="nsew",
                      padx=(0, 6 if index % 2 == 0 else 0),
                      pady=(0, 8))
            ttk.Label(card, text=description, wraplength=360).pack(anchor="w", pady=(0, 8))
            ttk.Button(card, text=label, command=command).pack(anchor="w")
        tool_cards.columnconfigure(0, weight=1)
        tool_cards.columnconfigure(1, weight=1)


    def _apply_theme(self):
        """Apply a consistent light or dark palette to all themed widgets."""
        dark = self.config.get("theme", "light") == "dark"
        palette = {
            "bg": "#171a21" if dark else "#f3f5f8",
            "surface": "#222733" if dark else "#ffffff",
            "surface_alt": "#2b3240" if dark else "#e9eef5",
            "fg": "#e8edf5" if dark else "#202938",
            "muted": "#a6b0c0" if dark else "#5c6675",
            "accent": "#68a9ff" if dark else "#1769c2",
            "field": "#1b202a" if dark else "#ffffff",
            "border": "#3a4352" if dark else "#cbd3df",
            "selected": "#315b88" if dark else "#cfe4ff",
        }
        self._palette = palette
        self.root.configure(background=palette["bg"])
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(".", background=palette["bg"], foreground=palette["fg"],
                        fieldbackground=palette["field"], bordercolor=palette["border"],
                        focuscolor=palette["accent"], font=("Segoe UI", 9))
        style.configure("TFrame", background=palette["bg"])
        style.configure("TLabel", background=palette["bg"], foreground=palette["fg"])
        style.configure("Subtitle.TLabel", foreground=palette["muted"])
        style.configure("Muted.TLabel", foreground=palette["muted"])
        style.configure("TLabelframe", background=palette["bg"], foreground=palette["fg"],
                        bordercolor=palette["border"])
        style.configure("TLabelframe.Label", background=palette["bg"], foreground=palette["fg"])
        style.configure("TButton", background=palette["surface_alt"], foreground=palette["fg"],
                        bordercolor=palette["border"], padding=(9, 5))
        style.map("TButton", background=[("active", palette["accent"]), ("pressed", palette["accent"])],
                  foreground=[("active", "#ffffff"), ("pressed", "#ffffff")])
        style.configure("TEntry", fieldbackground=palette["field"], foreground=palette["fg"],
                        insertcolor=palette["fg"], bordercolor=palette["border"])
        style.configure("TCombobox", fieldbackground=palette["field"], foreground=palette["fg"],
                        background=palette["surface_alt"], arrowcolor=palette["fg"])
        style.map("TCombobox", fieldbackground=[("readonly", palette["field"])],
                  foreground=[("readonly", palette["fg"])])
        style.configure("TSpinbox", fieldbackground=palette["field"], foreground=palette["fg"],
                        arrowcolor=palette["fg"])
        style.configure("Horizontal.TScale", background=palette["bg"], troughcolor=palette["surface_alt"])
        style.configure("Treeview", background=palette["surface"], fieldbackground=palette["surface"],
                        foreground=palette["fg"], bordercolor=palette["border"], rowheight=25)
        style.configure("Treeview.Heading", background=palette["surface_alt"], foreground=palette["fg"],
                        relief="flat")
        style.configure("TNotebook", background=palette["bg"], bordercolor=palette["border"])
        style.configure("TNotebook.Tab", background=palette["surface_alt"],
                        foreground=palette["fg"], padding=(14, 8))
        style.map("TNotebook.Tab",
                  background=[("selected", palette["surface"])],
                  foreground=[("selected", palette["accent"])])
        style.map("Treeview", background=[("selected", palette["selected"])],
                  foreground=[("selected", palette["fg"])])
        if hasattr(self, "theme_button"):
            self.theme_button.configure(text="Enable light mode" if dark else "Enable dark mode")

    def toggle_theme(self):
        self.config["theme"] = "light" if self.config.get("theme") == "dark" else "dark"
        self._apply_theme()
        self.save(silent=True)

    def _bind_shortcuts(self):
        self.root.bind("<Control-s>", lambda _event: self.save())
        self.root.bind("<F5>", lambda _event: self.toggle_detection())
        self.root.bind("<Control-comma>", lambda _event: self.open_settings())
        self.root.bind("<Control-Shift-d>", lambda _event: self.open_debug_console())
        self.root.bind("<Control-Shift-D>", lambda _event: self.open_debug_console())
        self.root.bind("<Control-1>", lambda _event: self.pages.select(self.dashboard_page))
        self.root.bind("<Control-2>", lambda _event: self.pages.select(self.music_page))
        self.root.bind("<Control-3>", lambda _event: self.pages.select(self.activity_page))
        self.root.bind("<Control-4>", lambda _event: self.pages.select(self.tools_page))

    def _status_card(self, parent, title, initial):
        index = self._status_card_count
        self._status_card_count += 1
        frame = ttk.LabelFrame(parent, text=title, padding=10)
        frame.grid(row=index // 3, column=index % 3, sticky="nsew",
                   padx=(0 if index % 3 == 0 else 5, 0 if index % 3 == 2 else 5),
                   pady=(0, 5 if index < 3 else 0))
        value = tk.StringVar(value=initial)
        ttk.Label(frame, textvariable=value, font=("Segoe UI", 12, "bold"),
                  wraplength=260).pack(anchor="w", fill="x")
        return value

    def _post(self, kind, value):
        self.events.put((kind, value))

    def _drain_events(self):
        try:
            while True:
                kind, value = self.events.get_nowait()
                if kind == "pixel":
                    self._last_pixel = value
                    self.engine.update_pixel(value)
                    self.phase_value.set(self.engine.state.phase)
                    if value.phase in PHASES:
                        self.sessions.on_phase(value.phase)
                        if value.phase != self._last_recorded_phase:
                            old_phase = self._last_recorded_phase or "Lobby / initial detection"
                            event_name = "Gameplay phase detected" if self._last_recorded_phase is None else "Phase changed"
                            self._record_event("Phase", event_name, f"{old_phase} → {value.phase}")
                            self._last_recorded_phase = value.phase
                    elif self._last_recorded_phase is not None:
                        self._record_event("Phase", "Returned to Lobby", f"{self._last_recorded_phase} → Lobby")
                        self._last_recorded_phase = None
                    if value.rgb:
                        self.pixel_rgb.set(f"RGB: {value.rgb[0]}, {value.rgb[1]}, {value.rgb[2]}")
                    else:
                        self.pixel_rgb.set("RGB: —")
                    self.pixel_info.set(f"Coordinate: {value.x}, {value.y}" if value.x is not None else "Coordinate: not configured")
                    self.pixel_match.set(value.error or ("Color matched" if value.within_tolerance else "No unique color match"))
                    self._update_scenario_music()
                elif kind == "diagnostic":
                    self._append_debug_entry(value)
                elif kind == "replay_complete":
                    if value.get("error"):
                        self._append_debug_entry({"category": "Warning", "message": f"Replay failed: {value['error']}", "line": value.get("path", "")})
                    else:
                        detections = value.get("detections", [])
                        self._append_debug_entry({
                            "category": "Replay",
                            "message": f"Replay complete: {value.get('lines_processed', 0)} lines · {len(detections)} detections"
                                      + (" · incomplete trailing line ignored" if value.get("incomplete_trailing_line") else ""),
                            "line": value.get("path", ""),
                        })
                        for item in detections:
                            self._append_debug_entry({
                                "timestamp": item.get("timestamp", time.time()),
                                "category": "Replay",
                                "message": item.get("message", "Detection"),
                                "line": item.get("line", ""),
                            })
                elif kind == "level_seen":
                    self.engine.touch_level(value)
                elif kind == "difficulty_seen":
                    self.engine.touch_difficulty(value)
                elif kind == "music":
                    was_in_final_stand = self.engine.state.in_final_stand
                    self.engine.update_music(value)
                    self._append_debug_entry({"category": "State", "message": self.engine.state.last_transition_reason, "line": ""})
                    self.sessions.on_final_stand(value.identifier)
                    self.music_value.set("IN FINAL STAND")
                    self.log_match.set(f"Detected: {value.identifier} ({value.label})")
                    if not was_in_final_stand:
                        self._record_event("Final Stand", "Final Stand entered", f"{value.identifier} — {value.label}")
                    self._update_scenario_music()
                elif kind == "level":
                    previous_level = self.engine.state.level
                    was_in_final_stand = self.engine.state.in_final_stand
                    if value is None:
                        self.engine.reset_session()
                    else:
                        self.engine.update_level(value)
                    self._append_debug_entry({"category": "State", "message": self.engine.state.last_transition_reason, "line": ""})
                    if value is not None:
                        self.sessions.on_level(value)
                    self.level_value.set(self.engine.state.level)
                    if value is not None and previous_level != "No level detected" and previous_level != self.engine.state.level and not self.engine.state.in_final_stand:
                        # A level transition ends the previous Final Stand detection.
                        # Clear both the status card and the detailed match text so
                        # the old music identifier is not left looking active.
                        self.music_value.set("Not in Final Stand")
                        if was_in_final_stand:
                            self.log_match.set(f"Final Stand ended: level advanced to {self.engine.state.level}")
                            self._record_event("Final Stand", "Final Stand ended", f"Level advanced to {self.engine.state.level}")
                        else:
                            self.log_match.set(f"Level changed: {previous_level} → {self.engine.state.level}")
                        self._record_event("Level", "Level changed", f"{previous_level} → {self.engine.state.level}")
                    elif value is None:
                        self.music_value.set("No Final Stand detected")
                        self.log_match.set("Last match: none")
                    self._update_scenario_music()
                elif kind == "celestial_stage":
                    self._celestial_encounter = value["encounter"] if value else None
                    self.engine.update_celestial(encounter=self._celestial_encounter)
                    self._update_scenario_music()
                    if value is None:
                        self.celestial_encounter_value.set("Not detected")
                    else:
                        label = value["label"]
                        self.celestial_encounter_value.set(label.upper())
                        details = f'{label}: {value["details"]}'
                        self._record_event("Celestial Fight", f'{label} detected', details)
                        self.sessions.on_celestial_encounter(value["encounter"], value["details"])
                elif kind == "celestial_fight":
                    active = bool(value)
                    previous = getattr(self, "_celestial_fight_active", False)
                    self._celestial_fight_active = active
                    self.engine.update_celestial(encounter=self._celestial_encounter, fight=active)
                    self._update_scenario_music()
                    self.celestial_value.set("FIGHT STARTED" if active else "Not detected")
                    if active and not previous:
                        details = "Final dialogue detected: YOU SHALL WILT IN THIS DANCE WITH ME."
                        self._record_event("Celestial Fight", "Celestial Fight started", details)
                        self.sessions.on_celestial_fight(True, details)
                elif kind == "celestial_fight_end":
                    self._celestial_fight_active = False
                    if value is None:
                        self._celestial_encounter = None
                    self.engine.update_celestial(encounter=self._celestial_encounter, fight=False)
                    self._update_scenario_music()
                    if value is None:
                        self._celestial_fight_active = False
                        self.celestial_value.set("Not detected")
                        self.sessions.on_celestial_fight(None, "Celestial state reset; fight end unconfirmed")
                    else:
                        self._celestial_fight_active = False
                        self.celestial_value.set("FIGHT ENDED")
                        details = f'{value["label"]}: {value["details"]}'
                        self._record_event("Celestial Fight", value["label"], details)
                        self.sessions.on_celestial_fight(False, details)
                elif kind == "difficulty":
                    previous_difficulty = getattr(self, "_current_difficulty", None)
                    self._current_difficulty = value
                    self.engine.update_difficulty(value)
                    if value is not None:
                        self.sessions.on_difficulty(value)
                    self.difficulty_value.set(value or "Not detected")
                    if value is not None and previous_difficulty != value:
                        event_name = "Difficulty detected" if previous_difficulty is None else "Difficulty changed"
                        details = value if previous_difficulty is None else f"{previous_difficulty} → {value}"
                        self._record_event("Difficulty", event_name, details)
                    self._update_scenario_music()
                elif kind == "status":
                    self.log_status.set(value.message)
                    self.log_path.set(value.path or "No log selected")
                    if value.message.startswith("Connected;"):
                        self.connection_value.set("Connected")
                        self._start_log_session(value.path, value.session_id)
                    elif value.message == "No Roblox log found":
                        self.connection_value.set("Disconnected")
                        self._end_log_session("Roblox disconnected")
        except queue.Empty:
            pass
        expired = self.engine.expire_stale()
        if expired:
            for source in expired:
                self._append_debug_entry({"category": "State", "message": f"{source.title()} signal expired; stale value cleared", "line": ""})
            if "pixel" in expired:
                self.phase_value.set(self.engine.state.phase)
                if self._last_recorded_phase is not None:
                    self._record_event("Phase", "Returned to Lobby", f"{self._last_recorded_phase} → Lobby (pixel signal stale)")
                    self._last_recorded_phase = None
            if "level" in expired:
                self.level_value.set(self.engine.state.level)
                if not self.engine.state.in_final_stand:
                    self.music_value.set("Not in Final Stand")
                self.log_match.set("Level signal expired; waiting for fresh level telemetry")
            if "difficulty" in expired:
                self._current_difficulty = None
                self.difficulty_value.set("Not detected")
            if "celestial" in expired:
                self.sessions.on_celestial_fight(None, "Celestial signal expired; fight end unconfirmed")
                self._celestial_encounter = None
                self._celestial_fight_active = False
                self.celestial_encounter_value.set("Not detected")
                self.celestial_value.set("Not detected")
            self._update_scenario_music()
        if self.scenario_music is not None:
            self.scenario_music.tick()
            label = self.scenario_music.playback_label()
            if self.playback_indicator.get() != label:
                self.playback_indicator.set(label)
            self._refresh_playback_details()
        else:
            self.now_playing.set("Audio playback unavailable")
            self.playback_progress.set("—")
        self._refresh_debug_console()
        self.root.after(100, self._drain_events)

    def _append_debug_entry(self, entry):
        if not isinstance(entry, dict):
            return
        self.debug_entries.append({
            "timestamp": entry.get("timestamp", time.time()),
            "category": str(entry.get("category", "Info"))[:40],
            "message": str(entry.get("message", ""))[:300],
            "line": str(entry.get("line", ""))[:500],
        })
        self._debug_revision += 1

    def open_debug_console(self):
        if self._debug_window is not None and self._debug_window.winfo_exists():
            self._debug_window.deiconify()
            self._debug_window.lift()
            return
        window = tk.Toplevel(self.root)
        self._debug_window = window
        window.title("Live detection debugger")
        window.geometry("1050x560")
        window.minsize(760, 380)
        outer = ttk.Frame(window, padding=12)
        outer.pack(fill="both", expand=True)
        self._debug_summary = tk.StringVar(value="Waiting for detection telemetry…")
        self._debug_last_summary = None
        ttk.Label(outer, textvariable=self._debug_summary, wraplength=1000).pack(anchor="w", pady=(0, 10))
        controls = ttk.Frame(outer)
        controls.pack(fill="x", pady=(0, 8))
        self._debug_filter = tk.StringVar(value="All")
        ttk.Label(controls, text="Filter:").pack(side="left")
        filter_box = ttk.Combobox(controls, textvariable=self._debug_filter,
                                  values=("All", "Detection", "State", "Trace", "Connection", "Warning", "Replay"),
                                  state="readonly", width=14)
        filter_box.pack(side="left", padx=(6, 12))
        filter_box.bind("<<ComboboxSelected>>", lambda _event: self._debug_filter_changed())
        pause_button = ttk.Button(controls, text="Pause display")
        pause_button.configure(command=lambda: self._toggle_debug_pause(pause_button))
        pause_button.pack(side="left")
        ttk.Button(controls, text="Clear", command=self._clear_debug_console).pack(side="left", padx=6)
        ttk.Button(controls, text="Export…", command=self._export_debug_console).pack(side="left")
        columns = ("time", "category", "message", "line")
        self._debug_tree = ttk.Treeview(outer, columns=columns, show="headings")
        for col, title in (("time", "TIME"), ("category", "TYPE"), ("message", "DETECTION / REASON"), ("line", "SOURCE LOG LINE")):
            self._debug_tree.heading(col, text=title)
        self._debug_tree.column("time", width=90, stretch=False)
        self._debug_tree.column("category", width=95, stretch=False)
        self._debug_tree.column("message", width=270, stretch=True)
        self._debug_tree.column("line", width=520, stretch=True)
        scroll = ttk.Scrollbar(outer, orient="vertical", command=self._debug_tree.yview)
        self._debug_tree.configure(yscrollcommand=scroll.set)
        self._debug_tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        window.protocol("WM_DELETE_WINDOW", self._close_debug_console)
        self._refresh_debug_console()

    def _debug_filter_changed(self):
        self._debug_rendered_revision = -1
        self._refresh_debug_console()

    def _toggle_debug_pause(self, button):
        self._debug_paused = not self._debug_paused
        button.configure(text="Resume display" if self._debug_paused else "Pause display")
        if not self._debug_paused:
            self._refresh_debug_console()

    def _clear_debug_console(self):
        self.debug_entries.clear()
        self._debug_revision += 1
        self._refresh_debug_console()

    def _close_debug_console(self):
        if self._debug_window is not None:
            self._debug_window.destroy()
        self._debug_window = None
        self._debug_tree = None
        self._debug_summary = None
        self._debug_filter = None
        self._debug_paused = False
        self._debug_rendered_revision = -1
        self._debug_last_summary = None

    def _export_debug_console(self):
        destination = filedialog.asksaveasfilename(
            parent=self._debug_window, title="Export detection diagnostics",
            defaultextension=".txt", filetypes=(("Text files", "*.txt"), ("All files", "*.*")),
            initialfile="nullscape-diagnostics.txt",
        )
        if not destination:
            return
        try:
            lines = ["Nullscape State Detector — Diagnostic Export", ""]
            for item in self.debug_entries:
                stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(item["timestamp"]))
                lines.append(f"[{stamp}] [{item['category']}] {item['message']}")
                if item["line"]:
                    lines.append(f"  {item['line']}")
            Path(destination).write_text("\n".join(lines) + "\n", encoding="utf-8")
            messagebox.showinfo("Diagnostics exported", f"Saved {len(self.debug_entries)} entries.", parent=self._debug_window)
        except OSError as exc:
            messagebox.showerror("Export failed", str(exc), parent=self._debug_window)

    def _refresh_debug_console(self):
        if self._debug_window is None or not self._debug_window.winfo_exists() or self._debug_paused:
            return
        state = self.engine.state
        monitor = self.log_monitor.status
        summary = (
            f"Phase: {state.phase}   |   Final Stand: {'YES' if state.in_final_stand else 'NO'}   |   "
            f"Level: {state.level}   |   Difficulty: {getattr(self, '_current_difficulty', None) or '—'}   |   "
            f"Celestial: {self._celestial_encounter or '—'} / {'FIGHT' if self._celestial_fight_active else 'not fighting'}   |   "
            f"Scenario: {self.scenario_value.get()}   |   "
            f"Confidence: {self.engine.confidence_summary()}   |   "
            f"Log lines processed: {monitor.lines_processed}   |   Backlog: {monitor.pending_lines}   |   Poll: {self.log_monitor.poll_seconds:.2f}s"
        )
        if summary != self._debug_last_summary:
            self._debug_summary.set(summary)
            self._debug_last_summary = summary
        if self._debug_tree is None or self._debug_revision == self._debug_rendered_revision:
            return
        selected = self._debug_filter.get() if self._debug_filter is not None else "All"
        entries = [item for item in self.debug_entries if selected == "All" or item["category"] == selected]
        self._debug_tree.delete(*self._debug_tree.get_children())
        for index, item in enumerate(entries[-500:]):
            stamp = time.strftime("%H:%M:%S", time.localtime(item["timestamp"]))
            self._debug_tree.insert("", "end", iid=f"debug-{index}", values=(stamp, item["category"], item["message"], item["line"]))
        children = self._debug_tree.get_children()
        if children:
            self._debug_tree.see(children[-1])
        self._debug_rendered_revision = self._debug_revision

    def open_log_replay(self):
        selected = filedialog.askopenfilename(
            parent=self.root,
            title="Replay a saved Roblox log",
            filetypes=(("Roblox log files", "*.log"), ("Text files", "*.txt"), ("All files", "*.*")),
        )
        if not selected:
            return
        self._append_debug_entry({"category": "Replay", "message": "Replay started in an isolated detector session", "line": selected})
        worker = threading.Thread(target=self._run_log_replay, args=(selected,), name="RobloxLogReplay", daemon=True)
        worker.start()

    def _run_log_replay(self, path):
        try:
            result = replay_log_file(path)
            self._post("replay_complete", result)
        except Exception as exc:
            self._post("replay_complete", {"path": str(path), "error": str(exc)})

    def _record_event(self, category, event, details=""):
        try:
            self.history.add(category, event, details, self._active_session_id)
            self._render_event_history()
        except OSError as exc:
            self.log_status.set(f"Event history could not be saved: {exc}")

    def _render_event_history(self):
        if not hasattr(self, "history_tree"):
            return
        for item in self.history_tree.get_children():
            self.history_tree.delete(item)
        selected = self.history_filter.get() if hasattr(self, "history_filter") else "All events"
        events = self.history.events
        visible = [item for item in events if selected == "All events" or item["category"] == selected]
        for item in reversed(visible[-500:]):
            try:
                stamp = time.strftime("%H:%M:%S", time.strptime(item["timestamp"][:19], "%Y-%m-%dT%H:%M:%S"))
            except (ValueError, TypeError):
                stamp = item["timestamp"]
            session = item.get("session_id")
            self.history_tree.insert("", "end", iid=item["id"], values=(stamp, item["event"], item["details"], session[:8] if session else "—"))
        self.history_count.set(f"{len(visible)} events")

    def clear_event_history(self):
        if not messagebox.askyesno("Clear event history", "Delete all saved gameplay events?", parent=self.root):
            return
        try:
            self.history.clear()
            self._render_event_history()
        except OSError as exc:
            messagebox.showerror("Could not clear history", str(exc), parent=self.root)

    def _start_log_session(self, path, session_token=None):
        normalized = str(path or "")
        if self._active_session_id and normalized == self._active_log_path and session_token == self._active_log_token:
            return
        if self._active_session_id:
            self._end_log_session("Roblox log session changed")
        import uuid
        self._active_session_id = session_token or uuid.uuid4().hex
        self.engine.start_session(session_token or self._active_session_id)
        self.phase_value.set(LOBBY_PHASE)
        self._active_log_path = normalized
        self._active_log_token = session_token
        self._last_recorded_phase = None
        self._current_difficulty = None
        self._celestial_encounter = None
        self.difficulty_value.set("Not detected")
        self._celestial_fight_active = False
        self.celestial_value.set("Not detected")
        self.celestial_encounter_value.set("Not detected")
        self._update_scenario_music()
        self.sessions.on_log_connected(session_token)
        self._record_event("Connection", "Roblox connected", normalized or "Active log detected")

    def _end_log_session(self, reason):
        if self._active_session_id:
            self.sessions.on_log_disconnected(reason)
            self._record_event("Connection", reason, self._active_log_path or "")
        self.engine.reset_session()
        self.phase_value.set(LOBBY_PHASE)
        self._active_session_id = None
        self._active_log_path = None
        self._active_log_token = None
        self._last_recorded_phase = None
        self._current_difficulty = None
        self.difficulty_value.set("Not detected")
        self._celestial_fight_active = False
        self.celestial_value.set("Not detected")
        self.celestial_encounter_value.set("Not detected")
        self.engine.update_level(None)
        self.level_value.set("No level detected")
        self.music_value.set("No Final Stand detected")
        self._update_scenario_music()

    def _set_music_rule_status(self, message):
        self.scenario_music_status.set(f"Scenario music: {message}")

    @staticmethod
    def _format_audio_time(milliseconds):
        if milliseconds is None:
            return "—"
        seconds = max(0, int(milliseconds // 1000))
        return f"{seconds // 60:02}:{seconds % 60:02}"

    def _refresh_playback_details(self):
        manager = self.scenario_music
        if manager is None:
            return
        rule_id = manager.playing_rule_id
        rule = next((item for item in manager.rules if str(item.get("id")) == str(rule_id)), None)
        if rule is None:
            self.now_playing.set("No automatic track selected")
            self.playback_progress.set("—")
            self.seek_scale.configure(to=1, state="disabled")
            self.seek_position.set(0)
            self.seek_hint.set("Seeking is available for built-in audio playback.")
            return
        self.now_playing.set(f"Now playing: {rule.get('name') or Path(rule.get('audio_path', '')).name}")
        player = manager.player
        position_reader = getattr(player, "position_ms", None)
        duration_reader = getattr(player, "duration_ms", None)
        try:
            position = position_reader() if callable(position_reader) else None
            duration = duration_reader() if callable(duration_reader) else None
        except Exception:
            position = duration = None
        if position is None or duration is None:
            self.playback_progress.set("Time position unavailable for external playback")
            self.seek_scale.configure(to=1, state="disabled")
            self.seek_hint.set("Seeking is unavailable while using the external VLC fallback.")
        else:
            duration = max(1, int(duration))
            position = max(0, min(int(position), duration))
            self.playback_progress.set(f"{self._format_audio_time(position)} / {self._format_audio_time(duration)}")
            self.seek_scale.configure(to=duration, state="normal")
            if not self._seek_dragging:
                self.seek_position.set(position)
            self.seek_hint.set("Drag the timeline, then release to seek.")

    def _begin_seek(self, _event=None):
        self._seek_dragging = True

    def _finish_seek(self, _event=None):
        self._seek_dragging = False
        if self.scenario_music is None:
            return
        try:
            target = max(0, int(self.seek_position.get()))
            self.scenario_music.seek(target)
        except (MusicPlaybackError, ValueError, tk.TclError) as exc:
            self._set_music_rule_status(f"Could not seek: {exc}")
        self._refresh_playback_details()

    def _change_fade_duration(self, event=None):
        try:
            value = max(0, min(5000, int(self.fade_duration.get())))
        except ValueError:
            value = 1200
        self.fade_duration.set(str(value))
        if self.scenario_music is not None:
            self.scenario_music.set_fade_ms(value)

    def _change_music_volume(self, value):
        self.music_volume_label.set(f"{round(float(value))}%")
        if self.scenario_music is None:
            return
        try:
            self.scenario_music.set_volume(round(float(value) * 10))
        except (MusicPlaybackError, ValueError) as exc:
            self._set_music_rule_status(f"Volume control failed: {exc}")

    def _change_preview_volume(self, value):
        self.preview_volume_label.set(f"{round(float(value))}%")
        if self.scenario_music is None:
            return
        try:
            self.scenario_music.set_preview_volume(round(float(value) * 10))
        except (MusicPlaybackError, ValueError) as exc:
            self._set_music_rule_status(f"Preview volume control failed: {exc}")

    def pause_music(self):
        if self.scenario_music is None:
            return
        try:
            self.scenario_music.pause()
        except Exception as exc:
            self._set_music_rule_status(f"Could not pause music: {exc}")

    def resume_music(self):
        if self.scenario_music is None:
            return
        try:
            self.scenario_music.resume()
        except Exception as exc:
            self._set_music_rule_status(f"Could not resume music: {exc}")

    def stop_music(self):
        if self.scenario_music is None:
            return
        try:
            self.scenario_music.stop()
        except Exception as exc:
            self._set_music_rule_status(f"Could not stop music: {exc}")

    def _update_scenario_music(self):
        phase = self.engine.state.phase
        if phase not in PHASES and phase != LOBBY_PHASE:
            phase = LOBBY_PHASE
        difficulty = getattr(self, "_current_difficulty", None)
        current_level = parse_level_value(self.engine.state.level)
        snapshot, changed_fields = self.scenario_engine.evaluate(
            connected=self._active_session_id is not None,
            phase=phase,
            level=current_level,
            difficulty=difficulty,
            final_stand=self.engine.state.in_final_stand,
            celestial_encounter=self._celestial_encounter,
            celestial_fight=self._celestial_fight_active,
        )
        self._scenario_snapshot = snapshot
        self.scenario_value.set(snapshot.label)
        if changed_fields:
            self._append_debug_entry({
                "category": "State",
                "message": "Combined scenario changed: " + ", ".join(changed_fields),
                "line": snapshot.label,
            })
            self._record_event("Scenario", "Combined scenario changed", snapshot.label)
        if self.scenario_music is not None:
            self.scenario_music.update(
                self.engine.state.in_final_stand,
                difficulty,
                phase,
                connected=self._active_session_id is not None,
                level=current_level,
                encounter=self._celestial_encounter,
                fight=self._celestial_fight_active,
            )

    def open_music_rules(self):
        window = tk.Toplevel(self.root)
        window.title("Scenario music rules")
        window.geometry("760x430")
        window.minsize(600, 340)
        outer = ttk.Frame(window, padding=12)
        outer.pack(fill="both", expand=True)
        ttk.Label(
            outer,
            text="Rules use priority (higher wins). Conditions can require ALL or ANY selected values; exclusions always block a match.",
            wraplength=720,
        ).pack(anchor="w", pady=(0, 10))
        filter_row = ttk.Frame(outer)
        filter_row.pack(fill="x", pady=(0, 8))
        search_var = tk.StringVar()
        ttk.Label(filter_row, text="Search rules").pack(side="left")
        search_entry = ttk.Entry(filter_row, textvariable=search_var, width=28)
        search_entry.pack(side="left", padx=(7, 14), fill="x", expand=True)
        sort_var = tk.StringVar(value="Priority (high to low)")
        ttk.Label(filter_row, text="Sort").pack(side="left")
        sort_box = ttk.Combobox(filter_row, textvariable=sort_var, state="readonly", width=23,
                                values=("Priority (high to low)", "Name (A–Z)", "Enabled first"))
        sort_box.pack(side="left")
        columns = ("enabled", "priority", "scenario", "track")
        tree = ttk.Treeview(outer, columns=columns, show="headings", height=12)
        tree.heading("enabled", text="ENABLED")
        tree.heading("priority", text="PRIORITY")
        tree.heading("scenario", text="SCENARIO")
        tree.heading("track", text="AUDIO FILE")
        tree.column("enabled", width=65, stretch=False)
        tree.column("priority", width=65, stretch=False)
        tree.column("scenario", width=330, stretch=True)
        tree.column("track", width=300, stretch=True)
        tree.pack(fill="both", expand=True)
        def describe(rule):
            conditions = []
            if rule.get("final_stand") == "yes":
                conditions.append("Final Stand")
            elif rule.get("final_stand") == "no":
                conditions.append("Not Final Stand")
            if rule.get("celestial_encounter") is not None:
                conditions.append(f'Celestial encounter {rule["celestial_encounter"]}')
            if rule.get("celestial_fight", "any") != "any":
                conditions.append("In Celestial fight" if rule["celestial_fight"] == "yes" else "Not in Celestial fight")
            difficulty = rule.get("difficulty", "").strip()
            if difficulty:
                conditions.append(f"Difficulty: {difficulty}")
            if rule.get("phase", "any") != "any":
                conditions.append(f"Phase: {rule['phase']}")
            elif rule.get("include_lobby", False):
                conditions.append("Lobby included")
            else:
                conditions.append("Lobby excluded")
            minimum, maximum = rule.get("min_level"), rule.get("max_level")
            if minimum is not None or maximum is not None:
                if minimum is not None and maximum is not None:
                    conditions.append(f"Levels {minimum}–{maximum}")
                elif minimum is not None:
                    conditions.append(f"Level {minimum}+")
                else:
                    conditions.append(f"Up to Level {maximum}")
            mode = "ANY" if rule.get("match_mode") == "any" else "ALL"
            excluded = rule.get("exclude_conditions", {})
            if excluded.get("difficulty"):
                conditions.append(f"Exclude difficulty: {excluded['difficulty']}")
            if excluded.get("phase", "any") != "any":
                conditions.append(f"Exclude phase: {excluded['phase']}")
            return f"[{mode}] " + (" + ".join(conditions) or "Any scenario")
        def refresh(select_id=None):
            previous_selection = select_id or (tree.selection()[0] if tree.selection() else None)
            for row in tree.get_children():
                tree.delete(row)
            rules = list(self.config.get("music_rules", []))
            query = search_var.get().strip().casefold()
            if query:
                rules = [rule for rule in rules if query in " ".join((
                    str(rule.get("name", "")), str(rule.get("audio_path", "")),
                    describe(rule), Path(rule.get("audio_path", "")).name,
                )).casefold()]
            sort_mode = sort_var.get()
            if sort_mode == "Name (A–Z)":
                rules.sort(key=lambda rule: str(rule.get("name", "")).casefold())
            elif sort_mode == "Enabled first":
                rules.sort(key=lambda rule: (not bool(rule.get("enabled", True)),
                                             -int(rule.get("priority", 0) or 0),
                                             str(rule.get("name", "")).casefold()))
            else:
                rules.sort(key=lambda rule: -int(rule.get("priority", 0) or 0))
            for rule in rules:
                tree.insert("", "end", iid=rule["id"], values=(
                    "Yes" if rule.get("enabled", True) else "No",
                    rule.get("priority", 0), describe(rule),
                    Path(rule.get("audio_path", "")).name,
                ))
            if previous_selection and tree.exists(previous_selection):
                tree.selection_set(previous_selection)
        def edit_rule(existing=None):
            rule = dict(existing or {})
            dialog = tk.Toplevel(window)
            dialog.title("Edit music rule" if existing else "Add music rule")
            dialog.geometry("650x760")
            dialog.minsize(610, 650)
            dialog.transient(window)
            dialog.grab_set()
            body = ttk.Frame(dialog, padding=14)
            body.pack(fill="both", expand=True)
            name_var = tk.StringVar(value=rule.get("name", ""))
            path_var = tk.StringVar(value=rule.get("audio_path", ""))
            final_var = tk.StringVar(value={
                "yes": "In Final Stand", "no": "Not in Final Stand"
            }.get(rule.get("final_stand", "any"), "Any"))
            difficulty_var = tk.StringVar(value=rule.get("difficulty", ""))
            phase_var = tk.StringVar(value=rule.get("phase", "any"))
            include_lobby_var = tk.BooleanVar(value=rule.get("include_lobby", False))
            min_level_var = tk.StringVar(value="" if rule.get("min_level") is None else str(rule["min_level"]))
            max_level_var = tk.StringVar(value="" if rule.get("max_level") is None else str(rule["max_level"]))
            encounter_var = tk.StringVar(value=str(rule.get("celestial_encounter") or "Any"))
            fight_var = tk.StringVar(value={"yes": "In fight", "no": "Not in fight"}.get(rule.get("celestial_fight"), "Any"))
            priority_var = tk.StringVar(value=str(rule.get("priority", 0)))
            match_mode_var = tk.StringVar(value=rule.get("match_mode", "all").upper())
            exclusions = rule.get("exclude_conditions", {})
            exclude_difficulty_var = tk.StringVar(value=exclusions.get("difficulty", ""))
            exclude_phase_var = tk.StringVar(value=exclusions.get("phase", "any"))
            enabled_var = tk.BooleanVar(value=rule.get("enabled", True))
            stop_var = tk.BooleanVar(value=rule.get("stop_on_exit", True))
            loop_var = tk.BooleanVar(value=rule.get("loop", True))
            ttk.Label(body, text="Rule name").grid(row=0, column=0, sticky="w", pady=5)
            ttk.Entry(body, textvariable=name_var).grid(row=0, column=1, sticky="ew", pady=5)
            ttk.Label(body, text="Audio file").grid(row=1, column=0, sticky="w", pady=5)
            file_row = ttk.Frame(body)
            file_row.grid(row=1, column=1, sticky="ew", pady=5)
            ttk.Entry(file_row, textvariable=path_var).pack(side="left", fill="x", expand=True)
            def browse():
                selected = filedialog.askopenfilename(
                    parent=dialog,
                    title="Choose a local audio file",
                    filetypes=(("Supported audio", "*.mp3 *.wav *.flac *.ogg *.opus"),
                       ("MP3", "*.mp3"), ("WAV", "*.wav"), ("FLAC", "*.flac"),
                       ("OGG", "*.ogg"), ("Opus", "*.opus")),
                )
                if selected:
                    path_var.set(selected)
                    if not name_var.get().strip():
                        name_var.set(Path(selected).stem)
            ttk.Button(file_row, text="Browse…", command=browse).pack(side="left", padx=(6, 0))
            ttk.Label(body, text="Final Stand").grid(row=2, column=0, sticky="w", pady=5)
            ttk.Combobox(body, textvariable=final_var, state="readonly",
                         values=("Any", "In Final Stand", "Not in Final Stand")).grid(row=2, column=1, sticky="ew", pady=5)
            ttk.Label(body, text="Difficulty (blank = any)").grid(row=3, column=0, sticky="w", pady=5)
            ttk.Entry(body, textvariable=difficulty_var).grid(row=3, column=1, sticky="ew", pady=5)
            ttk.Label(body, text="Gameplay phase").grid(row=4, column=0, sticky="w", pady=5)
            ttk.Combobox(body, textvariable=phase_var, state="readonly",
                         values=("any", LOBBY_PHASE) + PHASES).grid(row=4, column=1, sticky="ew", pady=5)
            ttk.Checkbutton(body, text="Include Lobby when phase is Any",
                            variable=include_lobby_var).grid(row=5, column=1, sticky="w", pady=3)
            ttk.Label(body, text="Minimum level (blank = any)").grid(row=6, column=0, sticky="w", pady=5)
            ttk.Entry(body, textvariable=min_level_var).grid(row=6, column=1, sticky="ew", pady=5)
            ttk.Label(body, text="Maximum level (blank = any)").grid(row=7, column=0, sticky="w", pady=5)
            ttk.Entry(body, textvariable=max_level_var).grid(row=7, column=1, sticky="ew", pady=5)
            ttk.Checkbutton(body, text="Enabled", variable=enabled_var).grid(row=8, column=1, sticky="w", pady=5)
            ttk.Checkbutton(body, text="Loop this track while the scenario matches",
                            variable=loop_var).grid(row=9, column=1, sticky="w", pady=5)
            ttk.Checkbutton(body, text="Stop this track when the scenario no longer matches",
                            variable=stop_var).grid(row=10, column=1, sticky="w", pady=5)
            collapse_time_var = tk.StringVar(value=(f'{rule["collapse_time_ms"] // 60000}:{(rule["collapse_time_ms"] // 1000) % 60:02}' if isinstance(rule.get("collapse_time_ms"), int) else ""))
            ttk.Label(body, text="Collapse timestamp (mm:ss; blank = disabled)").grid(row=11, column=0, sticky="w", pady=5)
            ttk.Entry(body, textvariable=collapse_time_var, width=12).grid(row=11, column=1, sticky="w", pady=5)
            ttk.Label(body, text="Celestial encounter").grid(row=12, column=0, sticky="w", pady=5)
            ttk.Combobox(body, textvariable=encounter_var, state="readonly",
                         values=("Any", "1", "2", "3", "4", "5")).grid(row=12, column=1, sticky="ew", pady=5)
            ttk.Label(body, text="Celestial fight").grid(row=13, column=0, sticky="w", pady=5)
            ttk.Combobox(body, textvariable=fight_var, state="readonly",
                         values=("Any", "In fight", "Not in fight")).grid(row=13, column=1, sticky="ew", pady=5)
            ttk.Label(body, text="Priority (-1000 to 1000)").grid(row=14, column=0, sticky="w", pady=5)
            ttk.Entry(body, textvariable=priority_var).grid(row=14, column=1, sticky="ew", pady=5)
            ttk.Label(body, text="Condition logic").grid(row=15, column=0, sticky="w", pady=5)
            ttk.Combobox(body, textvariable=match_mode_var, state="readonly",
                         values=("ALL", "ANY")).grid(row=15, column=1, sticky="ew", pady=5)
            ttk.Label(body, text="Exclude difficulty (blank = none)").grid(row=16, column=0, sticky="w", pady=5)
            ttk.Entry(body, textvariable=exclude_difficulty_var).grid(row=16, column=1, sticky="ew", pady=5)
            ttk.Label(body, text="Exclude phase").grid(row=17, column=0, sticky="w", pady=5)
            ttk.Combobox(body, textvariable=exclude_phase_var, state="readonly",
                         values=("any", LOBBY_PHASE) + PHASES).grid(row=17, column=1, sticky="ew", pady=5)
            body.columnconfigure(1, weight=1)
            def save_rule():
                name = name_var.get().strip()
                audio_path = path_var.get().strip()
                difficulty = difficulty_var.get().strip()
                if not name or len(name) > 80:
                    messagebox.showerror("Invalid rule", "Enter a rule name (1–80 characters).", parent=dialog)
                    return
                if not audio_path or Path(audio_path).suffix.casefold() not in {".mp3", ".wav", ".flac", ".ogg", ".opus"}:
                    messagebox.showerror("Invalid audio file", "Choose a local MP3, WAV, FLAC, OGG, or OPUS file.", parent=dialog)
                    return
                if len(difficulty) > 80:
                    messagebox.showerror("Invalid difficulty", "Difficulty must be 80 characters or fewer.", parent=dialog)
                    return
                try:
                    minimum = int(min_level_var.get().strip()) if min_level_var.get().strip() else None
                    maximum = int(max_level_var.get().strip()) if max_level_var.get().strip() else None
                    if (minimum is not None and minimum < 1) or (maximum is not None and maximum < 1):
                        raise ValueError
                    if minimum is not None and maximum is not None and minimum > maximum:
                        messagebox.showerror("Invalid level range", "Minimum level cannot be greater than maximum level.", parent=dialog)
                        return
                except ValueError:
                    messagebox.showerror("Invalid level range", "Enter positive whole numbers, or leave a bound blank.", parent=dialog)
                    return
                try:
                    priority = int(priority_var.get().strip() or "0")
                    if not -1000 <= priority <= 1000:
                        raise ValueError
                except ValueError:
                    messagebox.showerror("Invalid priority", "Priority must be a whole number from -1000 to 1000.", parent=dialog)
                    return
                collapse_raw = collapse_time_var.get().strip()
                collapse_time_ms = None
                if collapse_raw:
                    try:
                        parts = collapse_raw.split(":")
                        if len(parts) != 2 or not all(part.isdigit() for part in parts):
                            raise ValueError
                        minutes, seconds = map(int, parts)
                        if seconds > 59:
                            raise ValueError
                        collapse_time_ms = (minutes * 60 + seconds) * 1000
                        if not 1000 <= collapse_time_ms <= 86_399_000:
                            raise ValueError
                    except ValueError:
                        messagebox.showerror("Invalid collapse timestamp", "Use mm:ss (for example 02:15), with seconds from 00 to 59. Leave blank to disable.", parent=dialog)
                        return
                excluded_difficulty = exclude_difficulty_var.get().strip()
                if len(excluded_difficulty) > 80:
                    messagebox.showerror("Invalid exclusion", "Excluded difficulty must be 80 characters or fewer.", parent=dialog)
                    return
                if self.scenario_music is None:
                    messagebox.showerror("Playback unavailable", "Scenario music playback requires Windows.", parent=dialog)
                    return
                final_value = {"Any": "any", "In Final Stand": "yes", "Not in Final Stand": "no"}[final_var.get()]
                updated = {
                    "id": rule.get("id") or uuid.uuid4().hex,
                    "name": name,
                    "audio_path": audio_path,
                    "priority": priority,
                    "match_mode": match_mode_var.get().casefold(),
                    "exclude_conditions": {
                        "difficulty": excluded_difficulty,
                        "phase": exclude_phase_var.get() if exclude_phase_var.get() in ("any", LOBBY_PHASE) + PHASES else "any",
                    },
                    "enabled": bool(enabled_var.get()),
                    "final_stand": final_value,
                    "celestial_encounter": None if encounter_var.get() == "Any" else int(encounter_var.get()),
                    "celestial_fight": {"Any": "any", "In fight": "yes", "Not in fight": "no"}[fight_var.get()],
                    "difficulty": difficulty,
                    "min_level": minimum,
                    "max_level": maximum,
                    "collapse_time_ms": collapse_time_ms,
                    "phase": phase_var.get() if phase_var.get() in ("any", LOBBY_PHASE) + PHASES else "any",
                    "include_lobby": bool(include_lobby_var.get()),
                    "stop_on_exit": bool(stop_var.get()),
                    "loop": bool(loop_var.get()),
                }
                rules = self.config.setdefault("music_rules", [])
                if existing:
                    for index, item in enumerate(rules):
                        if item.get("id") == existing.get("id"):
                            rules[index] = updated
                            break
                else:
                    rules.append(updated)
                self.config["music_rules"] = rules[:100]
                self.scenario_music.set_rules(self.config["music_rules"])
                self.save(silent=True)
                refresh(updated["id"])
                self._update_scenario_music()
                dialog.destroy()
            buttons = ttk.Frame(body)
            buttons.grid(row=18, column=0, columnspan=2, sticky="e", pady=(14, 0))
            ttk.Button(buttons, text="Cancel", command=dialog.destroy).pack(side="right")
            ttk.Button(buttons, text="Save rule", command=save_rule).pack(side="right", padx=8)
        def selected_rule():
            selection = tree.selection()
            if not selection:
                return None
            return next((r for r in self.config.get("music_rules", []) if r.get("id") == selection[0]), None)
        def add():
            edit_rule()
        def edit():
            rule = selected_rule()
            if rule:
                edit_rule(rule)
        def remove():
            rule = selected_rule()
            if not rule:
                return
            if not messagebox.askyesno("Remove music rule", f"Remove '{rule.get('name')}'?", parent=window):
                return
            self.config["music_rules"] = [r for r in self.config.get("music_rules", []) if r.get("id") != rule["id"]]
            self.scenario_music.set_rules(self.config["music_rules"])
            self.save(silent=True)
            refresh()
            self._update_scenario_music()
        def toggle_enabled():
            rule = selected_rule()
            if not rule:
                return
            rule["enabled"] = not rule.get("enabled", True)
            self.scenario_music.set_rules(self.config["music_rules"])
            self.save(silent=True)
            refresh(rule["id"])
            self._update_scenario_music()
        def explain_selected():
            rule = selected_rule()
            if not rule:
                messagebox.showinfo("Test music rule", "Select a rule first.", parent=window)
                return
            if self.scenario_music is None:
                messagebox.showinfo("Test music rule", "Rule testing is available when the music engine is initialized.", parent=window)
                return
            current_level = self.engine.state.level_number
            details = self.scenario_music.explain(
                self._active_session_id is not None, self.engine.state.in_final_stand,
                getattr(self, "_current_difficulty", None),
                self.engine.state.phase if self.engine.state.phase in PHASES or self.engine.state.phase == LOBBY_PHASE else LOBBY_PHASE,
                current_level, self._celestial_encounter, self._celestial_fight_active,
                rule_id=rule["id"],
            )
            if not details:
                return
            item = details[0]
            lines = [f"Rule: {item['name']}", f"Priority: {item['priority']}",
                     f"Current level: {self.engine.state.level} (normalized: {current_level if current_level is not None else 'unknown'})",
                     f"Result: {'MATCH' if item['matched'] else 'NO MATCH'}", "", "Satisfied:"]
            lines.extend(["  • " + x for x in item["passed"]] or ["  None"])
            lines.extend(["", "Not satisfied / blocked:"])
            lines.extend(["  • " + x for x in item["failed"]] or ["  None"])
            messagebox.showinfo("Rule test", "\n".join(lines), parent=window)

        def preview_selected():
            rule = selected_rule()
            if not rule:
                messagebox.showinfo("Preview track", "Select a rule first.", parent=window)
                return
            if self.scenario_music is None:
                messagebox.showinfo("Preview track", "Audio playback is unavailable.", parent=window)
                return
            try:
                self.scenario_music.preview(rule.get("audio_path", ""))
            except Exception as exc:
                messagebox.showerror("Preview failed", str(exc), parent=window)

        def show_playback_history():
            history_window = tk.Toplevel(window)
            history_window.title("Music playback history")
            history_window.geometry("720x380")
            output = tk.Text(history_window, wrap="word", state="normal")
            output.pack(fill="both", expand=True, padx=10, pady=10)
            records = self.scenario_music.history if self.scenario_music else []
            if not records:
                output.insert("end", "No playback events recorded yet.")
            else:
                for item in reversed(records):
                    output.insert("end", f"{item['timestamp']}  [{item['event'].upper()}] {item['message']}\n")
            output.configure(state="disabled")

        buttons = ttk.Frame(outer)
        buttons.pack(fill="x", pady=(10, 0))
        ttk.Button(buttons, text="Add rule", command=add).pack(side="left")
        ttk.Button(buttons, text="Edit", command=edit).pack(side="left", padx=6)
        ttk.Button(buttons, text="Enable / disable", command=toggle_enabled).pack(side="left")
        ttk.Button(buttons, text="Remove", command=remove).pack(side="left", padx=6)
        ttk.Button(buttons, text="Test selected", command=explain_selected).pack(side="left", padx=6)
        ttk.Button(buttons, text="Preview selected", command=preview_selected).pack(side="left")
        ttk.Button(buttons, text="Playback history", command=show_playback_history).pack(side="left", padx=6)
        ttk.Button(buttons, text="Close", command=window.destroy).pack(side="right")
        tree.bind("<Double-1>", lambda _event: edit())
        search_var.trace_add("write", lambda *_args: refresh())
        sort_box.bind("<<ComboboxSelected>>", lambda _event: refresh())
        refresh()

    def open_sessions(self):
        window = tk.Toplevel(self.root)
        window.title("Gameplay session history")
        window.geometry("900x560")
        window.minsize(680, 400)
        outer = ttk.Frame(window, padding=12)
        outer.pack(fill="both", expand=True)
        ttk.Label(
            outer,
            text="Sessions begin after both level and difficulty are detected. Disconnects are marked unconfirmed.",
            wraplength=850,
        ).pack(anchor="w", pady=(0, 8))
        split = ttk.Panedwindow(outer, orient="horizontal")
        split.pack(fill="both", expand=True)
        left = ttk.Frame(split, padding=(0, 0, 8, 0))
        right = ttk.Frame(split, padding=(8, 0, 0, 0))
        split.add(left, weight=3)
        split.add(right, weight=2)
        columns = ("started", "level", "difficulty", "duration", "status")
        filter_var = tk.StringVar()
        ttk.Label(left, text="Search sessions").pack(anchor="w", pady=(0, 3))
        filter_entry = ttk.Entry(left, textvariable=filter_var)
        filter_entry.pack(fill="x", pady=(0, 6))
        tree = ttk.Treeview(left, columns=columns, show="headings", height=14)
        for key, label, width in (
            ("started", "STARTED", 145), ("level", "START", 65),
            ("difficulty", "DIFFICULTY", 100), ("duration", "DURATION", 85),
            ("status", "STATUS", 105),
        ):
            tree.heading(key, text=label)
            tree.column(key, width=width, minwidth=55, stretch=key == "difficulty")
        tree.pack(fill="both", expand=True)
        detail = tk.Text(right, wrap="word", height=20, state="disabled")
        detail.pack(fill="both", expand=True)
        sessions = self.sessions.sessions
        active = self.sessions.active_session
        if active:
            sessions.append(active)
        sessions.sort(key=lambda item: item.get("started_at", ""), reverse=True)
        by_id = {}
        import datetime
        def parse_stamp(value):
            try:
                return datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
            except (ValueError, AttributeError):
                return None
        def duration(item):
            start = parse_stamp(item.get("started_at"))
            end = datetime.datetime.now(datetime.timezone.utc) if item.get("active") else parse_stamp(item.get("ended_at") or item.get("last_updated"))
            if start is None or end is None:
                return "—"
            seconds = max(0, int((end - start).total_seconds()))
            return f"{seconds // 3600:02}:{(seconds % 3600) // 60:02}:{seconds % 60:02}"
        for item in sessions:
            by_id[item["id"]] = item
        def render_rows(*_args):
            query = filter_var.get().strip().casefold()
            for row in tree.get_children():
                tree.delete(row)
            for item in sessions:
                searchable = " ".join(str(value) for value in (
                    item.get("started_at", ""), item.get("start_level", ""),
                    item.get("end_level", ""), item.get("difficulty", ""),
                    item.get("end_reason", ""),
                    " ".join(str(event.get("event", "")) + " " + str(event.get("details", "")) for event in item.get("events", [])),
                )).casefold()
                if query and query not in searchable:
                    continue
                sid = item["id"]
                started = item.get("started_at", "")
                tree.insert("", "end", iid=sid, values=(
                    started.replace("T", " ")[:19],
                    item.get("start_level", "—"),
                    item.get("difficulty", "—"),
                    duration(item),
                    "ACTIVE" if item.get("active") else ("UNCONFIRMED" if not item.get("complete") else "COMPLETE"),
                ))
        filter_var.trace_add("write", render_rows)
        render_rows()
        def show_details(_event=None):
            selection = tree.selection()
            if not selection:
                return
            item = by_id.get(selection[0])
            if not item:
                return
            lines = [
                f"Session: {item.get('id', '')[:12]}",
                f"Started: {item.get('started_at', '—')}",
                f"Ended: {item.get('ended_at') or 'Still active'}",
                f"Start level: {item.get('start_level', '—')}",
                f"End level: {item.get('end_level', '—')}",
                f"Observed level range: {item.get('min_level', item.get('start_level', '—'))}–{item.get('max_level', item.get('end_level', '—'))}",
                f"Difficulty: {item.get('difficulty', '—')}",
                f"Final Stand entries: {item.get('final_stand_entries', 0)}",
                f"Celestial fights: {item.get('celestial_fight_count', 0)}",
                f"Celestial fight time: {int(item.get('celestial_fight_seconds', 0) + (max(0.0, time.time() - float(item['celestial_fight_started_epoch'])) if item.get('active') and item.get('celestial_fight_active') and item.get('celestial_fight_started_epoch') is not None else 0.0))}s",
                "",
                "TIME IN PHASES",
            ]
            phase_totals = dict(item.get("phase_seconds", {}))
            if item.get("active") and item.get("last_phase") and item.get("last_phase_at") is not None:
                phase = item["last_phase"]
                phase_totals[phase] = float(phase_totals.get(phase, 0.0)) + max(0.0, time.time() - float(item["last_phase_at"]))
            for phase, seconds in phase_totals.items():
                count = item.get("phase_counts", {}).get(phase, 0)
                lines.append(f"  {phase}: {int(seconds)}s · {count} detections")
            lines.extend(["", "DIFFICULTY HISTORY"])
            lines.extend(f"  {entry.get('timestamp', '')[:19]}  {entry.get('value', '')}" for entry in item.get("difficulty_history", []))
            lines.extend(["", "LEVEL PROGRESSION"])
            lines.extend(f"  {entry.get('timestamp', '')[:19]}  Level {entry.get('value', '')}" for entry in item.get("level_history", []))
            lines.extend(["", "CELESTIAL ENCOUNTERS"])
            lines.extend(f"  {entry.get('timestamp', '')[:19]}  Encounter {entry.get('value', '')}: {entry.get('details', '')}" for entry in item.get("celestial_encounter_history", []))
            lines.extend(["", "SESSION EVENTS"])
            lines.extend(f"  {entry.get('timestamp', '')[:19]}  {entry.get('event', '')}: {entry.get('details', '')}" for entry in item.get("events", []))
            if item.get("end_reason"):
                lines.extend(["", f"End status: {item['end_reason']}"])
            detail.configure(state="normal")
            detail.delete("1.0", "end")
            detail.insert("1.0", "\n".join(lines))
            detail.configure(state="disabled")
        tree.bind("<<TreeviewSelect>>", show_details)
        if sessions:
            first = tree.get_children()[0]
            tree.selection_set(first)
            show_details()
        else:
            detail.configure(state="normal")
            detail.insert("1.0", "No gameplay sessions recorded yet.")
            detail.configure(state="disabled")

    def toggle_detection(self):
        if self._running:
            self.pixel_monitor.stop()
            self.log_monitor.stop()
            self._running = False
            self._end_log_session("Log monitoring stopped")
            self.sessions.close_current("Monitoring stopped")
            if self.scenario_music is not None:
                self.scenario_music.stop()
            self.run_button.configure(text="Start detection")
            self.connection_value.set("Detection stopped")
            self.log_status.set("Detection stopped")
        else:
            self.pixel_monitor.update_config(self.config)
            self.log_monitor.update_folders(self.config["log_folders"])
            self.pixel_monitor.start()
            self.log_monitor.start()
            self._running = True
            self.connection_value.set("Waiting for Roblox log")
            self.run_button.configure(text="Stop detection")

    def open_calibration(self):
        window = tk.Toplevel(self.root)
        window.title("Pixel calibration")
        window.geometry("490x330")
        window.transient(self.root)
        phase_var = tk.StringVar(value=PHASES[0])
        current = self.config["pixel"]
        ttk.Label(window, text="Calibrate a phase while that phase is visible in Nullscape.",
                  wraplength=450).pack(anchor="w", padx=14, pady=(14, 8))
        ttk.Label(window, text="Phase").pack(anchor="w", padx=14)
        ttk.Combobox(window, textvariable=phase_var, values=PHASES, state="readonly").pack(fill="x", padx=14)
        coord = tk.StringVar(value=f"Coordinate: {current['x']}, {current['y']}")
        color = tk.StringVar(value="Reference color: not captured")
        ttk.Label(window, textvariable=coord).pack(anchor="w", padx=14, pady=(10, 2))
        ttk.Label(window, textvariable=color).pack(anchor="w", padx=14)
        def pick():
            self._pick_screen_pixel(window, lambda x, y, rgb: self._apply_calibration(
                phase_var.get(), x, y, rgb, coord, color
            ))
        ttk.Button(window, text="Pick screen pixel", command=pick).pack(anchor="w", padx=14, pady=12)
        ttk.Label(window, text="Repeat for all three phases. The sampled coordinate is shared.",
                  wraplength=450).pack(anchor="w", padx=14)
        ttk.Button(window, text="Close", command=window.destroy).pack(anchor="e", padx=14, pady=12)

    def _pick_screen_pixel(self, parent, callback):
        overlay = tk.Toplevel(self.root)
        overlay.overrideredirect(True)
        overlay.attributes("-topmost", True)
        # Keep the full-screen picker almost transparent so the magnified preview
        # can sample the underlying game without a strongly tinted overlay.
        overlay.attributes("-alpha", 0.01)
        overlay.configure(bg="#1769aa", cursor="cross")
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        overlay.geometry(f"{screen_w}x{screen_h}+0+0")

        hint = tk.Label(
            overlay,
            text="Move to inspect the magnifier  •  Click to sample  •  Esc to cancel",
            bg="#102a43", fg="white", font=("Segoe UI", 13, "bold"), padx=12, pady=7
        )
        hint.place(relx=0.5, y=18, anchor="n")

        magnifier = tk.Toplevel(self.root)
        magnifier.overrideredirect(True)
        magnifier.attributes("-topmost", True)
        magnifier.configure(bg="#102a43")
        zoom = 11
        radius = 8
        cell = 13
        canvas_size = (radius * 2 + 1) * cell
        canvas = tk.Canvas(magnifier, width=canvas_size, height=canvas_size,
                           bg="#202020", highlightthickness=2, highlightbackground="white")
        canvas.pack(padx=7, pady=(7, 3))
        rgb_label = tk.Label(magnifier, text="RGB: —   •   Zoom: 11×",
                             bg="#102a43", fg="white", font=("Consolas", 10, "bold"))
        rgb_label.pack(padx=7, pady=(0, 7))
        latest = {"x": None, "y": None, "rgb": None}
        sampling = {"busy": False}

        def cancel(_event=None):
            if magnifier.winfo_exists():
                magnifier.destroy()
            if overlay.winfo_exists():
                overlay.destroy()

        def update_magnifier(event=None):
            if sampling["busy"] or not overlay.winfo_exists():
                return
            x, y = overlay.winfo_pointerx(), overlay.winfo_pointery()
            left, top = max(0, x - radius), max(0, y - radius)
            width = min(radius * 2 + 1, screen_w - left)
            height = min(radius * 2 + 1, screen_h - top)
            try:
                import mss
                with mss.mss() as screen:
                    shot = screen.grab({"left": left, "top": top, "width": width, "height": height})
                pixels = shot
                canvas.delete("all")
                canvas.configure(width=width * cell, height=height * cell)
                for py in range(height):
                    for px in range(width):
                        r, g, b = pixels.pixel(px, py)[:3]
                        x0, y0 = px * cell, py * cell
                        canvas.create_rectangle(x0, y0, x0 + cell, y0 + cell,
                                                 fill=f"#{r:02x}{g:02x}{b:02x}", outline="#555555")
                cx, cy = (x - left) * cell, (y - top) * cell
                canvas.create_rectangle(cx, cy, cx + cell, cy + cell,
                                        outline="#ff3030", width=3)
                center = pixels.pixel(x - left, y - top)
                latest.update(x=x, y=y, rgb=tuple(center[:3]))
                rgb_label.configure(text=f"RGB: {center[0]}, {center[1]}, {center[2]}   •   Zoom: 11×")
                win_w = canvas.winfo_reqwidth() + 14
                win_h = canvas.winfo_reqheight() + 43
                mx = x + 24 if x + 24 + win_w <= screen_w else x - win_w - 24
                my = y + 24 if y + 24 + win_h <= screen_h else y - win_h - 24
                mx = min(max(8, mx), max(8, screen_w - win_w - 8))
                my = min(max(8, my), max(8, screen_h - win_h - 8))
                magnifier.geometry(f"+{mx}+{my}")
            except Exception as exc:
                rgb_label.configure(text=f"Magnifier unavailable: {exc}")

        def capture(event=None):
            if latest["rgb"] is None:
                update_magnifier()
            if latest["rgb"] is None:
                return
            sampling["busy"] = True
            x, y, rgb = latest["x"], latest["y"], latest["rgb"]
            magnifier.destroy()
            overlay.withdraw()
            def finish():
                try:
                    # Re-sample the exact selected pixel after the overlay is hidden.
                    import mss
                    with mss.mss() as screen:
                        rgb_actual = tuple(screen.grab({"left": x, "top": y, "width": 1, "height": 1}).pixel(0, 0)[:3])
                    callback(x, y, rgb_actual or rgb)
                except Exception as exc:
                    messagebox.showerror("Pixel capture failed", str(exc), parent=parent)
                finally:
                    if overlay.winfo_exists():
                        overlay.destroy()
            self.root.after(100, finish)

        overlay.bind("<Motion>", update_magnifier)
        overlay.bind("<Button-1>", capture)
        overlay.bind("<Escape>", cancel)
        magnifier.bind("<Escape>", cancel)
        overlay.focus_force()
        self.root.after(80, update_magnifier)

    def _apply_calibration(self, phase, x, y, rgb, coord, color):
        self.config["pixel"]["x"], self.config["pixel"]["y"] = x, y
        self.config["pixel"]["colors"][phase] = list(rgb)
        coord.set(f"Coordinate: {x}, {y}")
        color.set(f"{phase} reference: RGB {rgb}")
        if self._running:
            self.pixel_monitor.update_config(self.config)
        self.save(silent=True)

    def open_settings(self):
        window = tk.Toplevel(self.root)
        window.title("Settings")
        window.geometry("650x540")
        window.transient(self.root)
        ttk.Label(window, text="Appearance", font=("Segoe UI", 11, "bold")).pack(anchor="w", padx=14, pady=(14, 4))
        theme_var = tk.StringVar(value=self.config.get("theme", "light").title())
        theme_row = ttk.Frame(window)
        theme_row.pack(fill="x", padx=14)
        ttk.Label(theme_row, text="Color theme", width=27).pack(side="left")
        ttk.Combobox(theme_row, textvariable=theme_var, values=("Light", "Dark"),
                     state="readonly", width=18).pack(side="left")

        ttk.Label(window, text="Roblox log folders", font=("Segoe UI", 11, "bold")).pack(anchor="w", padx=14, pady=(14, 4))
        listbox = tk.Listbox(window, height=7)
        listbox.pack(fill="x", padx=14)
        for folder in self.config["log_folders"]:
            listbox.insert("end", folder)
        def add_folder():
            folder = filedialog.askdirectory(parent=window, title="Select Roblox logs folder")
            if folder and folder not in self.config["log_folders"]:
                self.config["log_folders"].append(folder)
                listbox.insert("end", folder)
        def remove_folder():
            selection = listbox.curselection()
            if selection:
                index = selection[0]
                listbox.delete(index)
                del self.config["log_folders"][index]
        buttons = ttk.Frame(window)
        buttons.pack(anchor="w", padx=14, pady=6)
        ttk.Button(buttons, text="Add log folder", command=add_folder).pack(side="left")
        ttk.Button(buttons, text="Remove selected", command=remove_folder).pack(side="left", padx=8)

        ttk.Label(window, text="Audio fallback", font=("Segoe UI", 11, "bold")).pack(anchor="w", padx=14, pady=(14, 4))
        fallback_var = tk.StringVar(value={
            "disabled": "Disabled",
            "vlc": "VLC (minimized)",
        }.get(self.config.get("audio_fallback", "disabled"), "Disabled"))
        fallback_row = ttk.Frame(window)
        fallback_row.pack(fill="x", padx=14)
        ttk.Label(fallback_row, text="If Windows audio playback fails:", width=27).pack(side="left")
        ttk.Combobox(fallback_row, textvariable=fallback_var,
                     values=("Disabled", "VLC (minimized)"),
                     state="readonly", width=18).pack(side="left")
        ttk.Label(window, text="VLC executable (optional; blank uses automatic detection)").pack(anchor="w", padx=14, pady=(7, 2))
        vlc_row = ttk.Frame(window)
        vlc_row.pack(fill="x", padx=14)
        vlc_path_var = tk.StringVar(value=self.config.get("vlc_path", ""))
        ttk.Entry(vlc_row, textvariable=vlc_path_var).pack(side="left", fill="x", expand=True)
        def browse_vlc():
            selected = filedialog.askopenfilename(parent=window, title="Select VLC executable",
                filetypes=(("VLC executable", "vlc.exe"), ("Executable files", "*.exe")))
            if selected:
                vlc_path_var.set(selected)
        ttk.Button(vlc_row, text="Browse…", command=browse_vlc).pack(side="left", padx=(6, 0))
        ttk.Label(window, text="VLC opens minimized. External playback bypasses app volume, pause/resume, and crossfades.",
                  style="Muted.TLabel", wraplength=610).pack(anchor="w", padx=14, pady=(5, 0))

        ttk.Label(window, text="Per-phase RGB tolerance (0–100)", font=("Segoe UI", 11, "bold")).pack(anchor="w", padx=14, pady=(14, 4))
        tolerance_vars = {}
        for phase in PHASES:
            row = ttk.Frame(window)
            row.pack(fill="x", padx=14, pady=3)
            ttk.Label(row, text=phase, width=23).pack(side="left")
            var = tk.StringVar(value=str(self.config["pixel"]["tolerances"][phase]))
            tolerance_vars[phase] = var
            ttk.Entry(row, textvariable=var, width=8).pack(side="left")
        def apply():
            try:
                for phase, var in tolerance_vars.items():
                    value = int(var.get())
                    if not 0 <= value <= 100:
                        raise ValueError
                    self.config["pixel"]["tolerances"][phase] = value
            except ValueError:
                messagebox.showerror("Invalid tolerance", "Enter whole numbers from 0 to 100.", parent=window)
                return
            self.config["theme"] = "dark" if theme_var.get() == "Dark" else "light"
            self.config["audio_fallback"] = {
                "Disabled": "disabled",
                "VLC (minimized)": "vlc",
            }.get(fallback_var.get(), "disabled")
            self.config["vlc_path"] = vlc_path_var.get().strip()
            if self.scenario_music is not None:
                self.scenario_music.player.audio_fallback = self.config["audio_fallback"]
                self.scenario_music.player.vlc_path = self.config["vlc_path"]
            if self._running:
                self.pixel_monitor.update_config(self.config)
                self.log_monitor.update_folders(self.config["log_folders"])
            self.save(silent=True)
            self._apply_theme()
            window.destroy()
        ttk.Button(window, text="Apply and save", command=apply).pack(anchor="e", padx=14, pady=14)

    def save(self, silent=False):
        try:
            save_config(self.config)
            if not silent:
                messagebox.showinfo("Configuration saved", f"Saved to {CONFIG_PATH}")
        except OSError as exc:
            messagebox.showerror("Save failed", str(exc))

    def close(self):
        if self._running:
            self.pixel_monitor.stop()
            self.log_monitor.stop()
            self._end_log_session("Log monitoring stopped")
            self.sessions.close_current("Application closed")
        if self.scenario_music is not None:
            try:
                self.scenario_music.shutdown()
            except Exception:
                pass
        self.root.destroy()

    def run(self):
        self.root.mainloop()

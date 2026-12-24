from __future__ import annotations

from pathlib import Path
import queue
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from .config import CONFIG_PATH, PHASES, load_config, save_config
from .log_monitor import RobloxLogMonitor
from .pixel_detector import PixelMonitor, PixelReading
from .state_engine import StateEngine


class DetectorApp:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("Nullscape State Detector")
        self.root.geometry("900x590")
        self.root.minsize(650, 480)
        self.config = load_config()
        self.events: queue.Queue = queue.Queue()
        self.engine = StateEngine()
        self.log_monitor = RobloxLogMonitor(self.config["log_folders"], self._post)
        self.pixel_monitor = PixelMonitor(self.config, self._post)
        self._running = False
        self._last_pixel: PixelReading | None = None
        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(100, self._drain_events)

    def _build_ui(self):
        style = ttk.Style(self.root)
        try:
            style.theme_use("vista")
        except tk.TclError:
            pass
        outer = ttk.Frame(self.root, padding=16)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="Nullscape State Detector", font=("Segoe UI", 19, "bold")).pack(anchor="w")
        ttk.Label(outer, text="Pixel phase detection + independent Roblox music-log detection",
                  foreground="#555").pack(anchor="w", pady=(2, 14))

        top = ttk.Frame(outer)
        top.pack(fill="x", pady=(0, 10))
        self.phase_value = self._status_card(top, "GAMEPLAY PHASE", "Waiting for pixel signal")
        self.music_value = self._status_card(top, "FINAL STAND MUSIC", "No identifier detected")\n        self.level_value = self._status_card(top, "ROBLOX LEVEL", "No level detected")

        pixel = ttk.LabelFrame(outer, text="Pixel detector", padding=12)
        pixel.pack(fill="x", pady=6)
        self.pixel_rgb = tk.StringVar(value="RGB: —")
        self.pixel_info = tk.StringVar(value="Coordinate: not configured")
        self.pixel_match = tk.StringVar(value="Calibration required")
        ttk.Label(pixel, textvariable=self.pixel_rgb, font=("Consolas", 12, "bold")).grid(row=0, column=0, sticky="w")
        ttk.Label(pixel, textvariable=self.pixel_info).grid(row=1, column=0, sticky="w", pady=(4, 0))
        ttk.Label(pixel, textvariable=self.pixel_match).grid(row=2, column=0, sticky="w", pady=(4, 0))
        ttk.Button(pixel, text="Calibrate pixel", command=self.open_calibration).grid(row=0, column=1, rowspan=3, padx=12)
        pixel.columnconfigure(0, weight=1)

        logs = ttk.LabelFrame(outer, text="Roblox log detector", padding=12)
        logs.pack(fill="both", expand=True, pady=6)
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
        ttk.Button(controls, text="Settings", command=self.open_settings).pack(side="left", padx=8)
        ttk.Button(controls, text="Save configuration", command=self.save).pack(side="left")
        ttk.Label(outer, text="Final Stand music is read from Roblox logs; it does not replace the pixel phase.",
                  foreground="#555").pack(anchor="w", pady=(8, 0))

    def _status_card(self, parent, title, initial):
        frame = ttk.LabelFrame(parent, text=title, padding=12)
        frame.pack(side="left", fill="both", expand=True, padx=(0, 8))
        value = tk.StringVar(value=initial)
        ttk.Label(frame, textvariable=value, font=("Segoe UI", 13, "bold"), wraplength=320).pack(anchor="w")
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
                    if value.rgb:
                        self.pixel_rgb.set(f"RGB: {value.rgb[0]}, {value.rgb[1]}, {value.rgb[2]}")
                    else:
                        self.pixel_rgb.set("RGB: —")
                    self.pixel_info.set(f"Coordinate: {value.x}, {value.y}" if value.x is not None else "Coordinate: not configured")
                    self.pixel_match.set(value.error or ("Color matched" if value.within_tolerance else "No unique color match"))
                elif kind == "music":
                    self.engine.update_music(value)
                    self.music_value.set(self.engine.state.music)
                    self.log_match.set(f"Last match: {value.identifier} ({value.label})")
                elif kind == "level":\n                    self.engine.update_level(value)\n                    self.level_value.set(self.engine.state.level)\n                elif kind == "status":
                    self.log_status.set(value.message)
                    self.log_path.set(value.path or "No log selected")
        except queue.Empty:
            pass
        self.root.after(100, self._drain_events)

    def toggle_detection(self):
        if self._running:
            self.pixel_monitor.stop()
            self.log_monitor.stop()
            self._running = False
            self.run_button.configure(text="Start detection")
            self.log_status.set("Detection stopped")
        else:
            self.pixel_monitor.update_config(self.config)
            self.log_monitor.update_folders(self.config["log_folders"])
            self.pixel_monitor.start()
            self.log_monitor.start()
            self._running = True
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
        overlay.attributes("-alpha", 0.22)
        overlay.configure(bg="#1769aa", cursor="cross")
        overlay.geometry(f"{self.root.winfo_screenwidth()}x{self.root.winfo_screenheight()}+0+0")
        ttk.Label(overlay, text="Click the pixel to sample   •   Esc to cancel",
                  font=("Segoe UI", 16, "bold")).place(relx=0.5, rely=0.04, anchor="n")
        def cancel(_event=None):
            overlay.destroy()
        def capture(event):
            x, y = overlay.winfo_pointerx(), overlay.winfo_pointery()
            overlay.withdraw()
            def sample():
                try:
                    import mss
                    with mss.mss() as screen:
                        rgb = tuple(screen.grab({"left": x, "top": y, "width": 1, "height": 1}).pixel(0, 0)[:3])
                    callback(x, y, rgb)
                except Exception as exc:
                    messagebox.showerror("Pixel capture failed", str(exc), parent=parent)
                finally:
                    if overlay.winfo_exists():
                        overlay.destroy()
            self.root.after(180, sample)
        overlay.bind("<Button-1>", capture)
        overlay.bind("<Escape>", cancel)
        overlay.focus_force()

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
        window.geometry("590x420")
        window.transient(self.root)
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
            if self._running:
                self.pixel_monitor.update_config(self.config)
                self.log_monitor.update_folders(self.config["log_folders"])
            self.save(silent=True)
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
        self.root.destroy()

    def run(self):
        self.root.mainloop()

"""Desktop window for MusicMatch (Tkinter + Pillow: works on Windows and macOS)."""

from __future__ import annotations

import io
import logging
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import webbrowser
from dataclasses import replace
from tkinter import colorchooser, messagebox

from PIL import Image, ImageTk

from . import autostart, logo, updates
from . import service as svc
from . import widgets as w
from . import devices
from .config import (
    CONFIG_PATH,
    DATA_DIR,
    LOG_PATH,
    RESOURCES,
    TOKEN_CACHE_PATH,
    Config,
    ConfigError,
    load_config,
    save_config,
)

log = logging.getLogger(__name__)

DASHBOARD_URL = "https://developer.spotify.com/dashboard"
SAVE_DELAY_MS = 400
TICK_MS = 150  # how quickly the window reflects a song change (the lights don't wait on it)
HIDDEN_TICK_MS = 1000
LIVENESS_CHECK_S = 3
RESIZE_FRAME_MS = 16
RESIZE_SETTLE_MS = 150
GUI_LOCK_PATH = DATA_DIR / ".musicmatch_gui.lock"
SHOW_PATH = DATA_DIR / ".musicmatch_show"
HUE_PAIR_SECONDS = 30
IDLE_STEPS = [10, 15, 30, 45, 60, 90, 120, 180, 300, 600, 900, 1800, 3600]


def _fmt_seconds(sec: int) -> str:
    return f"{sec} s" if sec < 60 else f"{sec // 60} min"


def _blank_placeholder(value: str) -> str:
    return "" if value.startswith("PASTE_") else value


def window_layout(width: int, height: int, scale: float) -> tuple[bool, int, int]:
    compact = width < 720 * scale
    if compact:
        stage_width = width
        pane = width
    else:
        stage_width = round(min(max(0.36 * width, 288 * scale),
                                max(288 * scale, height - 236 * scale)))
        pane = width - stage_width
    columns = 2 if (pane - 48 * scale - 12) >= (2 * 320 + 40) * scale else 1
    return compact, int(stage_width), columns


class QueueLogHandler(logging.Handler):
    def __init__(self, events: queue.Queue):
        super().__init__(logging.INFO)
        self.events = events

    def emit(self, record: logging.LogRecord) -> None:
        self.events.put(("log", record.getMessage()))


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.events: queue.Queue = queue.Queue()
        self.cfg = self._load()
        self._save_job: str | None = None
        self._loading = False
        self._connecting_spotify = False
        self._layout_job = None
        self._layout_finish_job = None
        self._layout_size = None
        self._settings_columns = None
        self._config_mtime = self._read_mtime()
        self._track_key: str | None = None
        self._track_color = None
        self._cover: Image.Image | None = None
        self._state_seen: tuple | None = None
        self._state_sig: tuple | None = None
        self._state_checked = 0.0
        self._ticks = 0
        self._bg_running: bool | None = None
        self._update: updates.Update | None = None
        self._scanning = False
        self._last_message = None
        self._measure_fonts: dict[str, tkfont.Font] = {}
        self.lights_holder = None
        self._search_button = None
        self.wait_stepper = None
        self.idle_well = None
        self.neutral_well = None
        self.keys_button = None
        self.keys_card = None
        self._spotify_row = None
        self._bg_row = None
        self.bg_btn = None
        self._keys_button_text = None
        self._first_run_order = False

        self.s = w.scale_factor(root)
        family = w.font_family(root)
        k = 1.3 if sys.platform == "darwin" else 1.0
        title_family, title_weight = family, "bold"
        if sys.platform == "win32":
            try:
                if "Segoe UI Semibold" in set(tkfont.families(root)):
                    title_family, title_weight = "Segoe UI Semibold", "normal"
            except tk.TclError:
                pass
        self.fonts = {
            "title": (title_family, round(17 * k), title_weight),
            "heading": (title_family, round(11 * k), title_weight),
            "body": (family, round(10 * k)),
            "small": (family, round(9 * k)),
        }

        self.sync_var = tk.BooleanVar(value=self.cfg.sync_enabled)
        self.brightness = tk.IntVar(value=self.cfg.brightness)
        self.boost = tk.DoubleVar(value=self.cfg.min_saturation)
        self.fade = tk.DoubleVar(value=self.cfg.fade_seconds)
        self.mode = tk.StringVar(value=self.cfg.color_mode)
        self.auto_on = tk.BooleanVar(value=self.cfg.auto_turn_on)
        self.idle_action = tk.StringVar(value=self.cfg.idle_action)
        self.idle_after = tk.IntVar(value=int(self.cfg.idle_after))
        self.autostart = tk.BooleanVar(value=self.cfg.start_at_login)
        self.client_id = tk.StringVar(value=_blank_placeholder(self.cfg.spotify_client_id))
        self.client_secret = tk.StringVar(value=_blank_placeholder(self.cfg.spotify_client_secret))
        self._keys_open = not self._has_keys()
        self._spotify_status = ("Not connected", w.TEXT_2)

        root.title("MusicMatch")
        root.configure(bg=w.BG)
        root.resizable(True, True)
        root.minsize(round(380 * self.s), round(420 * self.s))
        screen_w, screen_h = root.winfo_screenwidth(), root.winfo_screenheight()
        default_w = max(round(380 * self.s), min(round(1080 * self.s), screen_w - 100))
        default_h = max(round(420 * self.s), min(round(640 * self.s), screen_h - 140))
        self._default_size = (default_w, default_h)
        root.geometry(f"{default_w}x{default_h}")

        self._build()
        _style_title_bar(root)
        _set_icon(root)
        logging.getLogger().addHandler(QueueLogHandler(self.events))
        root.protocol("WM_DELETE_WINDOW", self._quit)
        root.bind("<Map>", self._on_map, add="+")
        root.after(100, self._drain_events)

        if sys.platform == "darwin":  # Dock icon clicked / app opened again
            root.createcommand("::tk::mac::ReopenApplication", self._show_window)

        self._check_spotify_login()
        self._sync_login_item()
        if sys.platform == "win32":
            self._background(autostart.install_windows_app)
        svc.start_background()
        self._poll_background()
        if not self.cfg.lights:  # first run: go look for lights straight away
            root.after(400, self._discover)
        root.after(1000, self._check_updates)

    def _has_keys(self) -> bool:
        return bool(self.cfg.spotify_client_id and not self.cfg.spotify_client_id.startswith("PASTE_"))

    # ---------- layout ----------

    def _build(self) -> None:
        s, f = self.s, self.fonts
        self.update_banner = tk.Frame(self.root, bg=w.BG, padx=round(12 * s), pady=round(8 * s))
        self.update_label = tk.Label(self.update_banner, text="", font=f["small"],
                                     bg=w.BG, fg=w.TEXT, anchor="w", justify="left",
                                     padx=0, pady=0, bd=0)
        download = w.Button(self.update_banner, s, "Download", f["small"],
                            self._download_update)
        download.pack(side="right", padx=(round(10 * s), 0))
        self.update_label.pack(side="left", fill="x", expand=True)
        self.update_label.bind("<Configure>", lambda event: self.update_label.configure(
            wraplength=max(1, event.width)))

        self.body = tk.Frame(self.root, bg=w.BG)
        self.body.pack(fill="both", expand=True)
        self.hero = self.stage = w.Stage(
            self.body, s, f, self.brightness, self.sync_var,
            self._commit_brightness, self._sync_toggled)
        self.hero.set_sync_label("Sync lights with Spotify")

        self.right = tk.Frame(self.body, bg=w.BG)
        self.right.columnconfigure(0, weight=1)
        self.right.rowconfigure(0, weight=1)
        self.viewport = w.ScrollableFrame(self.right, center_content=False)
        self.viewport.grid(row=0, column=0, sticky="nsew")
        footer = tk.Frame(self.right, bg=w.BG)
        footer.grid(row=1, column=0, sticky="ew")
        footer.columnconfigure(0, weight=1)
        footer.rowconfigure(1, minsize=round(self._font_for_measure(f["small"]).metrics("linespace") + 20 * s))
        tk.Frame(footer, bg=w.HAIRLINE, height=max(1, round(s))).grid(row=0, column=0, sticky="ew")
        self.status = tk.Label(footer, text="", font=f["small"], fg=w.TEXT_2, bg=w.BG,
                               anchor="w", justify="left", padx=0, pady=0, bd=0)
        self.status.grid(row=1, column=0, sticky="ew", padx=round(24 * s), pady=round(10 * s))

        self.settings = tk.Frame(self.viewport.content, bg=w.BG)
        self.settings.pack(fill="both", expand=True, padx=round(24 * s),
                           pady=(round(20 * s), round(24 * s)))
        self._build_settings(window_layout(*self._default_size, s)[2])
        self.body.bind("<Configure>", self._queue_layout, add="+")
        self.root.after_idle(self._queue_layout)

    def _build_settings(self, columns: int) -> None:
        s = self.s
        for child in self.settings.winfo_children():
            child.destroy()
        self._light_widgets = []
        self._settings_columns = columns
        first_run = not self._has_keys()
        self._first_run_order = first_run
        self.settings.columnconfigure(0, weight=1, uniform="settings")
        if columns == 2:
            self.settings.columnconfigure(1, weight=1, uniform="settings")
            left = tk.Frame(self.settings, bg=w.BG)
            left.grid(row=0, column=0, sticky="new", padx=(0, round(20 * s)))
            right = tk.Frame(self.settings, bg=w.BG)
            right.grid(row=0, column=1, sticky="new", padx=(round(20 * s), 0))
            self.left_column, self.right_column = left, right
            if first_run:
                self._build_connection_section(left)
                self._build_lights_section(left)
                self._build_color_section(right)
                self._build_music_section(right)
            else:
                self._build_lights_section(left)
                self._build_color_section(left)
                self._build_music_section(right)
                self._build_connection_section(right)
        else:
            self.settings.columnconfigure(1, weight=0, uniform="")
            column = tk.Frame(self.settings, bg=w.BG)
            column.grid(row=0, column=0, sticky="new")
            self.left_column = self.right_column = column
            order = (self._build_connection_section, self._build_lights_section,
                     self._build_color_section, self._build_music_section) if first_run else (
                     self._build_lights_section, self._build_color_section,
                     self._build_music_section, self._build_connection_section)
            for build in order:
                build(column)
        self.viewport.canvas.after_idle(self.viewport._sync_content)

    def _queue_layout(self, _event=None) -> None:
        if self._layout_job is None:
            self._layout_job = self.root.after(RESIZE_FRAME_MS, self._resize_layout)

    def _resize_layout(self) -> None:
        self._layout_job = None
        width = self.body.winfo_width()
        height = self.body.winfo_height()
        if width <= 1 or height <= 1:
            return
        layout = window_layout(width, height, self.s)
        key = (layout, width, height)
        if key == self._layout_size:
            return
        self._layout_size = key
        compact, stage_width, columns = layout
        pane_width = width if compact else width - stage_width
        if compact:
            self.stage.grid_configure(row=0, column=0, sticky="ew")
            self.right.grid_configure(row=1, column=0, sticky="nsew")
            self.body.columnconfigure(0, weight=1, minsize=0)
            self.body.columnconfigure(1, weight=0, minsize=0)
            self.body.rowconfigure(0, weight=0, minsize=round(196 * self.s))
            self.body.rowconfigure(1, weight=1, minsize=0)
            stage_height = round(196 * self.s)
        else:
            self.stage.grid_configure(row=0, column=0, sticky="nsew")
            self.right.grid_configure(row=0, column=1, sticky="nsew")
            self.body.columnconfigure(0, weight=0, minsize=stage_width)
            self.body.columnconfigure(1, weight=1, minsize=0)
            self.body.rowconfigure(0, weight=1, minsize=0)
            self.body.rowconfigure(1, weight=0, minsize=0)
            stage_height = height
        self.hero.resize(stage_width, stage_height, compact)
        if columns != self._settings_columns:
            self._build_settings(columns)
        content_width = max(1, pane_width - 12)
        self.viewport.canvas.itemconfigure(self.viewport._window, width=content_width)
        self.status.configure(wraplength=max(1, pane_width - round(48 * self.s)))
        self._schedule_resize_finish()

    def _schedule_resize_finish(self) -> None:
        if self._layout_finish_job is not None:
            self.root.after_cancel(self._layout_finish_job)
        self._layout_finish_job = self.root.after(RESIZE_SETTLE_MS, self._finish_resize)

    def _finish_resize(self) -> None:
        self._layout_finish_job = None
        self.hero.finish_resize()

    # ---------- sections ----------

    def _section(self, parent, title: str, buttons=()) -> tk.Frame:
        s = self.s
        top = 28 if parent.winfo_children() else 0
        heading = tk.Frame(parent, bg=w.BG, height=round(34 * s))
        heading.pack(fill="x", pady=(round(top * s), round(6 * s)))
        heading.pack_propagate(False)
        tk.Label(heading, text=title, font=self.fonts["heading"], fg=w.TEXT, bg=w.BG,
                 anchor="w", padx=0, pady=0, bd=0).pack(side="left")
        rows = tk.Frame(parent, bg=w.BG)
        rows.pack(fill="x")
        rows.buttons = {}
        for text, command in reversed(list(buttons)):
            button = w.Button(heading, s, text, self.fonts["small"], command)
            button.pack(side="right", padx=(round(8 * s), 0))
            rows.buttons[text] = button
        return rows

    def _row(self, rows, label: str, detail: str | None = None) -> tk.Frame:
        s = self.s
        height = 54 if detail is not None else 44
        row = tk.Frame(rows, bg=w.BG, height=round(height * s))
        row.pack(fill="x")
        row.pack_propagate(False)
        hair = tk.Frame(row, bg=w.HAIRLINE, height=max(1, round(s)))
        hair.pack(side="top", fill="x", padx=(0, round(3 * s)))
        row._hair = hair
        if detail is not None:
            left = tk.Frame(row, bg=w.BG)
            left.pack(side="left")
            first = tk.Label(left, text=label, font=self.fonts["body"], fg=w.TEXT, bg=w.BG,
                             anchor="w", justify="left", padx=0, pady=0, bd=0)
            first.pack(anchor="w")
            second = tk.Label(left, text=detail, font=self.fonts["small"], fg=w.TEXT_2, bg=w.BG,
                              anchor="w", justify="left", padx=0, pady=0, bd=0)
            second.pack(anchor="w")
            row._left = left
            row._labels = [first, second]
        else:
            first = tk.Label(row, text=label, font=self.fonts["body"], fg=w.TEXT, bg=w.BG,
                             anchor="w", justify="left", padx=0, pady=0, bd=0)
            first.pack(side="left")
            row._left = first
            row._labels = [first]
        for text_label in row._labels:
            text_label._full_text = text_label.cget("text")
            measure_font = self._font_for_measure(text_label.cget("font"))
            text_label.config(text=w.fit_text(text_label._full_text, measure_font,
                                              round(240 * s)))
        row.bind("<Configure>", lambda _event, widget=row: self._fit_row(widget), add="+")
        return row

    def _font_for_measure(self, font) -> tkfont.Font:
        key = str(font)
        if key not in self._measure_fonts:
            self._measure_fonts[key] = tkfont.Font(font=font)
        return self._measure_fonts[key]

    @staticmethod
    def _padx_total(value) -> float:
        parts = str(value).replace("(", " ").replace(")", " ").replace(",", " ").split()
        total = 0.0
        for part in parts:
            try:
                total += float(part)
            except ValueError:
                pass
        return total

    def _fit_row(self, row) -> None:
        width = row.winfo_width()
        if width <= 1:
            width = round(320 * self.s)
        left = row._left
        reserved = 0.0
        for child in row.winfo_children():
            if child is row._hair or child is left:
                continue
            try:
                info = child.pack_info()
                reserved += child.winfo_reqwidth() + self._padx_total(info.get("padx", 0))
            except tk.TclError:
                continue
        avail = max(round(24 * self.s), width - reserved - round(16 * self.s))
        for label in row._labels:
            shown = w.fit_text(label._full_text, self._font_for_measure(label.cget("font")), avail)
            if label.cget("text") != shown:
                label.config(text=shown)

    def _set_detail(self, row, text: str, color: str | None = None) -> None:
        label = row._labels[1]
        label._full_text = text
        if color is not None:
            label.config(fg=color)
        row.after_idle(lambda: self._fit_row(row))

    def _build_lights_section(self, parent) -> None:
        rows = self._section(parent, "Lights", [("Flash", self._test_lights), ("Search", self._discover)])
        self.lights_holder = rows
        self._search_button = rows.buttons.get("Search")
        self._light_widgets = []
        self._build_lights_card()

    def _build_color_section(self, parent) -> None:
        s, f = self.s, self.fonts
        rows = self._section(parent, "Color")
        row = self._row(rows, "Pick from")
        self.mode_seg = w.Segmented(row, s, [("Spotify", "spotify"), ("Vibrant", "vibrant"),
                                             ("Dominant", "dominant")], self.mode, f["small"],
                                    command=self._changed)
        self.mode_seg.pack(side="right", padx=(round(12 * s), 0))
        self._slider_row(rows, "Boost", self.boost, 0, 1, 0.05, lambda v: f"{float(v):.0%}")
        self._slider_row(rows, "Fade", self.fade, 0, 3, 0.1,
                         lambda v: "Off" if float(v) < 0.05 else f"{float(v):.1f} s")
        row = self._row(rows, "Black and white covers")
        self.neutral_well = w.ColorWell(row, s, self.cfg.neutral_color,
                                        lambda: self._pick_color("neutral_color"))
        self.neutral_well.pack(side="right", padx=(round(12 * s), 0))

    def _slider_row(self, rows, label: str, var, lo, hi, step, fmt, on_release=None) -> None:
        s, f = self.s, self.fonts
        row = tk.Frame(rows, bg=w.BG, height=round(44 * s))
        row.pack(fill="x")
        row.pack_propagate(False)
        tk.Frame(row, bg=w.HAIRLINE, height=max(1, round(s))).pack(
            side="top", fill="x", padx=(0, round(3 * s)))
        label_frame = tk.Frame(row, bg=w.BG, width=round(104 * s))
        label_frame.pack(side="left", fill="y")
        label_frame.pack_propagate(False)
        tk.Label(label_frame, text=label, font=f["body"], fg=w.TEXT, bg=w.BG,
                 anchor="w", padx=0, pady=0, bd=0).pack(fill="both", expand=True)
        value_frame = tk.Frame(row, bg=w.BG, width=round(52 * s))
        value_frame.pack(side="right", fill="y", padx=(0, round(3 * s)))
        value_frame.pack_propagate(False)
        value_label = tk.Label(value_frame, text=fmt(var.get()), font=f["small"], fg=w.TEXT_2,
                               bg=w.BG, anchor="e", padx=0, pady=0, bd=0)
        value_label.pack(fill="both", expand=True)
        trace_id = var.trace_add("write", lambda *_: value_label.config(text=fmt(var.get())))

        def untrace(_event=None):
            try:
                var.trace_remove("write", trace_id)
            except (tk.TclError, ValueError):
                pass

        value_label.bind("<Destroy>", untrace, add="+")

        def released():
            self._changed()
            if on_release:
                on_release()

        slider = w.Slider(row, s, round(10 * s), var, lo, hi, step, on_release=released)
        slider.pack(side="left", fill="x", expand=True,
                    padx=(round(12 * s), round(12 * s)))

    def _build_music_section(self, parent) -> None:
        s, f = self.s, self.fonts
        rows = self._section(parent, "Music starts and stops")
        row = self._row(rows, "Turn lights on when music starts")
        w.Toggle(row, s, self.auto_on, command=self._changed).pack(side="right", padx=(round(12 * s), 0))
        row = self._row(rows, "When music stops")
        self.idle_seg = w.Segmented(row, s, [("Keep", "keep"), ("Turn off", "off"), ("Idle color", "color")],
                                    self.idle_action, f["small"], command=self._idle_action_changed)
        self.idle_seg.pack(side="right", padx=(round(12 * s), 0))
        row = self._row(rows, "Wait before that")
        self.wait_stepper = w.Stepper(row, s, self.idle_after, IDLE_STEPS, _fmt_seconds, f["body"],
                                      command=self._changed)
        self.wait_stepper.pack(side="right", padx=(round(12 * s), 0))
        row = self._row(rows, "Idle color")
        self.idle_well = w.ColorWell(row, s, self.cfg.idle_color, lambda: self._pick_color("idle_color"))
        self.idle_well.pack(side="right", padx=(round(12 * s), 0))
        self._sync_idle_controls()

    def _sync_idle_controls(self) -> None:
        self.wait_stepper.set_enabled(self.idle_action.get() != "keep")
        self.idle_well.set_enabled(self.idle_action.get() == "color")

    def _idle_action_changed(self) -> None:
        self._sync_idle_controls()
        self._changed()

    def _build_connection_section(self, parent) -> None:
        s, f = self.s, self.fonts
        rows = self._section(parent, "Connection")
        spotify_text, spotify_color = self._spotify_status
        self._spotify_row = self._row(rows, "Spotify", spotify_text)
        self._set_detail(self._spotify_row, spotify_text, spotify_color)
        button_text = "Change keys" if self._has_keys() else "Add keys"
        self._keys_button_text = button_text
        self.keys_button = w.Button(self._spotify_row, s, button_text, f["small"], self._toggle_keys)
        self.keys_button.pack(side="right", padx=(round(12 * s), 0))
        self.keys_card = self._build_keys_card(rows)
        if self._keys_open:
            self.keys_card.pack(fill="x", after=self._spotify_row)
        self._bg_row = self._row(rows, "Keep syncing in the background", self._bg_text())
        self.bg_btn = w.Button(self._bg_row, s, "Stop" if self._bg_running else "Start",
                               f["small"], self._toggle_background)
        self.bg_btn.pack(side="right", padx=(round(12 * s), 0))
        row = self._row(rows, "Start at login")
        login_toggle = w.Toggle(row, s, self.autostart, command=self._login_toggled)
        login_toggle.pack(side="right", padx=(round(12 * s), 0))
        if not autostart.supported():
            login_toggle.set_enabled(False)

    def _bg_text(self) -> str:
        return "Running, also when this window is closed" if self._bg_running else "Stopped"

    def _entry_row(self, parent, label: str, var: tk.StringVar, show: str) -> None:
        s, f = self.s, self.fonts
        row = tk.Frame(parent, bg=w.BG)
        row.pack(fill="x", pady=(0, round(8 * s)))
        tk.Label(row, text=label, font=f["small"], fg=w.TEXT_2, bg=w.BG,
                 anchor="w", padx=0, pady=0, bd=0).pack(fill="x", pady=(0, round(4 * s)))
        border = tk.Frame(row, bg=w.CONTROL, highlightthickness=1,
                          highlightbackground=w.CONTROL_HI, highlightcolor=w.CONTROL_HI)
        border.pack(fill="x", padx=(0, round(3 * s)))
        pad = round(6 * s)
        entry = tk.Entry(border, textvariable=var, show=show, font=f["body"], bg=w.CONTROL,
                         fg=w.TEXT, insertbackground=w.TEXT, relief="flat", bd=0,
                         highlightthickness=0, selectbackground=w.TEXT, selectforeground=w.BG)
        entry.pack(fill="x", padx=pad, pady=pad)
        entry.bind("<FocusIn>", lambda _event: border.configure(highlightbackground=w.TEXT))
        entry.bind("<FocusOut>", lambda _event: border.configure(highlightbackground=w.CONTROL_HI))

    def _build_keys_card(self, parent) -> tk.Frame:
        s, f = self.s, self.fonts
        holder = tk.Frame(parent, bg=w.BG)
        form = tk.Frame(holder, bg=w.BG)
        form.pack(fill="x", pady=(round(4 * s), 0))

        line = tk.Frame(form, bg=w.BG)
        line.pack(fill="x", pady=(0, round(6 * s)))
        tk.Label(line, text="1. Create an app on ", font=f["small"], fg=w.TEXT_2,
                 bg=w.BG, padx=0, pady=0, bd=0).pack(side="left")
        w.TextLink(line, "Spotify's developer site", lambda: webbrowser.open(DASHBOARD_URL),
                   f["small"]).pack(side="left")
        tk.Label(line, text=" (needs Premium)", font=f["small"], fg=w.TEXT_2,
                 bg=w.BG, padx=0, pady=0, bd=0).pack(side="left")

        step = tk.Frame(form, bg=w.BG)
        step.pack(fill="x", pady=(0, round(6 * s)))
        tk.Label(step, text="2. Give it this redirect address:", font=f["small"], fg=w.TEXT_2,
                 bg=w.BG, anchor="w", padx=0, pady=0, bd=0).pack(fill="x")
        redirect_row = tk.Frame(step, bg=w.BG)
        redirect_row.pack(fill="x", pady=(round(2 * s), 0))
        redirect = self.cfg.spotify_redirect_uri
        w.Button(redirect_row, s, "Copy", f["small"], lambda: self._copy(redirect)).pack(
            side="right", padx=(round(8 * s), 0))
        tk.Label(redirect_row, text=redirect, font=f["small"], fg=w.TEXT, bg=w.BG,
                 anchor="w", padx=0, pady=0, bd=0).pack(side="left", fill="x", expand=True)

        tk.Label(form, text="3. Paste its keys here:", font=f["small"], fg=w.TEXT_2, bg=w.BG,
                 anchor="w", padx=0, pady=0, bd=0).pack(fill="x", pady=(0, round(6 * s)))
        self._entry_row(form, "Client ID", self.client_id, "")
        self._entry_row(form, "Client secret", self.client_secret, "•")
        w.Button(form, s, "Connect", f["small"], self._connect_spotify, primary=True).pack(
            anchor="e", pady=(round(6 * s), round(10 * s)))
        return holder

    def _build_lights_card(self) -> None:
        s = self.s
        holder = self.lights_holder
        for child in holder.winfo_children():
            child.destroy()
        self._light_widgets = []
        entries = [devices.normalize(e) for e in self.cfg.lights]
        for i, entry in enumerate(entries):
            name = entry.get("name") or devices.DRIVERS[entry["type"]].brand
            brand = devices.DRIVERS[entry["type"]].brand
            detail = entry["host"] if name.startswith(brand) else f"{brand}, {entry['host']}"
            row = self._row(holder, name, detail)
            var = tk.BooleanVar(value=entry.get("enabled", True))
            toggle = w.Toggle(row, s, var, command=lambda i=i, v=var: self._light_toggled(i, v.get()))
            toggle.pack(side="right", padx=(round(12 * s), 0))
            self._light_widgets.append(toggle)
        if self._scanning:
            self._text_row(holder, "Searching your network...")
        elif not entries:
            self._text_row(holder, "No lights yet. Search looks for lights on your Wi-Fi.")
        self._search_button.set_enabled(not self._scanning)
        self.viewport.canvas.after_idle(self.viewport._sync_content)

    def _text_row(self, parent, text: str) -> None:
        row = self._row(parent, text)
        row._labels[0].config(fg=w.TEXT_2)
        self._fit_row(row)

    def _light_toggled(self, index: int, on: bool) -> None:
        lights = [devices.normalize(e) for e in self.cfg.lights]
        lights[index] = {**lights[index], "enabled": on}
        self.cfg = replace(self.cfg, lights=lights)
        self._changed()

    def _copy(self, text: str) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self._set_status(f"Copied {text}")

    def _update_keys_button(self) -> None:
        text = "Change keys" if self._has_keys() else "Add keys"
        if text != self._keys_button_text:
            self._keys_button_text = text
            self.keys_button.set_text(text)
            self._spotify_row.after_idle(lambda: self._fit_row(self._spotify_row))

    # ---------- now playing ----------

    def _set_bg_status(self, running: bool) -> None:
        self._set_detail(self._bg_row, self._bg_text(), w.TEXT_2)
        self.bg_btn.set_text("Stop" if running else "Start")
        self._bg_row.after_idle(lambda: self._fit_row(self._bg_row))

    def _poll_background(self) -> None:
        """Mirror the background service's state file in the window."""
        state = svc.background_state()
        running = state is not None
        if running != self._bg_running:
            self._bg_running = running
            self._set_bg_status(running)
        status = state.get("status") if state else "stopped"
        message = state.get("message") if state else None
        seen = (status, state.get("item_id"), tuple(state.get("color") or ()),
                message if status == "setup" else None) if state else ("stopped",)
        if message and message != self._last_message:
            self._last_message = message
            self._set_status(message)
        if seen == self._state_seen:
            return
        self._state_seen = seen

        if status == "playing":
            self._show_track(state)
            return
        self._track_key = None
        self._track_color = None
        self._cover = None
        title, sub = {
            "idle": ("Nothing playing", "Play something on Spotify, on any device"),
            "paused": ("Sync is off", "Your lights stay as they are"),
            "setup": ("Almost there", (state or {}).get("message", "").split(" (")[0]),
            "error": ("Having trouble", "Retrying in a moment..."),
            "starting": ("Starting...", ""),
        }.get(status, ("Background sync is stopped", "Start it under Connection to sync your lights"))
        self.hero.set_content(title, sub, "", None, None)

    def _show_track(self, state: dict) -> None:
        key = state.get("image_url") or state.get("item_id")
        color = tuple(state["color"])
        previous = self._track_key
        self._track_key, self._track_color = key, color
        title = state.get("title", "") or ""
        artist = state.get("artist", "") or ""
        album = state.get("album", "") or ""
        device = state.get("device") or ""
        self.hero.set_text(title, f"{artist}\n{album}", f"Playing on {device}" if device else "")
        self.hero.set_color(color)
        if key != previous:
            threading.Thread(target=self._fetch_cover, args=(key, state.get("image_url")),
                             daemon=True).start()

    def _fetch_cover(self, key, url: str | None) -> None:
        """Off the Tk thread: download the cover at album size when Spotify offers it."""
        cover = None
        if url:
            from .color import fetch_image

            urls = [url]
            if "ab67616d00001e02" in url:
                urls = [url.replace("ab67616d00001e02", "ab67616d0000b273"), url]
            for candidate in urls:
                try:
                    cover = Image.open(io.BytesIO(fetch_image(candidate)))
                    cover.load()
                    break
                except Exception as exc:
                    log.debug("Cover download failed: %s", exc)
        self.events.put(("hero", (key, cover)))

    # ---------- settings ----------

    def _load(self) -> Config:
        try:
            return load_config()
        except (ConfigError, ValueError) as exc:
            if CONFIG_PATH.exists():
                messagebox.showwarning("MusicMatch", f"Couldn't read config.json:\n{exc}\n\nUsing defaults.")
            return Config()

    def _settings_from_ui(self) -> Config:
        try:
            idle_after = max(5, int(self.idle_after.get()))
        except (tk.TclError, ValueError):
            idle_after = int(self.cfg.idle_after)
        return replace(
            self.cfg,
            spotify_client_id=self.client_id.get().strip(),
            spotify_client_secret=self.client_secret.get().strip(),
            brightness=int(self.brightness.get()),
            min_saturation=round(float(self.boost.get()), 2),
            fade_seconds=round(float(self.fade.get()), 1),
            color_mode=self.mode.get(),
            auto_turn_on=bool(self.auto_on.get()),
            idle_action=self.idle_action.get(),
            idle_after=idle_after,
            sync_enabled=bool(self.sync_var.get()),
            start_at_login=bool(self.autostart.get()),
        )

    def _changed(self) -> None:
        if self._loading:
            return
        self.cfg = self._settings_from_ui()
        self._update_keys_button()
        if self._save_job:
            self.root.after_cancel(self._save_job)
        self._save_job = self.root.after(SAVE_DELAY_MS, self._save)

    def _save(self) -> None:
        self._save_job = None
        try:
            save_config(self.cfg)
            self._config_mtime = self._read_mtime()
        except OSError as exc:
            self._set_status(f"Couldn't save settings: {exc}")

    def _read_mtime(self) -> float | None:
        try:
            return CONFIG_PATH.stat().st_mtime
        except OSError:
            return None

    def _reload_if_changed_on_disk(self) -> None:
        """config.json edited elsewhere (CLI brightness command, by hand): show those
        values instead of later saving stale ones over them."""
        mtime = self._read_mtime()
        if mtime == self._config_mtime or self._save_job:
            return
        self._config_mtime = mtime
        try:
            fresh = load_config()
        except (ConfigError, ValueError):
            return
        lights_changed = fresh.lights != self.cfg.lights
        self.cfg = fresh
        self._loading = True
        try:
            if lights_changed:
                self._build_lights_card()
            self.brightness.set(fresh.brightness)
            self.boost.set(fresh.min_saturation)
            self.fade.set(fresh.fade_seconds)
            self.mode.set(fresh.color_mode)
            self.auto_on.set(fresh.auto_turn_on)
            self.idle_action.set(fresh.idle_action)
            self.idle_after.set(int(fresh.idle_after))
            self.autostart.set(fresh.start_at_login)
            self.sync_var.set(fresh.sync_enabled)
            self.client_id.set(_blank_placeholder(fresh.spotify_client_id))
            self.client_secret.set(_blank_placeholder(fresh.spotify_client_secret))
            self.neutral_well.set_color(fresh.neutral_color)
            self.idle_well.set_color(fresh.idle_color)
            self._sync_idle_controls()
            self._update_keys_button()
        finally:
            self._loading = False

    def _pick_color(self, attr: str) -> None:
        current = w.to_hex(getattr(self.cfg, attr))
        rgb, _ = colorchooser.askcolor(color=current, parent=self.root)
        if not rgb:
            return
        self.cfg = replace(self.cfg, **{attr: tuple(int(c) for c in rgb)})
        (self.neutral_well if attr == "neutral_color" else self.idle_well).set_color(getattr(self.cfg, attr))
        self._changed()

    def _commit_brightness(self) -> None:
        self._changed()
        self._brightness_released()

    def _brightness_released(self) -> None:
        if not self.cfg.lights:
            return
        lights, level, fade = list(self.cfg.lights), self.cfg.brightness, self.cfg.fade_seconds

        def work():
            from .lights import LightGroup

            LightGroup(lights, fade_seconds=fade, auto_turn_on=False).set_brightness(level)

        self._background(work)

    # ---------- actions ----------

    def _ready(self, quiet: bool = False) -> bool:
        try:
            self.cfg.validate()
            return True
        except ConfigError as exc:
            if not quiet:
                messagebox.showinfo("MusicMatch", str(exc).split(" (")[0])
            return False

    def _sync_toggled(self) -> None:
        if self.sync_var.get() and not self._ready():
            self.sync_var.set(False)
            return
        self._changed()
        svc.start_background()

    def _toggle_background(self) -> None:
        if self._bg_running:
            svc.stop_background()
            self._set_status("Stopping background...")
        else:
            svc.start_background()
            self._set_status("Starting background...")

    def _login_toggled(self) -> None:
        self._changed()
        enabled = bool(self.autostart.get())
        self._background(lambda: autostart.set_enabled(enabled))

    def _sync_login_item(self) -> None:
        """Keep the OS login item matching the saved setting (e.g. after moving the folder)."""
        if autostart.supported() and self.cfg.start_at_login:
            self._background(lambda: autostart.set_enabled(True))

    def _toggle_keys(self) -> None:
        if self._keys_open:
            self.keys_card.pack_forget()
            self._keys_open = False
        else:
            self.keys_card.pack(fill="x", after=self._spotify_row)
            self._keys_open = True
        self.viewport.canvas.after_idle(self.viewport._sync_content)

    def _discover(self) -> None:
        if self._scanning:
            return
        self._scanning = True
        self._build_lights_card()
        self._set_status(f"Searching your network for {', '.join(devices.BRANDS)} lights...")
        keys = dict(self.cfg.hue_keys)

        self._background(lambda: self.events.put(("lights", devices.discover(timeout=3, hue_keys=keys))),
                         error_kind="lights_error")

    def _lights_found(self, found: list[dict], unpaired: list[dict]) -> None:
        self._scanning = False
        seen = {devices.identity(e) for e in found}
        before = {devices.identity(devices.normalize(e)) for e in self.cfg.lights}
        merged = [e for e in devices.merge(self.cfg.lights, found)
                  if e.get("enabled", True) or devices.identity(e) in seen]  # forget gone + unwanted
        self.cfg = replace(self.cfg, lights=merged)
        self._build_lights_card()
        self._changed()
        new = len(seen - before)
        if unpaired:
            self._pair_hue(unpaired)
        elif found:
            self._set_status(f"Found {len(found)} light(s)" + (f", {new} new." if new else "."))
        else:
            self._set_status("No lights found. Use the same home network (not guest Wi-Fi), and try "
                             "disconnecting the VPN or allowing LAN access. On Windows, allow MusicMatch "
                             "through the firewall on Private networks. On Mac, enable MusicMatch "
                             "in System Settings > Privacy & Security > Local Network. Govee and "
                             "Yeelight also need LAN Control switched on in their apps.")

    def _pair_hue(self, bridges: list[dict]) -> None:
        self._set_status("Found a Philips Hue bridge: press the round button on top of it now...")

        def work():
            deadline = time.monotonic() + HUE_PAIR_SECONDS
            waiting = list(bridges)
            while waiting and time.monotonic() < deadline:
                for bridge in list(waiting):
                    key = devices.hue.pair(bridge["host"])
                    if key:
                        lights = devices.hue.lights_on_bridge(bridge["bridge"], bridge["host"], key)
                        self.events.put(("hue_paired", (bridge["bridge"], key, lights)))
                        waiting.remove(bridge)
                time.sleep(1)
            if waiting:
                self.events.put(("log", "The Hue bridge wasn't paired (button not pressed in time). "
                                        "Click Search to retry."))

        self._background(work)

    def _hue_paired(self, bridge: str, key: str, lights: list[dict]) -> None:
        self.cfg = replace(self.cfg, hue_keys={**self.cfg.hue_keys, bridge: key},
                           lights=devices.merge(self.cfg.lights, lights))
        self._build_lights_card()
        self._changed()
        self._set_status(f"Paired with Philips Hue: {len(lights)} colour light(s) added.")

    def _test_lights(self) -> None:
        if not self.cfg.lights:
            self._set_status("No lights yet. Search for lights first.")
            return
        lights = list(self.cfg.lights)
        self._set_status("Flashing red, green, blue...")

        def work():
            from .lights import LightGroup

            LightGroup(lights, fade_seconds=0, auto_turn_on=True).identify()
            self.events.put(("log", "Test done."))

        self._background(work)

    def _connect_spotify(self) -> None:
        if self._connecting_spotify:
            self._set_status("Spotify login is already open. Sign in and click Agree in your browser, then return here. "
                             "The request expires after three minutes if you need to try again.")
            return
        self._changed()
        if not self.cfg.spotify_client_id or not self.cfg.spotify_client_secret:
            self._set_status("Paste your Client ID and Client secret first, then click Connect.")
            return
        self._save()
        self._connecting_spotify = True
        self._set_spotify("Click Agree in your browser...", w.TEXT_2)
        self._set_status("Opening Spotify in your default browser is normal. Sign in and click Agree; "
                         "MusicMatch will connect automatically when Spotify redirects back. "
                         f"If Spotify shows a redirect error, its dashboard must use exactly {self.cfg.spotify_redirect_uri}.")
        cfg = self.cfg

        def work():
            from .spotify_client import connect_spotify

            self.events.put(("spotify", connect_spotify(cfg)))

        self._background(work, error_kind="spotify_error")

    def _check_spotify_login(self) -> None:
        if not (self.cfg.spotify_client_id and TOKEN_CACHE_PATH.exists()):
            return
        cfg = self.cfg

        def work():
            from .spotify_client import cached_login

            name = cached_login(cfg)
            if name:
                self.events.put(("spotify", name))

        self._background(work, error_kind="spotify_error")

    def _background(self, fn, error_kind: str = "error") -> None:
        def run():
            try:
                fn()
            except Exception as exc:
                self.events.put((error_kind, str(exc)))

        threading.Thread(target=run, daemon=True).start()

    # ---------- events from worker threads ----------

    def _check_updates(self) -> None:
        self.root.after(updates.CHECK_INTERVAL_SECONDS * 1000, self._check_updates)
        self._background(lambda: self.events.put(("update", updates.check_for_update())))

    def _show_update(self, update: updates.Update | None) -> None:
        self._update = update
        if update is None:
            self.update_banner.pack_forget()
            return
        self.update_label.configure(text=f"MusicMatch {update.version} is available.")
        self.update_banner.pack(side="top", fill="x", before=self.body)

    def _download_update(self) -> None:
        if self._update is not None:
            webbrowser.open(self._update.download_url)

    def _drain_events(self) -> None:
        try:
            while True:
                kind, data = self.events.get_nowait()
                self._handle(kind, data)
        except queue.Empty:
            pass
        visible = self.root.state() not in ("withdrawn", "iconic")
        self._ticks += 1
        self._poll_background_if_changed()
        if not visible or self._ticks % 4 == 0:
            self._reload_if_changed_on_disk()
            if SHOW_PATH.exists():
                SHOW_PATH.unlink(missing_ok=True)
                self._show_window()
        self.root.after(TICK_MS if visible else HIDDEN_TICK_MS, self._drain_events)

    def _poll_background_if_changed(self) -> None:
        """The service rewrites its state file only when something changes, so one
        stat() per tick is enough; the full check (which also notices a crashed
        service) runs every few seconds."""
        try:
            st = svc.STATE_PATH.stat()
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            sig = None
        now = time.monotonic()
        if sig != self._state_sig or now - self._state_checked > LIVENESS_CHECK_S:
            self._state_sig, self._state_checked = sig, now
            self._poll_background()

    def _show_window(self) -> None:
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def _on_map(self, event) -> None:
        if event.widget is self.root:
            self._state_sig = None
            self._poll_background_if_changed()

    def _handle(self, kind: str, data) -> None:
        if kind in ("log", "error"):
            self._set_status(data)
        elif kind == "hero":
            key, cover = data
            if key == self._track_key:
                self._cover = cover
                self.hero.set_cover(cover)
        elif kind == "spotify":
            self._connecting_spotify = False
            was_first_run = self._first_run_order
            self._set_spotify(f"Connected as {data}", w.TEXT_2)
            self._set_status(f"Spotify connected as {data}. You can close the browser tab and play some music.")
            if was_first_run:
                self._build_settings(self._settings_columns)
            if self._keys_open:
                self._toggle_keys()
        elif kind == "spotify_error":
            self._connecting_spotify = False
            self._set_spotify("Not connected", w.ERROR)
            self._set_status(f"Spotify: {data}")
        elif kind == "lights":
            self._lights_found(*data)
        elif kind == "lights_error":
            self._scanning = False
            self._build_lights_card()
            self._set_status(f"Couldn't search for lights: {data}")
        elif kind == "hue_paired":
            self._hue_paired(*data)
        elif kind == "update":
            self._show_update(data)

    def _set_spotify(self, text: str, color: str) -> None:
        self._spotify_status = (text, color)
        self._set_detail(self._spotify_row, text, color)

    def _set_status(self, text: str) -> None:
        self.status.config(text=text)

    def _quit(self) -> None:
        if self._save_job:
            self.root.after_cancel(self._save_job)
            self._save()
        self.root.destroy()  # the background service keeps syncing


def _style_title_bar(root: tk.Tk) -> None:
    """Dark native title bar so the window reads as one piece."""
    try:
        if sys.platform == "win32":
            import ctypes

            root.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
            dark = ctypes.c_int(1)
            for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (new / old builds)
                if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(dark), 4) == 0:
                    break
            r, g, b = w.to_rgb(w.BG)
            caption = ctypes.c_int(int(r) | int(g) << 8 | int(b) << 16)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(caption), 4)  # caption color
        elif sys.platform == "darwin":
            root.tk.call("::tk::unsupported::MacWindowStyle", "appearance", root._w, "darkaqua")
    except Exception:
        pass


def _set_icon(root: tk.Tk) -> None:
    root._icons = [ImageTk.PhotoImage(logo.app_icon(px)) for px in (256, 64, 48, 32, 16)]  # type: ignore[attr-defined]
    root.iconphoto(True, *root._icons)  # type: ignore[attr-defined]
    if sys.platform == "win32":
        try:
            _set_taskbar_identity(root)
        except Exception as exc:
            log.debug("Taskbar identity not set: %s", exc)


def _set_taskbar_identity(root: tk.Tk) -> None:
    """Give the window its own taskbar entry and icon. Python from the Microsoft Store
    is a packaged app, so Windows would otherwise group the window under Python and
    ignore SetCurrentProcessExplicitAppUserModelID; a per-window property still works."""
    import ctypes
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [("d1", wintypes.DWORD), ("d2", wintypes.WORD), ("d3", wintypes.WORD), ("d4", ctypes.c_ubyte * 8)]

        def __init__(self, text: str):
            import uuid

            u = uuid.UUID(text)
            super().__init__(u.time_low, u.time_mid, u.time_hi_version, (ctypes.c_ubyte * 8)(*u.bytes[8:]))

    class PROPERTYKEY(ctypes.Structure):
        _fields_ = [("fmtid", GUID), ("pid", wintypes.DWORD)]

    class PROPVARIANT(ctypes.Structure):
        _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort),
                    ("r3", ctypes.c_ushort), ("val", ctypes.c_void_p), ("pad", ctypes.c_void_p)]

    root.update_idletasks()
    hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
    store = ctypes.c_void_p()
    iid = GUID("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99")  # IID_IPropertyStore
    hr = ctypes.windll.shell32.SHGetPropertyStoreForWindow(hwnd, ctypes.byref(iid), ctypes.byref(store))
    if hr != 0:
        raise OSError(hr)
    vtable = ctypes.cast(ctypes.cast(store, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    proto = ctypes.WINFUNCTYPE
    set_value = proto(ctypes.HRESULT, ctypes.c_void_p, ctypes.POINTER(PROPERTYKEY), ctypes.POINTER(PROPVARIANT))(vtable[6])
    commit = proto(ctypes.HRESULT, ctypes.c_void_p)(vtable[7])
    release = proto(ctypes.c_ulong, ctypes.c_void_p)(vtable[2])

    fmtid = GUID("9f4c2855-9f79-4b39-a8d0-e1d42de1d5f3")  # PKEY_AppUserModel_*
    values = {
        5: "MusicMatch.App",  # ID
        2: subprocess.list2cmdline(svc.command("window")),  # RelaunchCommand
        3: str(RESOURCES / "assets" / "MusicMatch.ico") + ",0",  # RelaunchIconResource
        4: "MusicMatch",  # RelaunchDisplayNameResource
    }
    keep = []
    try:
        for pid, text in values.items():
            buf = ctypes.create_unicode_buffer(text)
            keep.append(buf)
            pv = PROPVARIANT(vt=31, val=ctypes.cast(buf, ctypes.c_void_p))  # VT_LPWSTR
            set_value(store, ctypes.byref(PROPERTYKEY(fmtid, pid)), ctypes.byref(pv))
        commit(store)
    finally:
        release(store)


def main() -> None:
    from .app import AlreadyRunning, _acquire_instance_lock

    try:
        window_lock = _acquire_instance_lock(GUI_LOCK_PATH)
    except AlreadyRunning:
        SHOW_PATH.touch()  # the open window brings itself to the front
        return
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(message)s",
        filename=str(LOG_PATH),
    )
    for noisy in ("flux_led", "urllib3", "spotipy"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # otherwise Windows bitmap-scales the window
            # Own taskbar identity, so it shows the MusicMatch icon rather than Python's.
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("MusicMatch.App")
        except Exception:
            pass
    root = tk.Tk()
    App(root)
    root.mainloop()
    window_lock.close()


if __name__ == "__main__":
    main()

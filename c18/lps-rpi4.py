#!/usr/bin/env python3
import gi, os, json, re, random, calendar, glob
from datetime import datetime, timedelta
gi.require_version('Gtk', '3.0')
gi.require_version('Gst', '1.0')
gi.require_version('GstVideo', '1.0')
gi.require_version('GdkPixbuf', '2.0')
from gi.repository import Gtk, Gst, Gdk, GLib, GstVideo, GdkPixbuf

from dataclasses import dataclass
from typing import List, Dict, Optional, Tuple

# -------------------------- Schedule CSV support --------------------------

@dataclass
class ScheduleEntry:
    monday: int
    tuesday: int
    wednesday: int
    thursday: int
    friday: int
    saturday: int
    sunday: int
    hour: int          # 0..23
    minute: int        # 0..59
    random: int        # 0..15 (minutes of random delay before action starts)
    duration: int      # seconds, 1..600 (informational)
    text: str          # toast at start (optional)
    action: str        # ACT_*
    data: str          # expected "FF"
    hour_expr: str = ""
    minute_expr: str = ""

def _resolve_path(candidates: List[str]) -> Optional[str]:
    from pathlib import Path as _P
    for c in candidates:
        try:
            p = _P(c)
            if p.exists():
                print(f"[DEBUG] Resolved path: {str(p)}")
                return str(p)
        except Exception:
            pass
    return None

def _resolve_schedule_path() -> Optional[str]:
    return _resolve_path([
        "schedule.csv",
        os.path.join(os.path.dirname(__file__), "schedule.csv"),
        os.path.join(os.getcwd(), "schedule.csv"),
        "/mnt/data/schedule.csv",
    ])

def _resolve_scriptjson_path() -> Optional[str]:
    return _resolve_path([
        "script.json",
        os.path.join(os.path.dirname(__file__), "script.json"),
        os.path.join(os.getcwd(), "script.json"),
        "/mnt/data/script.json",
    ])

def _parse_time_field(value: str, max_value: int, label: str) -> List[int]:
    value = (value or "").strip()
    if not value:
        return [0]
    if value == "*":
        return list(range(0, max_value + 1))
    if value.startswith("*/"):
        try:
            step = int(value[2:])
        except ValueError as ex:
            raise ValueError(f"Invalid {label} step expression '{value}'") from ex
        if step <= 0:
            raise ValueError(f"Invalid {label} step '{value}'")
        return list(range(0, max_value + 1, step))
    try:
        parsed = int(value)
    except ValueError as ex:
        raise ValueError(f"Invalid {label} value '{value}'") from ex
    if not (0 <= parsed <= max_value):
        raise ValueError(f"{label} value '{value}' out of range 0..{max_value}")
    return [parsed]


def load_schedule() -> Tuple[List[ScheduleEntry], Dict[int, List[ScheduleEntry]]]:
    import csv as _csv
    schedule_path = _resolve_schedule_path()
    entries: List[ScheduleEntry] = []
    by_wd: Dict[int, List[ScheduleEntry]] = {i: [] for i in range(7)}
    if not schedule_path:
        print("[ERROR] schedule.csv not found")
        return entries, by_wd

    try:
        with open(schedule_path, newline="", encoding="utf-8") as f:
            print("[DEBUG] Loading schedule.csv")
            reader = _csv.reader(f, delimiter=";")
            # Read header so we can locate HH/MM columns explicitly
            try:
                header = next(reader)
            except StopIteration:
                return entries, by_wd

            header_lookup = {col.strip().upper(): idx for idx, col in enumerate(header)}
            # Default back to legacy positional indices if HH/MM missing
            hh_idx = header_lookup.get("HH", 7)
            mm_idx = header_lookup.get("MM", 8)

            for row_num, row in enumerate(reader, start=2):
                if not row or all((c.strip() == "" for c in row)):
                    continue
                max_len = max(14, hh_idx + 1, mm_idx + 1)
                row = (row + [""] * max_len)[:max_len]
                try:
                    m, tu, w, th, fr, sa, su = [int((v or "0").strip() or "0") for v in row[:7]]
                    hour_raw = (row[hh_idx] if hh_idx < len(row) else "0")
                    minute_raw = (row[mm_idx] if mm_idx < len(row) else "0")
                    rnd = int((row[9] or "0").strip() or "0")
                    dur = int((row[10] or "0").strip() or "0")
                    text = (row[11] or "").strip()
                    action = (row[12] or "").strip()
                    data = (row[13] or "").strip()

                    hours = _parse_time_field(hour_raw, 23, "hour")
                    minutes = _parse_time_field(minute_raw, 59, "minute")

                    for hour in hours:
                        for minute in minutes:
                            e = ScheduleEntry(
                                m,
                                tu,
                                w,
                                th,
                                fr,
                                sa,
                                su,
                                hour,
                                minute,
                                rnd,
                                dur,
                                text,
                                action,
                                data,
                                hour_expr=hour_raw.strip(),
                                minute_expr=minute_raw.strip(),
                            )
                            print(f"[DEBUG] Adding scheduled action: {e}")
                            entries.append(e)
                            flags = [m, tu, w, th, fr, sa, su]
                            for wd, flag in enumerate(flags):  # Monday=0 .. Sunday=6
                                if flag:
                                    by_wd[wd].append(e)
                except Exception as ex:
                    print(f"[ERROR] Row {row_num} parse error: {ex} | {row}")
    except Exception as ex:
        print(f"[ERROR] Failed reading schedule.csv: {ex}")
        return entries, by_wd

    print(f"[DEBUG] Loaded {len(entries)} entries from {schedule_path}")
    return entries, by_wd

# -------------------------- Script JSON support --------------------------

_RANGE_RE = re.compile(r"\[(\d+)\s*(?:\.\.|\.)\s*(\d+)\]")  # accepts [1..5] and [1.5]

def expand_slideshow_paths(pattern: str) -> List[str]:
    """Expand a numeric range in an image pattern into all candidate paths."""
    match = _RANGE_RE.search(pattern)
    if not match:
        return [pattern]
    start, end = int(match.group(1)), int(match.group(2))
    if start > end:
        start, end = end, start
    return [
        pattern[:match.start()] + str(number) + pattern[match.end():]
        for number in range(start, end + 1)
    ]


def expand_play_random(pattern: str) -> str:
    def repl(m):
        a, b = int(m.group(1)), int(m.group(2))
        if a > b: a, b = b, a
        return str(random.randint(a, b))
    return _RANGE_RE.sub(repl, pattern)

def load_actions_script() -> Dict[str, List[Dict[str, str]]]:
    path = _resolve_scriptjson_path()
    if not path:
        print("[ERROR] script.json not found.")
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            if not isinstance(data, dict):
                print("[ERROR] Invalid top-level JSON type.")
                return {}
            print("[DEBUG] Loaded script.json")
            return data
    except Exception as ex:
        print(f"[ERROR] Failed reading script.json: {ex}")
        return {}

# -------------------------- Config support --------------------------

def _resolve_config_path() -> str:
    return os.path.join(os.path.dirname(__file__), "lps.rc")

def load_config() -> Dict[str, str]:
    path = _resolve_config_path()
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                print(f"[DEBUG] Loaded config from {path}")
                return data
    except Exception as ex:
        print(f"[WARN] Failed reading config {path}: {ex}")
    return {}

def save_config(data: Dict[str, str]) -> None:
    path = _resolve_config_path()
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, sort_keys=True)
        print(f"[INFO] Saved config to {path}")
    except Exception as ex:
        print(f"[ERROR] Failed writing config {path}: {ex}")

# -------------------------- GStreamer init --------------------------

Gst.init(None)

# Fallback if the hour-mapped file doesn't exist
FALLBACK_PATH = "/home/tme520/Videos/LPS/c18/c18 - sitting 1.mp4"
VIDEO_BASE_DIR = "/home/tme520/Videos/LPS/c18"
VOYAGE_SLIDESHOW_DIR = "/home/tme520/Videos/LPS/lps-basepack/slideshow/mystery"
VOYAGE_MUSIC_DIR = "/home/tme520/Music/LPS"
VOYAGE_SLIDE_SECONDS = 10
PROVERBS_MIN_NUMBER = 1
PROVERBS_MAX_NUMBER = 147
WEEKDAY_NAMES = [
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
]

def path_for_hour(hour: int) -> str:
    # C18
    # candidate = os.path.join(VIDEO_BASE_DIR, f"c18 - {hour:02d}h.mp4")
    # C10
    # candidate = os.path.join("/home/tme520/Videos/LPS/c10/announcements/FR/", f"c10 - {hour:02d}h.mp4")
    candidate = os.path.join("/home/tme520/Videos/LPS/lps-basepack/FR/", f"{hour:02d}h.mp4")
    return candidate if os.path.exists(candidate) else FALLBACK_PATH

def path_for_random_proverbs() -> str:
    proverb_number = random.randint(PROVERBS_MIN_NUMBER, PROVERBS_MAX_NUMBER)
    return os.path.join(VIDEO_BASE_DIR, f"c18 - proverbs {proverb_number}.mp4")

# Top-row digit keys only (never the numeric keypad).
JOURNEY_ACTIONS_BY_KEYVAL = {
    Gdk.KEY_1: "ACT_JOURNEY1",
    Gdk.KEY_2: "ACT_JOURNEY2",
    Gdk.KEY_3: "ACT_JOURNEY3",
    Gdk.KEY_4: "ACT_JOURNEY4",
    Gdk.KEY_5: "ACT_JOURNEY5",
    Gdk.KEY_6: "ACT_JOURNEY6",
    Gdk.KEY_7: "ACT_JOURNEY7",
    Gdk.KEY_8: "ACT_JOURNEY8",
    Gdk.KEY_9: "ACT_JOURNEY9",
    Gdk.KEY_0: "ACT_JOURNEY0",
}

def journey_action_for_keyval(keyval):
    """Return ACT_JOURNEYn for a top-row digit key, or None."""
    return JOURNEY_ACTIONS_BY_KEYVAL.get(keyval)

JOURNEY_ACTION_NAMES = frozenset(JOURNEY_ACTIONS_BY_KEYVAL.values())

def is_journey_action(action_name) -> bool:
    """True if action_name is one of ACT_JOURNEY0 .. ACT_JOURNEY9."""
    return action_name in JOURNEY_ACTION_NAMES

# -------------------------- Player Window --------------------------

class FullscreenPlayer(Gtk.Window):
    def __init__(self):
        print("")
        print("---====== *** ======---")
        print("[INFO] Should be the 1st message we see")
        super().__init__(title="LPS - C18")
        self.connect("destroy", self.on_destroy)

        # Load schedule + actions at startup
        self.schedule, self.schedule_by_weekday = load_schedule()
        print(f"[DEBUG] schedule: {self.schedule}")
        self.actions_script = load_actions_script()
        self.config = load_config()
        self.selected_language = self.config.get("language", "English")

        # Day roll state (for random offsets + fired flags)
        self._today_key = datetime.now().date()
        self._today_offsets: Dict[int, int] = {}      # idx -> minutes
        self._today_fired: Dict[int, bool] = {}       # idx -> fired
        self._seed_today_offsets()
        self._last_day_greeting_date = self._today_key

        # Playback queue and state
        self.play_queue: List[str] = []
        self._playing: bool = False  # True when a video is currently playing
        self._slideshow_source = None
        self._slideshow_paths: List[str] = []
        self._slideshow_last_path: Optional[str] = None
        self.voyage_mode_enabled = False
        self._voyage_image_index = 0
        self._voyage_music_paths: List[str] = []
        self._voyage_music_index = 0
        self.proverbs_mode_enabled = False
        self._last_proverbs_play_minute: Optional[datetime] = None

        # Minimal window chrome
        self.set_decorated(False)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_keep_above(True)
        # self.set_accept_focus(False)
        # self.set_type_hint(Gdk.WindowTypeHint.SPLASHSCREEN)
        self.set_accept_focus(True)
        self.set_focus_on_map(True)
        self.set_type_hint(Gdk.WindowTypeHint.NORMAL)

        # Fullscreen on primary monitor
        disp = Gdk.Display.get_default()
        mon = disp.get_primary_monitor() or disp.get_monitor(0)
        geo = mon.get_geometry()
        self.move(geo.x, geo.y)
        self.resize(geo.width, geo.height)
        self.connect("realize", self.on_window_realize)

        # Overlay stack
        self.overlay = Gtk.Overlay()
        self.add(self.overlay)

        # GStreamer pipeline. gtkglsink renders into a GTK widget while
        # glsinkbin performs conversion and scaling through OpenGL. This keeps
        # Gtk.Overlay labels above the video without the costly software
        # videoscale/videoconvert chain previously used with gtksink.
        self.pipe = Gst.ElementFactory.make("playbin", None)
        if not self.pipe:
            raise RuntimeError("Unable to create the GStreamer 'playbin' element.")

        self.video_widget = None
        self.using_overlay = False

        self.gtk_gl_sink = Gst.ElementFactory.make("gtkglsink", "gtk_gl_sink")
        self.gl_sink_bin = Gst.ElementFactory.make("glsinkbin", "gl_sink_bin")
        if not self.gtk_gl_sink or not self.gl_sink_bin:
            raise RuntimeError(
                "The GStreamer 'gtkglsink' and 'glsinkbin' elements are required. "
                "Install them with: sudo apt install gstreamer1.0-gl gstreamer1.0-gtk3"
            )

        if self.gtk_gl_sink.find_property("force-aspect-ratio"):
            self.gtk_gl_sink.set_property("force-aspect-ratio", False)

        self.gl_sink_bin.set_property("sink", self.gtk_gl_sink)
        self.pipe.set_property("video-sink", self.gl_sink_bin)

        self.video_widget = self.gtk_gl_sink.props.widget
        self.video_widget.set_hexpand(True)
        self.video_widget.set_vexpand(True)
        self.overlay.add(self.video_widget)

        # The slideshow is a separate fullscreen layer below the clock and
        # other overlays. It is hidden whenever video playback begins.
        self.slideshow_image = Gtk.Image()
        self.slideshow_image.set_hexpand(True)
        self.slideshow_image.set_vexpand(True)
        self.slideshow_image.set_halign(Gtk.Align.CENTER)
        self.slideshow_image.set_valign(Gtk.Align.CENTER)
        self.slideshow_image.set_no_show_all(True)
        self.overlay.add_overlay(self.slideshow_image)
        self.slideshow_image.hide()

        # gtkglsink renders into this GTK widget, so Gtk.Overlay children stay
        # above the video under both Wayland and X11.
        self._update_widget_background(self.video_widget, "white")

        self._set_video_overlay_background("white")

        # Clock label
        self.clock_label = Gtk.Label()
        self.clock_label.set_name("clock-label")
        self.clock_label.set_halign(Gtk.Align.START)
        self.clock_label.set_valign(Gtk.Align.START)
        self.clock_label.set_margin_top(12)
        self.clock_label.set_margin_start(16)
        self.clock_label.set_margin_end(16)
        self.clock_label.set_margin_bottom(8)
        self.overlay.add_overlay(self.clock_label)
        try:
            self.overlay.set_overlay_pass_through(self.clock_label, True)
        except Exception:
            pass

        # Toast label
        self.toast_label = Gtk.Label()
        self.toast_label.set_name("toast-label")
        self.toast_label.set_halign(Gtk.Align.CENTER)
        self.toast_label.set_valign(Gtk.Align.END)
        self.toast_label.set_margin_bottom(40)
        self.overlay.add_overlay(self.toast_label)
        try:
            self.overlay.set_overlay_pass_through(self.toast_label, True)
        except Exception:
            pass
        self.toast_hide_source = None

        # Bible action number overlay. The video is now necessarily a GTK
        # widget, so this label cannot fall behind a native video surface.
        self.bible_number_label = Gtk.Label()
        self.bible_number_label.set_name("bible-number-label")
        self.bible_number_label.set_halign(Gtk.Align.CENTER)
        self.bible_number_label.set_valign(Gtk.Align.CENTER)
        self.bible_number_label.set_no_show_all(True)
        self.overlay.add_overlay(self.bible_number_label)
        try:
            self.overlay.set_overlay_pass_through(self.bible_number_label, True)
        except Exception:
            pass
        self.bible_number_label.hide()
        self._bible_number_value: Optional[int] = None
        self._bible_number_overlay_armed = False

        # CSS styling
        bg_path = os.path.join(os.path.dirname(__file__), "hk_bg_01.png")
        bg_uri = None
        if os.path.exists(bg_path):
            try:
                bg_uri = GLib.filename_to_uri(bg_path, None)
                print(f"[DEBUG] Loaded PNG background {bg_path}")
            except Exception as ex:
                print(f"[WARN] Failed to create URI for background image: {ex}")
        else:
            print(f"[WARN] Background image not found at {bg_path}")

        css_parts = [
            "#clock-label {",
            "    font-size: 20pt; font-weight: 700; color: white;",
            "    padding: 7px 10px; background-color: rgba(0,0,0,0.35);",
            "    border-radius: 8px; text-shadow: 0 1px 2px rgba(0,0,0,0.7);",
            "}",
            "#toast-label {",
            "    font-size: 16pt; font-weight: 600; color: white;",
            "    padding: 8px 12px; background-color: rgba(0,0,0,0.55);",
            "    border-radius: 12px; text-shadow: 0 1px 2px rgba(0,0,0,0.8);",
            "}",
            "#bible-number-label {",
            "    font-size: 120pt; font-weight: 800; color: white;",
            "    padding: 12px 20px; background-color: rgba(0,0,0,0.55);",
            "    border-radius: 16px; text-shadow: 0 2px 4px rgba(0,0,0,0.85);",
            "}",
            ".schedule-panel { background-color: rgba(0,0,0,0.45); border-radius: 8px; padding: 5px; }",
            "#schedule-view, #schedule-view.view { font-size: 8pt; }",
            "#schedule-view header button { font-size: 8pt; padding: 1px 2px; min-height: 18px; }",
            ".calendar-panel { background-color: rgba(0,0,0,0.45); border-radius: 8px; padding: 8px 10px; }",
            "#calendar-title { font-size: 13pt; font-weight: 600; color: white; margin-bottom: 3px; }",
            ".calendar-day-label { font-size: 9pt; color: white; padding: 2px 4px; border-radius: 5px; }",
            ".calendar-day-today { background-color: rgba(255,255,255,0.25); color: black; font-weight: 700; }",
            ".config-panel { background-color: rgba(0,0,0,0.7); border-radius: 12px; padding: 20px 28px; }",
            "#config-title { font-size: 20pt; font-weight: 700; color: white; margin-bottom: 8px; }",
            ".config-section-title { font-size: 14pt; font-weight: 600; color: white; }",
            ".config-option { font-size: 12pt; color: white; }",
            ".config-save-button { font-size: 12pt; font-weight: 700; padding: 8px 16px; }",
            "GtkWindow { background-color: black; }",
            "GtkOverlay { background-color: transparent; }",
        ]

        if bg_uri:
            css_parts.append(
                "GtkWindow, GtkOverlay, GtkWindow.window-idle, GtkOverlay.window-idle, "
                "GtkWindow.window-playing, GtkOverlay.window-playing {"
            )
            css_parts.extend([
                f"    background-image: url('{bg_uri}');",
                "    background-size: cover;",
                "    background-position: center;",
                "    background-repeat: no-repeat;",
                "}",
            ])

        css = "\n".join(css_parts).encode("utf-8")

        provider = Gtk.CssProvider(); provider.load_from_data(css)
        screen = Gdk.Screen.get_default()
        Gtk.StyleContext.add_provider_for_screen(
            screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        self.get_style_context().add_class("window-idle")
        self.overlay.get_style_context().add_class("window-idle")

        # Schedule view (for visibility / debugging)
        self.build_schedule_view()
        self.build_calendar_view()
        self.build_config_view()
        self.config_visible = False
        self.config_box.hide()
        self.populate_schedule_view()
        self.update_calendar()
        self.highlight_next_upcoming()
        GLib.timeout_add_seconds(60, self._periodic_highlight)

        # Background colours used when idle vs playing
        self._black_rgba = self._parse_rgba("black")
        self._white_rgba = self._parse_rgba("white")
        self._set_window_background_color(self._black_rgba)

        # Hour-change playback state
        now = datetime.now()
        self.last_seen_hour = now.hour
        self.last_played_hour = None

        # Run the current hour video immediately (enqueue so it won't interrupt startup)
        GLib.idle_add(self.enqueue_hour_video, now.hour)

        # Tick every second: updates clock, hour-change, and checks scheduled actions
        self.update_clock()
        GLib.timeout_add_seconds(1, self.tick)

        # GStreamer bus
        bus = self.pipe.get_bus()
        bus.add_signal_watch()
        bus.connect("message::eos", self.on_eos)
        bus.connect("message::error", self.on_error)
        bus.connect("message::state-changed", self.on_state_changed)

        # Key bindings
        self.connect("key-press-event", self.on_key)

        # Show only the clock initially
        self.show_clock_only()

        # Startup sequence: queue wave hello (+ optional day greeting)
        self.enqueue_startup_sequence()

        # Action executor state
        self._action_running = False
        self._current_action_name = None
        self._manual_action_last_trigger: Dict[str, datetime] = {}
        self._step_timer_source = None
        self._step_chain_seq = 0
        self._current_step_chain_id = None
        self._cancelled_step_chain_ids = set()
        self._drop_pipeline_advance = False

    # -------------------------- UI helpers --------------------------

    def show_clock_only(self):
        if self.video_widget is not None:
            self.video_widget.hide()
        elif hasattr(self, "da"):
            self.da.hide()

    def show_video_layer(self):
        if self.video_widget is not None:
            self.video_widget.show()
        elif hasattr(self, "da"):
            self.da.show()

    def show_toast(self, message: str, seconds: int = 4):
        if not message:
            return
        self.toast_label.set_text(message)
        self.toast_label.show()
        if self.toast_hide_source:
            GLib.source_remove(self.toast_hide_source)
        def _hide():
            self.toast_label.hide()
            self.toast_hide_source = None
            return False
        self.toast_hide_source = GLib.timeout_add_seconds(seconds, _hide)

    # -------------------------- Config view --------------------------

    def build_config_view(self):
        self.config_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.config_box.get_style_context().add_class("config-panel")
        self.config_box.set_halign(Gtk.Align.CENTER)
        self.config_box.set_valign(Gtk.Align.CENTER)

        title = Gtk.Label(label="Configuration")
        title.set_name("config-title")
        title.set_halign(Gtk.Align.CENTER)
        self.config_box.pack_start(title, False, False, 0)

        language_label = Gtk.Label(label="Language")
        language_label.get_style_context().add_class("config-section-title")
        language_label.set_halign(Gtk.Align.START)
        self.config_box.pack_start(language_label, False, False, 0)

        language_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        language_box.set_halign(Gtk.Align.CENTER)
        self.language_en_button = Gtk.RadioButton.new_with_label_from_widget(None, "English")
        self.language_fr_button = Gtk.RadioButton.new_with_label_from_widget(self.language_en_button, "French")
        self.language_en_button.get_style_context().add_class("config-option")
        self.language_fr_button.get_style_context().add_class("config-option")
        self.language_en_button.connect("toggled", self.on_language_toggled, "English")
        self.language_fr_button.connect("toggled", self.on_language_toggled, "French")
        if self.selected_language == "French":
            self.language_fr_button.set_active(True)
        else:
            self.language_en_button.set_active(True)
        language_box.pack_start(self.language_en_button, False, False, 0)
        language_box.pack_start(self.language_fr_button, False, False, 0)
        self.config_box.pack_start(language_box, False, False, 0)

        save_button = Gtk.Button(label="Save")
        save_button.get_style_context().add_class("config-save-button")
        save_button.set_halign(Gtk.Align.CENTER)
        save_button.connect("clicked", self.on_save_config)
        self.config_box.pack_start(save_button, False, False, 8)

        self.overlay.add_overlay(self.config_box)
        try:
            self.overlay.set_overlay_pass_through(self.config_box, False)
        except Exception:
            pass
        self.config_box.hide()
        self.config_visible = False

    def on_language_toggled(self, button, language: str):
        if button.get_active():
            self.selected_language = language

    def on_save_config(self, _button):
        save_config({"language": self.selected_language})
        self.show_toast("Configuration saved")

    def toggle_config_visibility(self):
        currently_visible = self.config_box.get_visible()
        if currently_visible:
            self.config_box.hide()
            self.config_visible = False
        else:
            self.config_box.show_all()
            self.config_visible = True

    def hide_config_if_visible(self):
        if self.config_box.get_visible():
            self.config_box.hide()
            self.config_visible = False

    def _set_window_background_color(self, rgba):
        """Update the window/overlay background colour while keeping the video surface white."""

        def _apply(widget, target_rgba):
            if widget is None:
                return
            try:
                for state in (
                    Gtk.StateFlags.NORMAL,
                    Gtk.StateFlags.ACTIVE,
                    Gtk.StateFlags.PRELIGHT,
                    Gtk.StateFlags.SELECTED,
                    Gtk.StateFlags.INSENSITIVE,
                ):
                    widget.override_background_color(state, target_rgba)
            except Exception:
                pass

        # Main window / overlay background -> requested colour
        _apply(self, rgba)
        if hasattr(self, "overlay") and self.overlay is not None:
            _apply(self.overlay, rgba)

        # Video surfaces -> always white so letterboxing matches the video content
        white = getattr(self, "_white_rgba", None)
        for widget in (getattr(self, "video_widget", None), getattr(self, "da", None)):
            _apply(widget, white or rgba)

    def _update_background_state(self, playing: bool):
        widgets = [self]
        if hasattr(self, "overlay") and self.overlay is not None:
            widgets.append(self.overlay)
        if hasattr(self, "GtkOverlay.window-idle") and self.overlay is not None:
            targets.append(self.overlay)
        if hasattr(self, "GtkOverlay.window-playing") and self.overlay is not None:
            targets.append(self.overlay)
        if hasattr(self, "video_widget") and self.video_widget is not None:
            widgets.append(self.video_widget)
        if hasattr(self, "da") and self.da is not None:
            widgets.append(self.da)

        for widget in widgets:
            ctx = widget.get_style_context()
            if playing:
                ctx.remove_class("window-idle")
                ctx.add_class("window-playing")
            else:
                ctx.remove_class("window-playing")
                ctx.add_class("window-idle")

    def _set_video_overlay_background(self, color_spec: str):
        """Attempt to update the background color used by the video sink when letterboxed."""
        try:
            sink = self.pipe.get_property("video-sink")
        except Exception:
            sink = None
        if not sink:
            self._update_widget_background(self.video_widget or getattr(self, "da", None), color_spec)
            return

        rgba = self._parse_rgba(color_spec)
        color_int = 0xFF000000
        if color_spec.lower() == "white":
            color_int = 0xFFFFFFFF
        elif color_spec.lower() == "black":
            color_int = 0xFF000000

        def apply_color(element) -> bool:
            if element is None:
                return False
            try:
                if isinstance(element, GstVideo.VideoOverlay):
                    element.set_background_color(color_int)
                    return True
            except Exception:
                pass
            try:
                if hasattr(element, "set_background_color"):
                    element.set_background_color(color_int)
                    return True
            except Exception:
                pass
            try:
                if hasattr(element, "find_property") and element.find_property("background-color"):
                    try:
                        element.set_property("background-color", rgba)
                    except TypeError:
                        element.set_property("background-color", color_int)
                    return True
            except Exception:
                pass
            return False

        elements_to_try = [sink]
        if isinstance(sink, Gst.Bin):
            try:
                itr = sink.iterate_recurse()
                while True:
                    res, element = itr.next()
                    if res == Gst.IteratorResult.OK:
                        elements_to_try.append(element)
                    elif res == Gst.IteratorResult.RESYNC:
                        itr = sink.iterate_recurse()
                    else:
                        break
            except Exception:
                pass

        for element in elements_to_try:
            if apply_color(element):
                self._update_widget_background(self.video_widget or getattr(self, "da", None), color_spec)
                break
        else:
            self._update_widget_background(self.video_widget or getattr(self, "da", None), color_spec)

    def _update_widget_background(self, widget, color_spec: str):
        if widget is None:
            return
        rgba = self._parse_rgba(color_spec)
        try:
            for state in (
                Gtk.StateFlags.NORMAL,
                Gtk.StateFlags.ACTIVE,
                Gtk.StateFlags.PRELIGHT,
                Gtk.StateFlags.SELECTED,
                Gtk.StateFlags.INSENSITIVE,
            ):
                widget.override_background_color(state, rgba)
        except Exception:
            pass
        try:
            ctx = widget.get_style_context()
            if ctx:
                css = f".video-background-fixed {{ background-color: {color_spec}; }}"
                provider = Gtk.CssProvider()
                provider.load_from_data(css.encode("utf-8"))
                ctx.add_class("video-background-fixed")
                Gtk.StyleContext.add_provider(
                    ctx,
                    provider,
                    Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
                )
        except Exception:
            pass

    def _on_video_sink_changed(self, *_):
        # Apply asynchronously to ensure the newly-created sink is ready.
        GLib.idle_add(self._set_video_overlay_background, "white")

    def _parse_rgba(self, color_spec: str) -> Gdk.RGBA:
        rgba = Gdk.RGBA()
        if not rgba.parse(color_spec):
            # Fall back to opaque black if parsing fails
            rgba.red = rgba.green = rgba.blue = 0.0
            rgba.alpha = 1.0
        return rgba

    def _on_playback_started(self):
        self._update_background_state(True)
        self._set_window_background_color(self._white_rgba)
        self._set_video_overlay_background("white")
        if hasattr(self, "schedule_box"):
            self.schedule_box.hide()

    def _on_playback_stopped(self):
        self._update_background_state(False)
        self._set_window_background_color(self._black_rgba)
        self._set_video_overlay_background("white")
        if hasattr(self, "schedule_box"):
            if getattr(self, "schedule_visible", True):
                self.schedule_box.show_all()
            else:
                self.schedule_box.hide()

    # -------------------------- Window / sink hooks --------------------------

    def on_window_realize(self, *_):
        gdk_win = self.get_window()
        if gdk_win:
            disp = gdk_win.get_display()
            blank = Gdk.Cursor.new_for_display(disp, Gdk.CursorType.BLANK_CURSOR)
            gdk_win.set_cursor(blank)
        self.fullscreen()

    def on_da_realize(self, *_):
        if not self.using_overlay:
            return
        gdk_win = self.da.get_window()
        if not gdk_win:
            return
        handle = None
        if hasattr(gdk_win, "get_xid"):
            handle = gdk_win.get_xid()
        elif hasattr(gdk_win, "get_handle"):
            handle = gdk_win.get_handle()
        sink = self.pipe.get_property("video-sink")
        if handle and sink and hasattr(sink, "set_window_handle"):
            try:
                sink.set_window_handle(handle)
            except Exception:
                pass

    # -------------------------- Slideshow --------------------------

    def start_slideshow(self, seconds, pattern: str):
        """Show random images at an interval until the next video starts."""
        if self.voyage_mode_enabled:
            print("[Action] Slideshow action ignored because Voyage mode is enabled")
            return
        self._stop_slideshow()
        try:
            interval = max(1, int(seconds))
        except (TypeError, ValueError):
            print(f"[Action] Invalid Slideshow interval: {seconds!r}")
            return

        self._slideshow_paths = [
            path for path in expand_slideshow_paths(str(pattern))
            if path.lower().endswith(".png") and os.path.isfile(path)
        ]
        if not self._slideshow_paths:
            print(f"[Action] No PNG images found for slideshow: {pattern}")
            return
        if self._playing:
            print("[Action] Slideshow skipped because a video is already playing")
            self._slideshow_paths = []
            return

        print(
            f"[Action] Starting slideshow with {len(self._slideshow_paths)} image(s) "
            f"at {interval}-second intervals"
        )
        self._show_next_slideshow_image()
        self._slideshow_source = GLib.timeout_add_seconds(
            interval, self._show_next_slideshow_image
        )

    def _show_next_slideshow_image(self):
        if self._playing or not self._slideshow_paths:
            self._stop_slideshow()
            return False
        choices = [
            path for path in self._slideshow_paths
            if path != self._slideshow_last_path
        ] or self._slideshow_paths
        path = random.choice(choices)
        try:
            width = max(1, self.get_allocated_width())
            height = max(1, self.get_allocated_height())
            pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                path, width, height, True
            )
            self.slideshow_image.set_from_pixbuf(pixbuf)
            self.slideshow_image.show()
            self.slideshow_image.get_window() and self.slideshow_image.queue_draw()
            self._slideshow_last_path = path
            print(f"[Slideshow] Showing {path}")
        except Exception as ex:
            print(f"[Slideshow] Failed to display {path}: {ex}")
        return True

    def _stop_slideshow(self):
        if self._slideshow_source is not None:
            GLib.source_remove(self._slideshow_source)
            self._slideshow_source = None
        self._slideshow_paths = []
        self._slideshow_last_path = None
        if hasattr(self, "slideshow_image"):
            self.slideshow_image.hide()
            self.slideshow_image.clear()

    # -------------------------- Playback queue --------------------------

    def enqueue_file(self, path: str):
        if self.voyage_mode_enabled:
            print(f"[INFO] Video playback disabled in Voyage mode: {path}")
            return
        if not path or not os.path.exists(path):
            print(f"[ERROR] File not found, skipping: {path}")
            return
        if not self._playing:
            # Nothing is playing; start immediately
            self.play_file(path)
        else:
            self.play_queue.append(path)
            print(f"[INFO] Queued: {path} (queue length: {len(self.play_queue)})")

    def enqueue_hour_video(self, hour: int):
        if self.last_played_hour == hour:
            return False
        path = path_for_hour(hour)
        if not path or not os.path.exists(path):
            print(f"[WARN][HourChange] Missing file for hour {hour:02d}: {path}")
            return False
        self.enqueue_file(path)
        self.last_played_hour = hour
        return False

    def play_file(self, path: str):
        if self.voyage_mode_enabled:
            print(f"[INFO] Video playback disabled in Voyage mode: {path}")
            return
        if not path or not os.path.exists(path):
            print(f"[ERROR] File not found: {path}")
            # If this was supposed to start immediately, try next queued item
            self.try_play_next_in_queue()
            return
        print(f"[INFO] Playing {path}")
        self._stop_slideshow()
        self._on_playback_started()
        # Raise the video layer before showing any playback-specific overlays.
        # Showing it afterwards can place its native window above the Bible
        # number label, masking the number for the duration of the clip.
        self.show_video_layer()
        self._update_bible_number_overlay(path)
        try: self.pipe.set_state(Gst.State.NULL)
        except Exception: pass
        uri = Gst.filename_to_uri(os.path.abspath(path))
        self.pipe.set_property("uri", uri)
        self.pipe.set_state(Gst.State.PLAYING)
        self._playing = True

    def try_play_next_in_queue(self):
        if self.play_queue:
            next_path = self.play_queue.pop(0)
            self.play_file(next_path)
        else:
            self._playing = False
            self.stop_to_clock()

    def stop_to_clock(self):
        try: self.pipe.set_state(Gst.State.NULL)
        except Exception: pass
        self.show_clock_only()
        self._update_bible_number_overlay(None)
        self._on_playback_stopped()

    def _update_bible_number_overlay(self, path: Optional[str]):
        bible_file = "c18 - bible 4.mp4"
        should_show = (
            path
            and os.path.basename(path).lower() == bible_file
            and self._bible_number_overlay_armed
            and self._bible_number_value is not None
        )
        if should_show:
            self.bible_number_label.set_text(str(self._bible_number_value))
            self.bible_number_label.show()
            self._bible_number_overlay_armed = False
            return
        self.bible_number_label.hide()

    # -------------------------- GStreamer bus --------------------------

    def on_eos(self, *_):
        if self._drop_pipeline_advance:
            print("[DEBUG] Ignoring EOS after cancelled action")
            return
        if self.voyage_mode_enabled:
            self._play_next_voyage_song()
            return
        # Video finished; start next if queued
        self._playing = False
        self.try_play_next_in_queue()

    def on_error(self, bus, msg):
        err, debug = msg.parse_error()
        print(f"[ERROR][GStreamer] Error: {err}; debug: {debug}")
        if self._drop_pipeline_advance:
            print("[DEBUG] Ignoring pipeline error after cancelled action")
            return
        if self.voyage_mode_enabled:
            self._play_next_voyage_song()
            return
        self._playing = False
        self.try_play_next_in_queue()

    def on_state_changed(self, _bus, msg):
        if msg.src != self.pipe:
            return
        try:
            _old, new_state, _pending = msg.parse_state_changed()
        except Exception:
            return
        if new_state == Gst.State.PLAYING:
            self._drop_pipeline_advance = False
            self.hide_config_if_visible()
            if self.voyage_mode_enabled:
                # Voyage uses the same black canvas as the normal slideshow.
                # Audio playback must not switch the window to video-white.
                self._update_background_state(False)
                self._set_window_background_color(self._black_rgba)
            else:
                self._update_background_state(True)
                self._set_window_background_color(self._white_rgba)
        elif new_state in (Gst.State.NULL, Gst.State.READY, Gst.State.PAUSED):
            if not self._playing and not self.play_queue:
                self._update_background_state(False)
                self._set_window_background_color(self._black_rgba)

    # -------------------------- Keyboard --------------------------

    def on_key(self, _w, event):
        if event.keyval == Gdk.KEY_Escape:
            print("[DEBUG] Escape key pressed")
            self.quit_cleanly()
        elif event.keyval in (Gdk.KEY_s, Gdk.KEY_S):
            print("[DEBUG] S key pressed")
            self.toggle_schedule_visibility()
        elif event.keyval in (Gdk.KEY_r, Gdk.KEY_R):
            print("[DEBUG] R key pressed")
            self.schedule, self.schedule_by_weekday = load_schedule()
            self.populate_schedule_view()
            self._seed_today_offsets(force=True)
        elif event.keyval in (Gdk.KEY_c, Gdk.KEY_C):
            print("[DEBUG] C key pressed")
            self.toggle_config_visibility()
        elif event.keyval in (Gdk.KEY_a, Gdk.KEY_A):
            print("[DEBUG] A key pressed")
            if datetime.now().weekday() == 6:  # Sunday
                self._play_manual_action_once("ACT_A_KEY_ACTION_BIBLE")
            else:
                self._play_manual_action_once("ACT_A_KEY_ACTION")
        elif event.keyval in (Gdk.KEY_b, Gdk.KEY_B):
            print("[DEBUG] B key pressed")
            self._play_manual_action_once("ACT_BIBLE_STUDY")
        elif event.keyval in (Gdk.KEY_p, Gdk.KEY_P):
            print("[DEBUG] P key pressed")
            self.toggle_proverbs_mode()
        elif event.keyval in (Gdk.KEY_v, Gdk.KEY_V):
            print("[DEBUG] V key pressed")
            self.toggle_voyage_mode()
        else:
            journey_action = journey_action_for_keyval(event.keyval)
            if journey_action:
                if self.voyage_mode_enabled or self.proverbs_mode_enabled:
                    print(
                        f"[DEBUG] Ignoring {journey_action} because "
                        "Voyage or Proverbs mode is enabled"
                    )
                else:
                    print(f"[DEBUG] Journey key pressed ({journey_action})")
                    self._play_journey_action(journey_action)
        self.highlight_next_upcoming()
        GLib.timeout_add_seconds(60, self._periodic_highlight)

    def toggle_voyage_mode(self):
        self.voyage_mode_enabled = not self.voyage_mode_enabled
        if self.voyage_mode_enabled:
            self._enable_voyage_mode()
        else:
            self._disable_voyage_mode()

    def _enable_voyage_mode(self):
        print("[INFO] Voyage mode enabled")
        self.proverbs_mode_enabled = False
        self._last_proverbs_play_minute = None
        self.play_queue.clear()
        self._cancel_step_timer()
        self._action_running = False
        self._current_action_name = None
        self._stop_slideshow()
        try:
            self.pipe.set_state(Gst.State.NULL)
        except Exception:
            pass
        self._playing = False
        self.show_clock_only()
        self._update_background_state(False)
        self._set_window_background_color(self._black_rgba)

        self._slideshow_paths = sorted(
            glob.glob(os.path.join(VOYAGE_SLIDESHOW_DIR, "*.png")),
            key=str.casefold,
        )
        self._voyage_image_index = 0
        if self._slideshow_paths:
            self._show_next_voyage_image()
            self._slideshow_source = GLib.timeout_add_seconds(
                VOYAGE_SLIDE_SECONDS, self._show_next_voyage_image
            )
        else:
            print(f"[WARN][Voyage] No PNG images found in {VOYAGE_SLIDESHOW_DIR}")

        self._voyage_music_paths = sorted(
            glob.glob(os.path.join(VOYAGE_MUSIC_DIR, "*.mp3")),
            key=str.casefold,
        )
        self._voyage_music_index = 0
        if self._voyage_music_paths:
            self._play_next_voyage_song()
        else:
            print(f"[WARN][Voyage] No MP3 files found in {VOYAGE_MUSIC_DIR}")
        self.show_toast("Voyage mode ON")

    def _disable_voyage_mode(self):
        print("[INFO] Voyage mode disabled")
        try:
            self.pipe.set_state(Gst.State.NULL)
        except Exception:
            pass
        self._playing = False
        self._voyage_music_paths = []
        self._voyage_music_index = 0
        self._stop_slideshow()
        self.stop_to_clock()
        self.show_toast("Voyage mode OFF")

    def _show_next_voyage_image(self):
        if not self.voyage_mode_enabled or not self._slideshow_paths:
            return False
        path = self._slideshow_paths[self._voyage_image_index]
        self._voyage_image_index = (
            self._voyage_image_index + 1
        ) % len(self._slideshow_paths)
        try:
            width = max(1, self.get_allocated_width())
            height = max(1, self.get_allocated_height())
            pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                path, width, height, True
            )
            self.slideshow_image.set_from_pixbuf(pixbuf)
            self.slideshow_image.show()
            self.slideshow_image.queue_draw()
            print(f"[Voyage] Showing {path}")
        except Exception as ex:
            print(f"[WARN][Voyage] Failed to display {path}: {ex}")
        return True

    def _play_next_voyage_song(self):
        if not self.voyage_mode_enabled or not self._voyage_music_paths:
            return
        path = self._voyage_music_paths[self._voyage_music_index]
        self._voyage_music_index = (
            self._voyage_music_index + 1
        ) % len(self._voyage_music_paths)
        print(f"[Voyage] Playing {path}")
        try:
            self.pipe.set_state(Gst.State.NULL)
            self.pipe.set_property("uri", Gst.filename_to_uri(os.path.abspath(path)))
            self.pipe.set_state(Gst.State.PLAYING)
            self._playing = True
        except Exception as ex:
            print(f"[WARN][Voyage] Failed to play {path}: {ex}")

    def _is_journey_running(self) -> bool:
        return bool(self._action_running and is_journey_action(self._current_action_name))

    def _invalidate_current_step_chain(self):
        """Prevent already-scheduled Wait/idle callbacks from continuing this chain."""
        if self._current_step_chain_id is not None:
            self._cancelled_step_chain_ids.add(self._current_step_chain_id)
            self._current_step_chain_id = None

    def _cancel_running_journey(self):
        """Stop a running journey's step chain, clip, queue and slideshow. No clock flash."""
        name = self._current_action_name
        print(f"[Action] Cancelling {name}")
        self._invalidate_current_step_chain()
        self._cancel_step_timer()
        self._stop_slideshow()
        self.play_queue.clear()
        self._drop_pipeline_advance = True
        try:
            self.pipe.set_state(Gst.State.NULL)
        except Exception:
            pass
        try:
            bus = self.pipe.get_bus()
            if bus is not None:
                # Drop pending EOS/error from the clip we just stopped.
                bus.set_flushing(True)
                bus.set_flushing(False)
        except Exception:
            pass
        self._playing = False
        self._action_running = False
        self._current_action_name = None

    def _play_journey_action(self, action_name: str):
        """Trigger a journey action, ignoring rapid repeat events (1s)."""
        now = datetime.now()
        last_trigger = self._manual_action_last_trigger.get(action_name)
        if last_trigger and (now - last_trigger) < timedelta(seconds=1):
            print(f"[DEBUG] Ignoring repeat trigger for {action_name}")
            return
        if self._is_journey_running():
            self._cancel_running_journey()
        self._manual_action_last_trigger[action_name] = now
        self.run_action(action_name)
        if not self._playing:
            self._drop_pipeline_advance = False

    def _play_manual_action_once(self, action_name: str):
        """Trigger a manual action while ignoring rapid repeat events."""
        now = datetime.now()
        last_trigger = self._manual_action_last_trigger.get(action_name)
        if last_trigger and (now - last_trigger) < timedelta(seconds=1):
            print(f"[DEBUG] Ignoring repeat trigger for {action_name}")
            return

        if self._action_running and self._current_action_name == action_name:
            print(f"[DEBUG] {action_name} already running; ignoring manual trigger")
            return

        if self._is_journey_running():
            self._cancel_running_journey()

        self._manual_action_last_trigger[action_name] = now
        self.run_action(action_name)
        if not self._playing:
            self._drop_pipeline_advance = False

    def toggle_proverbs_mode(self):
        if self.voyage_mode_enabled:
            print("[INFO] Bible Proverbs mode is disabled in Voyage mode")
            return
        self.proverbs_mode_enabled = not self.proverbs_mode_enabled
        if self.proverbs_mode_enabled:
            self._enable_proverbs_mode()
        else:
            self._disable_proverbs_mode()

    def _enable_proverbs_mode(self):
        print("[INFO] Bible Proverbs mode enabled")
        self.play_queue.clear()
        self._cancel_step_timer()
        self._action_running = False
        self._current_action_name = None
        self._last_proverbs_play_minute = None
        self.stop_to_clock()
        self.show_toast("Bible Proverbs mode ON")
        self._play_proverbs_video_if_needed(datetime.now(), force=True)

    def _disable_proverbs_mode(self):
        print("[INFO] Bible Proverbs mode disabled")
        self.play_queue.clear()
        self._last_proverbs_play_minute = None
        self.stop_to_clock()
        self.show_toast("Bible Proverbs mode OFF")

    def _play_proverbs_video_if_needed(self, now: datetime, force: bool = False):
        current_minute = now.replace(second=0, microsecond=0)
        if not force and self._last_proverbs_play_minute == current_minute:
            return
        if self._playing:
            return

        proverb_path = path_for_random_proverbs()
        if not os.path.exists(proverb_path):
            print(f"[WARN] Proverbs video not found: {proverb_path}")
            return

        print(f"[INFO] Enqueuing Proverbs video: {proverb_path}")
        self._last_proverbs_play_minute = current_minute
        self.play_queue.clear()
        self.enqueue_file(proverb_path)

    # -------------------------- Clock + Hour change + Scheduler tick --------------------------

    def tick(self):
        self.update_clock()
        now = datetime.now()
        if self.voyage_mode_enabled:
            # Keep time bookkeeping current, but suppress hour videos, greetings,
            # Proverbs playback, and every scheduled action while Voyage is on.
            self.last_seen_hour = now.hour
            return True
        # New day? reset offsets / fired flags
        if now.date() != self._today_key:
            print("[INFO] New day")
            self._today_key = now.date()
            self._seed_today_offsets(force=True)
            if not self.proverbs_mode_enabled:
                self.enqueue_day_greeting(now)
            self.update_calendar()

        # Hour change trigger: enqueue instead of interrupt
        if now.hour != self.last_seen_hour:
            print("[INFO] Change of hour")
            self.last_seen_hour = now.hour
            if not self.proverbs_mode_enabled:
                self.enqueue_hour_video(now.hour)

        if self.proverbs_mode_enabled:
            self._play_proverbs_video_if_needed(now)
            return True

        # Check scheduled actions
        self._check_and_fire_scheduled(now)
        return True

    def update_clock(self):
        now = datetime.now()
        text = now.strftime("%A %d %B %Y\n%H:%M")
        # print(f"[DEBUG] Updating clock: {text}")
        self.clock_label.set_text(text)

    # -------------------------- Startup sequence --------------------------

    def enqueue_startup_sequence(self):
        base_dir_wave = "/home/tme520/Videos/LPS/c18"
        hello = os.path.join(
            base_dir_wave,
            f"c18 - wave hello {random.randint(1, 9)}.mp4",
        )
        base_dir_nice = "/home/tme520/Videos/LPS/c18"
        base_dir_month = "/home/tme520/Videos/LPS/c18"
        base_dir_announcements = "/home/tme520/Videos/LPS/lps-basepack/FR"
        locale = "FR" if self.selected_language == "French" else "EN"
        startup_enqueued = []
        if os.path.exists(hello):
            self.enqueue_file(hello)
            startup_enqueued.append(hello)
        # Optional “good {weekday}”
        try:
            now = datetime.now()
            wd = now.weekday()
            day_of_month = now.day
            print(f"[INFO] Day of the week: {wd}")
        except Exception:
            wd = 0
            day_of_month = 1

        # C18
        # daymsg = os.path.join(base_dir_nice, f"c18 - good {WEEKDAY_NAMES[wd]}.mp4")
        # C10
        daymsg = os.path.join("/home/tme520/Videos/LPS/c10/announcements/FR/", f"c10 - good {WEEKDAY_NAMES[wd]}.mp4")
        print(f'daymsg: {daymsg}')
        if os.path.exists(daymsg):
            self.enqueue_file(daymsg)
            startup_enqueued.append(daymsg)

        # Optional day-of-month announcement (does not replace weekday greeting)
        day_of_month_variant = random.randint(1, 2)
        """
        day_of_month_msg = os.path.join(
            base_dir_announcements,
            f"c18 - day {day_of_month}.mp4",
        )
        """
        day_of_month_msg = os.path.join(
            base_dir_announcements,
            f"day {day_of_month}.mp4",
        )
        print(f'day_of_month_msg: {day_of_month_msg}')
        if os.path.exists(day_of_month_msg):
            self.enqueue_file(day_of_month_msg)
            startup_enqueued.append(day_of_month_msg)

            month_name = calendar.month_name[now.month].lower()
            month_variant = random.randint(1, 5)
            month_msg = os.path.join(
                base_dir_month,
                f"c18 - {month_name} {month_variant}.mp4",
            )
            print(f'month_msg: {month_msg}')
            if os.path.exists(month_msg):
                self.enqueue_file(month_msg)
                startup_enqueued.append(month_msg)

        print(f"[Startup] Enqueued: {startup_enqueued}")

    def enqueue_day_greeting(self, now: Optional[datetime] = None):
        now = now or datetime.now()
        if self._last_day_greeting_date == now.date():
            return

        weekday_idx = now.weekday()
        base_dir_nice = "/home/tme520/Videos/LPS/c18"
        greeting_path = os.path.join(
            base_dir_nice, f"c18 - good {WEEKDAY_NAMES[weekday_idx]}.mp4"
        )

        if os.path.exists(greeting_path):
            print(f"[INFO] Enqueuing day greeting: {greeting_path}")
            self.enqueue_file(greeting_path)
        else:
            print(
                f"[WARN] Greeting video not found for {WEEKDAY_NAMES[weekday_idx]}: {greeting_path}"
            )

        self._last_day_greeting_date = now.date()

    # -------------------------- Schedule view --------------------------

    def _format_days(self, e):
        flags = [e.monday, e.tuesday, e.wednesday, e.thursday, e.friday, e.saturday, e.sunday]
        letters = ["M","T","W","T","F","S","S"]
        return "".join(l if f else "-" for l, f in zip(letters, flags))

    def build_schedule_view(self):
        self.schedule_store = Gtk.ListStore(str, str, str, str, str, str)
        self.schedule_view = Gtk.TreeView(model=self.schedule_store)
        self.schedule_view.set_name("schedule-view")
        self.schedule_view.set_headers_visible(True)
        self.schedule_view.set_enable_search(False)

        def add_col(title, col_id, align=0.0, width=None):
            renderer = Gtk.CellRendererText()
            renderer.set_property("xalign", align)
            renderer.set_property("font", "Sans 8")
            renderer.set_property("ypad", 0)
            column = Gtk.TreeViewColumn(title, renderer, text=col_id)
            if width:
                column.set_min_width(width)
                column.set_fixed_width(width)
                column.set_sizing(Gtk.TreeViewColumnSizing.FIXED)
            self.schedule_view.append_column(column)

        add_col("Days", 0, 0.5, 54)
        add_col("Time", 1, 0.5, 50)
        add_col("Rnd", 2, 0.5, 44)
        add_col("Dur", 3, 0.5, 42)
        add_col("Text", 4, 0.0, 235)
        add_col("Action", 5, 0.0, 120)

        self.schedule_scroller = Gtk.ScrolledWindow()
        self.schedule_scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self.schedule_scroller.add(self.schedule_view)
        self.schedule_scroller.set_size_request(700, 145)
        self.schedule_scroller.set_margin_start(6)
        self.schedule_scroller.set_margin_end(6)
        self.schedule_scroller.set_margin_bottom(6)
        self.schedule_scroller.set_margin_top(4)

        self.schedule_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.schedule_box.get_style_context().add_class("schedule-panel")
        self.schedule_box.pack_start(self.schedule_scroller, True, True, 0)

        self.schedule_box.set_halign(Gtk.Align.CENTER)
        self.schedule_box.set_valign(Gtk.Align.END)

        self.overlay.add_overlay(self.schedule_box)
        self.schedule_box.show_all()
        self.schedule_visible = True

    def toggle_schedule_visibility(self):
        self.schedule_visible = not getattr(self, "schedule_visible", True)
        if self.schedule_visible:
            if not self._playing:
                self.schedule_box.show_all()
            else:
                self.schedule_box.hide()
        else:
            self.schedule_box.hide()

    def build_calendar_view(self):
        self.calendar_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.calendar_box.get_style_context().add_class("calendar-panel")
        self.calendar_box.set_halign(Gtk.Align.START)
        self.calendar_box.set_valign(Gtk.Align.START)
        self.calendar_box.set_margin_start(16)
        self.calendar_box.set_margin_top(122)

        self.calendar_title = Gtk.Label()
        self.calendar_title.set_name("calendar-title")
        self.calendar_title.set_halign(Gtk.Align.CENTER)
        self.calendar_box.pack_start(self.calendar_title, False, False, 0)

        self.calendar_grid = Gtk.Grid()
        self.calendar_grid.set_column_spacing(5)
        self.calendar_grid.set_row_spacing(2)
        self.calendar_box.pack_start(self.calendar_grid, True, True, 0)

        self.overlay.add_overlay(self.calendar_box)
        self.calendar_box.show_all()
        self._calendar_day_labels: Dict[int, Gtk.Label] = {}
        self._calendar_month = None

    def update_calendar(self):
        now = datetime.now()
        month_key = (now.year, now.month)
        if getattr(self, "_calendar_month", None) == month_key:
            # Only update the highlight
            self._update_calendar_highlight(now.day)
            return

        self._calendar_month = month_key
        cal = calendar.Calendar(firstweekday=0)
        month_matrix = cal.monthdayscalendar(now.year, now.month)
        for child in list(self.calendar_grid.get_children()):
            self.calendar_grid.remove(child)
        self._calendar_day_labels.clear()

        self.calendar_title.set_text(f"{calendar.month_name[now.month]} {now.year}")

        weekday_names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        for col, day_name in enumerate(weekday_names):
            header = Gtk.Label(label=day_name)
            header.get_style_context().add_class("calendar-day-label")
            header.set_halign(Gtk.Align.CENTER)
            header.set_valign(Gtk.Align.CENTER)
            self.calendar_grid.attach(header, col, 0, 1, 1)

        for row, week in enumerate(month_matrix, start=1):
            for col, day in enumerate(week):
                label_text = "" if day == 0 else str(day)
                day_label = Gtk.Label(label=label_text)
                day_label.get_style_context().add_class("calendar-day-label")
                day_label.set_halign(Gtk.Align.CENTER)
                day_label.set_valign(Gtk.Align.CENTER)
                self.calendar_grid.attach(day_label, col, row, 1, 1)
                if day:
                    self._calendar_day_labels[day] = day_label

        self.calendar_box.show_all()
        self._update_calendar_highlight(now.day)

    def _update_calendar_highlight(self, current_day: int):
        for day, label in self._calendar_day_labels.items():
            ctx = label.get_style_context()
            if day == current_day:
                ctx.add_class("calendar-day-today")
            else:
                ctx.remove_class("calendar-day-today")

    def populate_schedule_view(self):
        if not hasattr(self, "schedule_store"):
            return
        self.schedule_store.clear()
        for e in self.schedule:
            days = self._format_days(e)
            time_str = f"{e.hour:02d}:{e.minute:02d}"
            rand_str = f"{e.random:02d}m"
            dur_str = f"{e.duration:d}"
            text = e.text or ""
            action = e.action or ""
            self.schedule_store.append([days, time_str, rand_str, dur_str, text, action])
            print(f"[INFO] Added {days} | {time_str} | {rand_str} | {dur_str} | {text} | {action} to the schedule")

    def find_next_event_index(self):
        # print("[DEBUG] Looking for next event")
        if not self.schedule:
            return (None, None)
        now = datetime.now()
        today_idx = now.weekday()  # Monday=0
        # print(f"[DEBUG] now: {now}")
        # print(f"[DEBUG] today_idx: {today_idx}")
        candidates = []
        for day_offset in range(0, 7):
            day_idx = (today_idx + day_offset) % 7
            for idx, e in enumerate(self.schedule):
                flags = [e.monday, e.tuesday, e.wednesday, e.thursday, e.friday, e.saturday, e.sunday]
                if not flags[day_idx]:
                    continue
                target_date = (now + timedelta(days=day_offset)).date()
                cand_dt = datetime(target_date.year, target_date.month, target_date.day, e.hour, e.minute)
                if cand_dt >= now:
                    # print(f"[INFO] Found: {cand_dt} {idx}")
                    candidates.append((cand_dt, idx))
        if not candidates:
            print("[DEBUG] None found")
            return (None, None)
        cand_dt, idx = min(candidates, key=lambda t: t[0])
        print(f"[INFO] Next event: {cand_dt} ({idx})")
        return (idx, cand_dt)

    def highlight_next_upcoming(self):
        if not hasattr(self, "schedule_view") or not hasattr(self, "schedule_store"):
            return
        idx, _ = self.find_next_event_index()
        if idx is None:
            return
        selection = self.schedule_view.get_selection()
        selection.unselect_all()
        path = Gtk.TreePath.new_from_string(str(idx))
        selection.select_path(path)
        self.schedule_view.set_cursor(path, None, False)
        self.schedule_view.scroll_to_cell(path, None, True, 0.5, 0.0)

    def _periodic_highlight(self):
        try:
            self.highlight_next_upcoming()
        finally:
            return True

    # -------------------------- Daily offsets + scheduler --------------------------

    def _seed_today_offsets(self, force: bool = False):
        if force:
            self._today_offsets.clear()
            self._today_fired.clear()
        # Create a stable random delay for each entry for the day
        for idx, e in enumerate(self.schedule):
            if idx not in self._today_offsets:
                rnd = max(0, int(e.random or 0))
                self._today_offsets[idx] = random.randint(0, rnd) if rnd > 0 else 0
            self._today_fired[idx] = False

    def _check_and_fire_scheduled(self, now: datetime):
        wd = now.weekday()
        for idx, e in enumerate(self.schedule):
            # print(f"[DEBUG] Parsing event {e} for {idx}")
            # Check weekday flag for *today*
            flags = [e.monday, e.tuesday, e.wednesday, e.thursday, e.friday, e.saturday, e.sunday]
            if not flags[wd]:
                continue
            if self._today_fired.get(idx):
                continue
            # compute scheduled time + random offset (minutes)
            offset_min = self._today_offsets.get(idx, 0)
            fire_dt = now.replace(hour=e.hour, minute=e.minute, second=0, microsecond=0) + timedelta(minutes=offset_min)
            # If schedule time already passed before we started the app today, still run it when we catch up
            now_no_ms = now.replace(microsecond=0)
            # print(f"[DEBUG] now: {now_no_ms} ({now_no_ms.strftime('%Y-%m-%d %H:%M:%S')})")
            # print(f"[DEBUG] fire_dt: {fire_dt}")
            
            if now_no_ms == fire_dt:
                print(f"[DEBUG] {now_no_ms} == {fire_dt}")
                self._today_fired[idx] = True
                if self._is_journey_running():
                    label = e.action or e.text or f"schedule entry {idx}"
                    print(f"[Action] Ignoring {label} because a journey is running")
                    continue
                if e.text:
                    print(f"[INFO] Showing toast message {e.text}")
                    self.show_toast(e.text)
                if e.action:
                    print(f"[INFO] Running action {e.action}")
                    self.run_action(e.action)

    # -------------------------- Action runner --------------------------

    def run_action(self, action_name: str):
        if self.voyage_mode_enabled:
            print(f"[Action] Ignoring {action_name} because Voyage mode is enabled")
            return
        if self.proverbs_mode_enabled:
            print(f"[Action] Ignoring {action_name} because Bible Proverbs mode is enabled")
            return
        steps = self.actions_script.get(action_name)
        if not steps:
            print(f"[Action] Unknown or empty action: {action_name}")
            return
        if action_name == "ACT_A_KEY_ACTION_BIBLE" or action_name == "ACT_BIBLE_STUDY":
            self._bible_number_value = random.randint(1, 150)
            self._bible_number_overlay_armed = True
            print(f"[Action] Bible number selected: {self._bible_number_value}")
        if self._action_running:
            print(f"[Action] Already running {self._current_action_name}; queuing additional steps alongside.")
        self._action_running = True
        self._current_action_name = action_name
        self._step_chain_seq += 1
        chain_id = self._step_chain_seq
        self._current_step_chain_id = chain_id
        print(f"[Action] Starting {action_name}")
        self._run_steps_chain(list(steps), 0, chain_id)

    def _step_chain_is_cancelled(self, chain_id: int) -> bool:
        return chain_id in self._cancelled_step_chain_ids

    def _run_steps_chain(self, steps: List[Dict[str, str]], idx: int, chain_id: int):
        if self._step_chain_is_cancelled(chain_id):
            print(f"[Action] Dropping cancelled step chain {chain_id}")
            return
        if self.voyage_mode_enabled:
            if chain_id == self._current_step_chain_id:
                self._action_running = False
                self._current_action_name = None
                self._current_step_chain_id = None
            return
        # If finished
        if idx >= len(steps):
            if chain_id == self._current_step_chain_id:
                print(f"[Action] Finished {self._current_action_name}")
                self._action_running = False
                self._current_action_name = None
                self._current_step_chain_id = None
            # Do not force stop_to_clock here; playback queue may still run.
            return

        step = steps[idx]
        if not isinstance(step, dict) or len(step) != 1:
            print(f"[Action] Malformed step ignored: {step!r}")
            GLib.idle_add(self._run_steps_chain, steps, idx + 1, chain_id)
            return

        (op, val), = step.items()
        op_u = op.strip().upper()

        if op_u == "SLIDESHOW":
            if not isinstance(val, list) or len(val) != 2:
                print(
                    "[Action] Slideshow expects [seconds, PNG pattern]; "
                    f"got {val!r}"
                )
            else:
                self.start_slideshow(val[0], str(val[1]))
            GLib.idle_add(self._run_steps_chain, steps, idx + 1, chain_id)
            return

        if op_u == "PLAY":
            self.enqueue_file(str(val))
            GLib.idle_add(self._run_steps_chain, steps, idx + 1, chain_id)
            return

        if op_u == "PLAY-RANDOM":
            path = expand_play_random(str(val))
            self.enqueue_file(path)
            GLib.idle_add(self._run_steps_chain, steps, idx + 1, chain_id)
            return

        if op_u == "WAIT":
            m = re.search(r"(\d+)", str(val).lower())
            minutes = int(m.group(1)) if m else 0
            seconds = minutes * 60
            print(f"[Action] Waiting {minutes} minute(s)")
            self._cancel_step_timer()
            self._step_timer_source = GLib.timeout_add_seconds(
                seconds, self._after_wait_continue, steps, idx + 1, chain_id
            )
            return

        if op_u == "TOAST-MESSAGE":
            self.show_toast(str(val))
            GLib.idle_add(self._run_steps_chain, steps, idx + 1, chain_id)
            return

        # Unknown op -> skip
        print(f"[Action] Unknown op '{op}'; skipping.")
        GLib.idle_add(self._run_steps_chain, steps, idx + 1, chain_id)

    def _after_wait_continue(self, steps, next_idx, chain_id):
        self._step_timer_source = None
        if self._step_chain_is_cancelled(chain_id):
            print(f"[Action] Dropping cancelled wait continuation {chain_id}")
            return False
        self._run_steps_chain(steps, next_idx, chain_id)
        return False

    def _cancel_step_timer(self):
        if self._step_timer_source:
            GLib.source_remove(self._step_timer_source)
            self._step_timer_source = None

    # -------------------------- Quit / destroy --------------------------

    def on_destroy(self, *_):
        self.quit_cleanly()

    def quit_cleanly(self):
        self._stop_slideshow()
        try: self.pipe.set_state(Gst.State.NULL)
        except Exception: pass
        Gtk.main_quit()

# -------------------------- App bootstrap --------------------------

if __name__ == "__main__":
    player = FullscreenPlayer()
    player.show_all()
    Gtk.main()

#!/usr/bin/env python3
"""Always-on-top subtitle overlay that follows the YouTube tab you're watching.

The "Live Subtitles Bridge" browser extension (folder `extension/`) tells this app which
YouTube video is open in Chrome, Edge or Firefox and whether it's playing. The app grabs that
video's audio, runs it through Soniox (or offline Whisper), and shows Japanese with
furigana/romaji and English in a small window that floats above everything.

    python overlay.py               (Soniox, asks for the key the first time)
    python overlay.py --engine whisper

Right-click the subtitles for options. Drag them to move. Scroll to resize the text,
Ctrl+scroll to change the width.
"""

import argparse
import json
import os
import queue
import shutil
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from live_subs import CACHE, log, resolve_stream, soniox_key, start_ffmpeg
from readings import annotate

IS_WIN = sys.platform == "win32"
SETTINGS = CACHE / "overlay.json"
# ponytail: measured ~0.4 s for ffmpeg to open a video and seek; we start that far ahead of the tab.
# Fixed guess: the "Show earlier/later" menu fine-tunes the rest.
FFMPEG_STARTUP = 0.4
DEFAULTS = {"x": None, "bottom": None, "width": 960, "size": 26, "ja": True, "furigana": True,
            "romaji": False, "en": True, "auto_sync": True, "offset": 0.0, "transparent": False,
            "opacity": 0.82}
COLORS = {"ja": "#ffe9a8", "furi": "#ffffff", "rom": "#b9d7ff", "en": "#ffffff", "status": "#a0a0a8",
          "bg": "#101012", "key": "#010203"}


def load_settings():
    try:
        return {**DEFAULTS, **json.loads(SETTINGS.read_text(encoding="utf-8"))}
    except Exception:
        return dict(DEFAULTS)


def save_settings(s):
    try:
        CACHE.mkdir(parents=True, exist_ok=True)
        SETTINGS.write_text(json.dumps(s, indent=1), encoding="utf-8")
    except Exception:
        pass


# ---------------------------------------------------------------- tab state from the extension

class Tab:
    def __init__(self):
        self.lock = threading.Lock()
        self.state = None
        self.received = 0.0
        self.status = "waiting for a YouTube video"

    def update(self, s):
        with self.lock:
            self.state, self.received = s, time.time()

    def get(self):
        with self.lock:
            if not self.state or time.time() - self.received > 6:
                return None  # browser closed or extension gone quiet
            return {**self.state, "age": time.time() - self.received}


def start_bridge(tab, port):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, obj):
            body = json.dumps(obj).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if self.path != "/tab":
                self.send_error(404)
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
                tab.update(json.loads(self.rfile.read(n) or b"{}"))
            except Exception:
                self.send_error(400)
                return
            self._json({"ok": True, "status": tab.status})

        def do_GET(self):
            self._json({"status": tab.status, "tab": tab.get()})

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


# ---------------------------------------------------------------- audio pipeline that follows the tab

class Follower:
    """Keeps one audio->subtitles pipeline running for the video the tab is playing.

    Live streams: runs from the live edge while the tab plays; stops if paused for a while.
    Normal videos: starts at the tab's position, stops on pause, restarts on seek.
    """

    def __init__(self, args, key, tab, on_line, on_reset):
        self.args, self.key, self.tab = args, key, tab
        self.on_line, self.on_reset = on_line, on_reset
        self.gen = 0
        self.pipe = None          # dict(stop, proc, thread, video, start_pos, start_wall)
        self.streams = {}         # video id -> resolved stream info (or Exception)
        self.resolving = set()
        self.paused_since = None
        self.live = None
        self.title = ""
        if args.engine == "soniox":
            import engine_soniox as engine
            args.soniox_url = args.soniox_url or engine.DEFAULT_URL
        else:
            import engine_whisper as engine
        self.engine = engine

    def set_status(self, text):
        if text != self.tab.status:
            log(text)
        self.tab.status = text

    # -- stream lookup (yt-dlp can take a few seconds, so it runs in the background)
    def _resolve(self, vid, url):
        try:
            if self.args.test_source:
                info = (self.args.test_source, "", False, f"test: {vid}", vid)
            else:
                info = resolve_stream(url)
        except Exception as e:
            log(f"Couldn't open {url}: {e}")
            info = e
        self.streams[vid] = info
        self.resolving.discard(vid)

    def _start(self, vid, pos):
        src, headers, live, title, _ = self.streams[vid]
        self.gen += 1
        gen = self.gen
        self.on_reset(gen)
        stop = threading.Event()
        pos = 0.0 if live else max(0.0, pos)
        proc = start_ffmpeg(src, headers, live=live, realtime=not live, start=pos)
        log(f"Following {'LIVE ' if live else ''}{title}" + ("" if live else f" from {pos:.1f}s"))

        def emit(line_id, ja, en, final, stream_time, delay, first_seen, **_):
            if gen == self.gen:
                self.on_line(gen, line_id, ja, en, final, first_seen)

        def status(text):
            if gen == self.gen:
                self.set_status(text if text != "listening" else f"listening: {title}")

        def work():
            try:
                if self.args.engine == "soniox":
                    self.engine.run(self.args, self.key, proc.stdout, emit, status, log, stop)
                else:
                    self.engine.run(self.args, proc.stdout, emit, status, log, stop, CACHE)
            except Exception as e:
                log(f"Engine stopped: {e}")
                status(f"error: {e}")
            finally:
                proc.kill()

        th = threading.Thread(target=work, daemon=True)
        th.start()
        self.pipe = {"stop": stop, "proc": proc, "thread": th, "video": vid,
                     "start_pos": pos - (0 if live else FFMPEG_STARTUP), "start_wall": time.time()}

    def _stop(self, clear=True):
        if self.pipe:
            self.pipe["stop"].set()
            self.pipe["proc"].kill()
            self.pipe = None
            self.gen += 1
            if clear:
                self.on_reset(self.gen)

    def tick(self):
        s = self.tab.get()
        vid = s.get("videoId") if s else None
        if not vid:
            self._stop()
            self.live = None
            self.set_status("waiting for the browser extension" if s is None else "no YouTube video open")
            return
        if self.pipe and self.pipe["video"] != vid:
            self._stop()
        info = self.streams.get(vid)
        if info is None:
            if vid not in self.resolving:
                self.resolving.add(vid)
                self.set_status("finding the stream…")
                threading.Thread(target=self._resolve, args=(vid, s.get("url")), daemon=True).start()
            return
        if isinstance(info, Exception):
            self.set_status("error: couldn't open this video (try: pip install -U yt-dlp)")
            return
        self.live, self.title = info[2], info[3]
        paused = bool(s.get("paused") or s.get("ad"))
        pos = float(s.get("currentTime") or 0)
        if not s.get("paused"):
            pos += s["age"]  # the tab reports once a second: where it is now, not when it reported

        if paused:
            self.paused_since = self.paused_since or time.time()
            # Normal videos: stop right away (we restart from the new spot on play).
            # Live: keep going briefly, then stop so a paused stream doesn't cost Soniox minutes.
            if self.pipe and (not self.live or time.time() - self.paused_since > 20):
                self._stop(clear=False)
            self.set_status("ad playing" if s.get("ad") else "paused")
            return
        self.paused_since = None

        if self.pipe and not self.live:
            expected = self.pipe["start_pos"] + (time.time() - self.pipe["start_wall"])
            rate = float(s.get("rate") or 1)
            if abs(expected - pos) > 3 or rate != 1:
                log(f"Tab jumped to {pos:.1f}s, restarting")
                self._stop()
        if not self.pipe:
            if not self.live and float(s.get("rate") or 1) != 1:
                self.set_status("subtitles need normal playback speed")
                return
            self._start(vid, pos + FFMPEG_STARTUP)

    def behind_edge(self):
        s = self.tab.get()
        return float(s.get("behindEdge") or 0) if (s and self.live) else 0.0

    def shutdown(self):
        self._stop(clear=False)


# ---------------------------------------------------------------- the window

class Overlay:
    def __init__(self, root, settings):
        self.root, self.s = root, settings
        self.lines = OrderedDict()
        self.gen = 0
        self.lock = threading.Lock()
        self.follower = None
        self.locked = False
        self.hidden = False
        self.calls = queue.Queue()

        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.configure(bg=COLORS["bg"])
        self.canvas = tk.Canvas(root, highlightthickness=0, bd=0, bg=COLORS["bg"], cursor="fleur")
        self.canvas.pack(fill="both", expand=True)
        self._fonts()
        self._apply_background()

        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        if self.s["x"] is None or self.s["x"] > sw - 100 or self.s["bottom"] is None or self.s["bottom"] > sh + 50:
            self.s["width"] = min(self.s["width"], sw - 40)
            self.s["x"] = (sw - self.s["width"]) // 2
            self.s["bottom"] = sh - 90
        self.height = 80
        self._place()

        c = self.canvas
        c.bind("<ButtonPress-1>", self._drag_start)
        c.bind("<B1-Motion>", self._drag)
        c.bind("<ButtonRelease-1>", lambda e: save_settings(self.s))
        c.bind("<Button-3>", self._menu)
        c.bind("<MouseWheel>", self._wheel)
        c.bind("<Button-4>", lambda e: self._wheel(e, 1))
        c.bind("<Button-5>", lambda e: self._wheel(e, -1))
        for k, fn in {"j": lambda: self._toggle("ja"), "f": lambda: self._toggle("furigana"),
                      "r": lambda: self._toggle("romaji"), "e": lambda: self._toggle("en"),
                      "plus": lambda: self._size(2), "equal": lambda: self._size(2),
                      "minus": lambda: self._size(-2), "bracketright": lambda: self._offset(0.5),
                      "bracketleft": lambda: self._offset(-0.5), "Escape": self.quit}.items():
            root.bind(f"<KeyPress-{k}>", lambda e, fn=fn: fn())

        if IS_WIN:
            threading.Thread(target=self._win_hotkeys, daemon=True).start()
        root.after(150, self._loop)
        root.after(2000, self._keep_on_top)

    # -- fonts and window look
    def _fonts(self):
        fams = set(tkfont.families(self.root))
        jp = next((f for f in ["Yu Gothic UI", "Meiryo UI", "Meiryo", "Hiragino Sans", "Noto Sans CJK JP",
                               "Noto Sans JP", "WenQuanYi Zen Hei", "MS Gothic"] if f in fams), "TkDefaultFont")
        en = next((f for f in ["Segoe UI", "Helvetica Neue", "Inter", "DejaVu Sans"] if f in fams), jp)
        n = int(self.s["size"])
        self.f_ja = tkfont.Font(family=jp, size=-int(n * 0.95))
        self.f_furi = tkfont.Font(family=jp, size=-max(9, int(n * 0.45)))
        self.f_rom = tkfont.Font(family=en, size=-max(10, int(n * 0.6)))
        self.f_en = tkfont.Font(family=en, size=-n, weight="bold")
        self.f_status = tkfont.Font(family=en, size=-max(11, int(n * 0.5)))

    def _apply_background(self):
        bg = COLORS["key"] if self.s["transparent"] else COLORS["bg"]
        self.root.configure(bg=bg)
        self.canvas.configure(bg=bg)
        if self.s["transparent"] and IS_WIN:
            self.root.attributes("-transparentcolor", COLORS["key"])
            self.root.attributes("-alpha", 1.0)
        else:
            if IS_WIN:
                self.root.attributes("-transparentcolor", "")
            try:
                self.root.attributes("-alpha", float(self.s["opacity"]))
            except tk.TclError:
                pass

    def _place(self):
        w, h = int(self.s["width"]), int(self.height)
        self.root.geometry(f"{w}x{h}+{int(self.s['x'])}+{int(self.s['bottom']) - h}")

    def _keep_on_top(self):
        if not self.hidden:
            self.root.attributes("-topmost", True)
            self.root.lift()
        self.root.after(2000, self._keep_on_top)

    # -- data in (called from engine threads)
    def reset(self, gen):
        with self.lock:
            self.gen = gen
            self.lines.clear()

    def line(self, gen, line_id, ja, en, final, first_seen):
        parts, romaji = annotate(ja)
        with self.lock:
            if gen != self.gen:
                return
            prev = self.lines.get(line_id)
            self.lines[line_id] = {"ja": ja, "en": en, "parts": parts, "romaji": romaji, "final": final,
                                   "first_seen": first_seen or time.time(), "updated": time.time(),
                                   "shown_at": prev["shown_at"] if prev else None}
            while len(self.lines) > 20:
                self.lines.popitem(last=False)

    # -- main loop
    def hold(self):
        auto = 0.0
        if self.s["auto_sync"] and self.follower:
            # The tab plays a few seconds behind the live edge; our audio comes from the edge.
            auto = max(0.0, self.follower.behind_edge() - 1.0)
        return max(0.0, auto + float(self.s["offset"]))

    def _loop(self):
        while not self.calls.empty():
            self.calls.get()()
        if self.follower:
            try:
                self.follower.tick()
            except Exception as e:
                log(f"follow error: {e}")
        self._draw()
        self.root.after(150, self._loop)

    def _visible(self):
        if self.follower and self.follower.paused_since:
            return []  # live audio keeps running briefly through a pause; don't show what you aren't hearing
        now, hold = time.time(), self.hold()
        with self.lock:
            ready = [l for l in self.lines.values() if l["first_seen"] + hold <= now and (l["ja"] or l["en"])]
        shown = ready[-2:]
        if shown:
            newest = shown[-1]
            if newest["final"] and now - (newest["updated"] + hold) > 8:
                return []
        return shown

    # -- drawing
    def _units(self, parts):
        """Japanese as drawable units: one per ruby word, one per kana/kanji, one per Latin word."""
        units = []
        for text, reading in parts:
            if reading and self.s["furigana"]:
                units.append((text, reading))
                continue
            buf = ""
            for ch in text:
                if ch.isascii() and not ch.isspace():
                    buf += ch
                    continue
                if buf:
                    units.append((buf, ""))
                    buf = ""
                units.append((ch, ""))
            if buf:
                units.append((buf, ""))
        return units

    def _text(self, x, y, text, font, color, anchor="n"):
        if self.s["transparent"]:
            for dx, dy in ((-2, 0), (2, 0), (0, -2), (0, 2), (-1, -1), (1, 1), (-1, 1), (1, -1)):
                self.canvas.create_text(x + dx, y + dy, text=text, font=font, fill="#000000", anchor=anchor)
        self.canvas.create_text(x, y, text=text, font=font, fill=color, anchor=anchor)

    def _wrap_words(self, text, font, width):
        rows, cur = [], ""
        for w in text.split():
            t = f"{cur} {w}" if cur else w
            if font.measure(t) <= width or not cur:
                cur = t
            else:
                rows.append(cur)
                cur = w
        return rows + ([cur] if cur else [])

    def _draw_line(self, l, y, width, dim):
        cx = width / 2
        maxw = width - 32
        pad_furi = self.f_furi.metrics("linespace") if self.s["furigana"] else 0
        fade = (lambda c: _mix(c, COLORS["bg"], 0.45)) if dim else (lambda c: c)
        if self.s["ja"] and l["ja"]:
            units = self._units(l["parts"] or [[l["ja"], ""]])
            rows, row, roww = [], [], 0
            for t, r in units:
                w = max(self.f_ja.measure(t), self.f_furi.measure(r) if r else 0)
                if row and roww + w > maxw:
                    rows.append((row, roww))
                    row, roww = [], 0
                row.append((t, r, w))
                roww += w
            if row:
                rows.append((row, roww))
            for row, roww in rows:
                x = cx - roww / 2
                base_y = y + pad_furi
                for t, r, w in row:
                    if r:
                        self._text(x + w / 2, y, r, self.f_furi, fade(COLORS["furi"]))
                    self._text(x + w / 2, base_y, t, self.f_ja, fade(COLORS["ja"]))
                    x += w
                y = base_y + self.f_ja.metrics("linespace")
            if self.s["romaji"] and l["romaji"]:
                for r in self._wrap_words(l["romaji"], self.f_rom, maxw):
                    self._text(cx, y, r, self.f_rom, fade(COLORS["rom"]))
                    y += self.f_rom.metrics("linespace")
        if self.s["en"]:
            text = l["en"] or "…"
            for r in self._wrap_words(text, self.f_en, maxw):
                self._text(cx, y, r, self.f_en, fade(COLORS["en"]))
                y += self.f_en.metrics("linespace")
        return y

    def _draw(self):
        c = self.canvas
        c.delete("all")
        width = int(self.s["width"])
        y = 8
        lines = self._visible() if not self.hidden else []
        if lines:
            for i, l in enumerate(lines):
                y = self._draw_line(l, y, width, dim=(i < len(lines) - 1)) + 8
        else:
            status = self.follower.tab.status if self.follower else ""
            hint = "right-click for options" if not self.locked else "Ctrl+Alt+L to unlock"
            self._text(width / 2, y, f"Live Subtitles · {status}", self.f_status, COLORS["status"])
            y += self.f_status.metrics("linespace")
            self._text(width / 2, y, hint, self.f_status, _mix(COLORS["status"], COLORS["bg"], 0.4))
            y += self.f_status.metrics("linespace") + 8
        h = max(30, int(y))
        if h != self.height:
            self.height = h
            self._place()

    # -- interaction
    def _drag_start(self, e):
        self._dx, self._dy = e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y()

    def _drag(self, e):
        x, top = e.x_root - self._dx, e.y_root - self._dy
        self.s["x"], self.s["bottom"] = x, top + self.height
        self._place()

    def _wheel(self, e, direction=None):
        d = direction if direction is not None else (1 if e.delta > 0 else -1)
        if e.state & 0x0004:  # Ctrl: width
            self.s["width"] = max(300, min(self.root.winfo_screenwidth(), int(self.s["width"]) + 60 * d))
            self._place()
        else:
            self._size(2 * d)
        save_settings(self.s)

    def _size(self, d):
        self.s["size"] = max(12, min(64, int(self.s["size"]) + d))
        self._fonts()
        save_settings(self.s)

    def _toggle(self, key):
        self.s[key] = not self.s[key]
        if key == "transparent":
            self._apply_background()
        save_settings(self.s)

    def _offset(self, d):
        self.s["offset"] = round(float(self.s["offset"]) + d, 1)
        save_settings(self.s)

    def _menu(self, e):
        m = tk.Menu(self.root, tearoff=0)
        self._vars = {}
        for key, label in [("ja", "日本語"), ("furigana", "Furigana"), ("romaji", "Romaji"), ("en", "English")]:
            v = self._vars[key] = tk.BooleanVar(value=self.s[key])
            m.add_checkbutton(label=label, variable=v, command=lambda k=key: self._toggle(k))
        m.add_separator()
        m.add_command(label="Bigger text  (scroll up)", command=lambda: self._size(2))
        m.add_command(label="Smaller text  (scroll down)", command=lambda: self._size(-2))
        m.add_separator()
        v = self._vars["auto_sync"] = tk.BooleanVar(value=self.s["auto_sync"])
        m.add_checkbutton(label="Auto-sync with live player", variable=v, command=lambda: self._toggle("auto_sync"))
        m.add_command(label=f"Show later  (+0.5s, now {self.s['offset']:+.1f}s)", command=lambda: self._offset(0.5))
        m.add_command(label="Show earlier  (−0.5s)", command=lambda: self._offset(-0.5))
        m.add_separator()
        v = self._vars["transparent"] = tk.BooleanVar(value=self.s["transparent"])
        m.add_checkbutton(label="See-through background", variable=v, command=lambda: self._toggle("transparent"))
        if IS_WIN:
            m.add_command(label="Lock (clicks pass through, Ctrl+Alt+L to unlock)", command=self.toggle_lock)
        m.add_command(label="Hide  (Ctrl+Alt+H to show)" if IS_WIN else "Hide for 10 s", command=self.toggle_hidden)
        m.add_separator()
        m.add_command(label="Quit", command=self.quit)
        m.tk_popup(e.x_root, e.y_root)

    def toggle_hidden(self):
        self.hidden = not self.hidden
        if self.hidden:
            self.root.withdraw()
            if not IS_WIN:
                self.root.after(10000, self.toggle_hidden)
        else:
            self.root.deiconify()
            self.root.attributes("-topmost", True)

    def toggle_lock(self):
        """Windows only: let mouse clicks go through the overlay to the video underneath."""
        import ctypes
        user32 = ctypes.windll.user32
        hwnd = user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
        GWL_EXSTYLE, WS_EX_LAYERED, WS_EX_TRANSPARENT = -20, 0x80000, 0x20
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        self.locked = not self.locked
        style = (style | WS_EX_LAYERED | WS_EX_TRANSPARENT) if self.locked else (style & ~WS_EX_TRANSPARENT)
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
        self.canvas.configure(cursor="arrow" if self.locked else "fleur")

    def _win_hotkeys(self):
        """Global shortcuts that work even when the overlay is locked: Ctrl+Alt+L, Ctrl+Alt+H."""
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        MOD = 0x0002 | 0x0001 | 0x4000  # Ctrl + Alt + no-repeat
        keys = {1: (ord("L"), self.toggle_lock), 2: (ord("H"), self.toggle_hidden)}
        for i, (vk, _) in keys.items():
            if not user32.RegisterHotKey(None, i, MOD, vk):
                log(f"Shortcut Ctrl+Alt+{chr(vk)} is taken by another app")
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
            if msg.message == 0x0312 and msg.wParam in keys:  # WM_HOTKEY
                self.calls.put(keys[msg.wParam][1])

    def quit(self):
        save_settings(self.s)
        if self.follower:
            self.follower.shutdown()
        self.root.destroy()


def _mix(a, b, t):
    pa = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    pb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(pa, pb))


def main():
    p = argparse.ArgumentParser(description="Always-on-top subtitles for the YouTube tab you're watching")
    p.add_argument("--engine", choices=["soniox", "whisper"], default="soniox")
    p.add_argument("--source", default="ja")
    p.add_argument("--target", default="en")
    p.add_argument("--port", type=int, default=8766, help="port the browser extension talks to")
    p.add_argument("--soniox-key")
    p.add_argument("--soniox-model", default="stt-rt-v6")
    p.add_argument("--soniox-url", default=None, help=argparse.SUPPRESS)
    p.add_argument("--model", default="small", choices=["tiny", "base", "small", "medium"])
    p.add_argument("--english-only", action="store_true")
    p.add_argument("--threads", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    p.add_argument("--max-segment", type=float, default=8.0)
    p.add_argument("--min-silence", type=float, default=0.35)
    p.add_argument("--test-source", help=argparse.SUPPRESS)  # play this file for any video (testing)
    args = p.parse_args()

    if not shutil.which("ffmpeg"):
        sys.exit("ffmpeg is not installed or not on PATH. See README.md.")
    key = None
    if args.engine == "soniox":
        key = soniox_key(args)
        if not key:
            args.engine = "whisper"

    if IS_WIN:
        try:  # sharp text on high-DPI screens
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass

    tab = Tab()
    try:
        start_bridge(tab, args.port)
    except OSError:
        sys.exit(f"Port {args.port} is busy. Is the overlay already running?")
    log(f"Waiting for the browser extension on http://127.0.0.1:{args.port}")

    root = tk.Tk()
    root.title("Live Subtitles")
    ov = Overlay(root, load_settings())
    ov.follower = Follower(args, key, tab, ov.line, ov.reset)
    try:
        root.mainloop()
    except KeyboardInterrupt:
        ov.quit()


if __name__ == "__main__":
    main()

"""Native subtitle overlay for the desktop app (PySide6).

A frameless window that stays on top of everything and is see-through wherever there is no
subtitle: Qt paints it with per-pixel transparency, and Windows lets clicks fall through the fully
transparent parts. Lock it (Ctrl+Alt+L) and every click goes through to the program underneath.

The overlay gets its lines from the app's Hub in the same Python process (no web page in
between) and times them with the same clock as the page: against the player for videos, behind
the live edge for live streams, and as soon as they're ready for a program's sound.

When the subtitles come from one program ("Listen to an app"), the overlay sits on that program's
window: it follows it when it moves and hides while it's minimized (Windows).
"""

import ctypes
import sys
import threading
import time
from collections import OrderedDict

from PySide6.QtCore import QObject, QPointF, QRectF, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import (QAction, QActionGroup, QColor, QFont, QFontDatabase, QFontMetricsF, QGuiApplication,
                           QPainter, QPainterPath, QPen)
from PySide6.QtWidgets import QMenu, QWidget

IS_WIN = sys.platform == "win32"

COLORS = {"ja": "#ffe9a8", "furi": "#ffffff", "rom": "#b9d7ff", "en": "#ffffff", "status": "#c8c8d0"}
BOX_ALPHA = 0.72                      # the page's --sub-bg
# The page's toggles (localStorage "yls.prefs"); the overlay mirrors them both ways.
SHARED_DEFAULTS = {"showJa": True, "showFuri": True, "showRom": False, "showEn": True, "showPrev": True, "nudge": 0.0}
# The overlay's own look and place (QSettings: the registry on Windows).
DEFAULTS = {"size": 28, "width": 1000, "style": "box", "x": None, "bottom": None, "stick": True,
            "anchor_dx": 0.0, "anchor_dy": None}

STATUS = [("starting", "Starting…"), ("waiting", "Ready"), ("finding", "Finding stream…"), ("listening", "Listening"),
          ("reconnecting", "Reconnecting…"), ("stream ended", "Ended"), ("stopped", "Stopped"),
          ("page closed", "Stopped"), ("error", "Error")]


def status_label(text):
    return next((label for prefix, label in STATUS if text.startswith(prefix)), text)


# ---------------------------------------------------------------- lines and their timing

class Timeline:
    """The latest version of each line, plus the clock that says which ones are due (same rules as the page)."""

    def __init__(self):
        self.lines = OrderedDict()
        self.clock = {"mode": "free"}
        self.status = "starting"
        self.meta = None

    def handle(self, ev):
        kind = ev.get("type")
        if kind == "line":
            self.lines[ev["id"]] = {**ev, "updated": time.time()}
            while len(self.lines) > 200:
                self.lines.popitem(last=False)
        elif kind == "clock":
            self.clock = ev
        elif kind == "status":
            self.status = ev.get("text", "")
        elif kind == "meta":
            self.meta = ev
        elif kind == "reset":
            self.lines.clear()
            self.clock = {"mode": "free"}
            self.meta = None

    def position(self, nudge):
        c = self.clock
        if c.get("mode", "free") == "free":
            return None
        elapsed = (time.time() - c["now"]) * c.get("rate", 1.0) if c.get("playing") else 0.0
        return c["pos"] + elapsed - nudge

    def visible(self, show_prev, nudge):
        pos = self.position(nudge)
        timed = pos is not None
        video = self.clock.get("mode") == "video"

        def due(l):
            return not timed or l.get("t") is None or (l["t"] <= pos and (not video or l.get("seg") == self.clock.get("seg")))

        ready = [l for l in self.lines.values() if (l.get("ja") or l.get("en")) and due(l)]
        if timed:
            ready.sort(key=lambda l: (l.get("t") or 0, l["id"]))
        shown = ready[-2:] if show_prev else ready[-1:]
        if shown:  # lines fade out after a while with nothing new
            newest = shown[-1]
            if newest.get("final"):
                if timed and newest.get("t_end") is not None:
                    if pos - newest["t_end"] > 6:
                        return []
                elif time.time() - newest["updated"] > 8:
                    return []
        return shown


class Feed(QObject):
    """Hub events, delivered on the Qt thread."""
    event = Signal(object)

    def __init__(self, hub):
        super().__init__()
        self.hub = hub
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        q = self.hub.subscribe()
        while True:
            self.event.emit(q.get())


# ---------------------------------------------------------------- Windows helpers

class Hotkeys(QObject):
    """Global shortcuts that work even when the overlay ignores the mouse: Ctrl+Alt+L, Ctrl+Alt+H."""
    pressed = Signal(str)

    def __init__(self):
        super().__init__()
        if IS_WIN:
            threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        mods = 0x0002 | 0x0001 | 0x4000  # Ctrl + Alt + no auto-repeat
        keys = {1: "L", 2: "H"}
        for i, k in keys.items():
            if not user32.RegisterHotKey(None, i, mods, ord(k)):
                print(f"Shortcut Ctrl+Alt+{k} is taken by another app", file=sys.stderr, flush=True)
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == 0x0312 and msg.wParam in keys:  # WM_HOTKEY
                self.pressed.emit(keys[msg.wParam])


def _window_of(pid):
    """The program's frontmost big window: (hwnd, minimized) or None. Windows only."""
    import psutil
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    try:
        pids = {pid} | {c.pid for c in psutil.Process(pid).children(recursive=True)}
    except psutil.Error:
        return None
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):  # EnumWindows goes front to back, so the first match is the one on top
        if not user32.IsWindowVisible(hwnd) or user32.GetWindow(hwnd, 4) or not user32.GetWindowTextLengthW(hwnd):
            return True
        p = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
        if p.value not in pids:
            return True
        minimized = bool(user32.IsIconic(hwnd))
        r = _rect(hwnd)
        if minimized or (r and r[2] - r[0] >= 320 and r[3] - r[1] >= 200):
            found.append((hwnd, minimized))
            return not (found and not minimized)  # stop at the first window that's on screen
        return True

    user32.EnumWindows(each, 0)
    on_screen = [f for f in found if not f[1]]
    return (on_screen or found or [None])[0]


def _rect(hwnd):
    """A window's frame in physical pixels, without the invisible resize border Windows adds."""
    from ctypes import wintypes
    r = wintypes.RECT()
    # DWMWA_EXTENDED_FRAME_BOUNDS = 9
    if ctypes.windll.dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:
        if not ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(r)):
            return None
    return r.left, r.top, r.right, r.bottom


def _to_logical(x, y):
    """Physical screen pixels (what Windows reports) -> Qt's logical coordinates."""
    for s in QGuiApplication.screens():
        g, dpr = s.geometry(), s.devicePixelRatio()
        if g.x() <= x < g.x() + g.width() * dpr and g.y() <= y < g.y() + g.height() * dpr:
            return g.x() + (x - g.x()) / dpr, g.y() + (y - g.y()) / dpr
    dpr = QGuiApplication.primaryScreen().devicePixelRatio()
    return x / dpr, y / dpr


# ---------------------------------------------------------------- the window

class Fonts:
    def __init__(self, size):
        fams = set(QFontDatabase.families())
        jp = next((f for f in ["Yu Gothic UI", "Meiryo UI", "Meiryo", "Hiragino Sans", "Noto Sans CJK JP",
                               "Noto Sans JP", "MS Gothic"] if f in fams), "")
        en = next((f for f in ["Segoe UI", "Helvetica Neue", "Inter", "Noto Sans", "DejaVu Sans"] if f in fams), jp)

        def font(family, px, weight=QFont.Normal):
            f = QFont()
            f.setFamilies([x for x in (family, jp) if x])
            f.setPixelSize(max(1, round(px)))
            f.setWeight(weight)
            return f, QFontMetricsF(f)

        self.ja, self.m_ja = font(jp, size * 0.95, QFont.Medium)
        self.furi, self.m_furi = font(jp, max(10, size * 0.48))
        self.rom, self.m_rom = font(en, max(11, size * 0.62))
        self.en, self.m_en = font(en, size, QFont.DemiBold)
        self.status, self.m_status = font(en, 14)


def _units(parts, furigana):
    """Japanese as layout units: one per word with a reading, one per kana/kanji, one per Latin word."""
    units = []
    for text, reading in parts:
        if reading and furigana:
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


def _wrap_words(text, metrics, width):
    rows, cur = [], ""
    for w in text.split():
        t = f"{cur} {w}" if cur else w
        if not cur or metrics.horizontalAdvance(t) <= width:
            cur = t
        else:
            rows.append(cur)
            cur = w
    return rows + ([cur] if cur else [])


class Overlay(QWidget):
    """The subtitles, floating above everything."""

    shared_changed = Signal(dict)   # a toggle changed here: the main window updates its page
    show_main = Signal()
    quit_app = Signal()

    def __init__(self, timeline):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.NoDropShadowWindowHint)
        self.setWindowTitle("Live Subtitles overlay")
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.ClickFocus)
        self.tl = timeline
        self.store = QSettings("yt-live-subs", "overlay")
        self.s = {k: self._load(k, v) for k, v in DEFAULTS.items()}
        self.shared = dict(SHARED_DEFAULTS)
        self.fonts = Fonts(self.s["size"])
        self.locked = False
        self.user_hidden = True      # starts hidden; Ctrl+Alt+H / Esc / the menu toggle it
        self.target_pid = None       # the program whose sound we hear
        self.target = None           # its window: (hwnd, minimized)
        self.target_rect = None      # logical (left, top, right, bottom)
        self.target_checked = 0.0
        self.boxes, self.key = [], None
        self.drag = None

        if self.s["x"] is None or self.s["bottom"] is None:
            self._default_place()
        self.hotkeys = Hotkeys()
        self.hotkeys.pressed.connect(lambda k: self.toggle_lock() if k == "L" else self.toggle_hidden())
        self.timer = QTimer(self, interval=120, timeout=self._tick)
        self.timer.start()
        QTimer(self, interval=2000, timeout=self._keep_on_top).start()

    # -- settings
    def _load(self, key, default):
        v = self.store.value(key, default)
        if default is None:
            return None if v in (None, "", "@Invalid()") else float(v)
        if isinstance(default, bool):
            return v in (True, "true", "1", 1)
        if isinstance(default, (int, float)):
            try:
                return type(default)(float(v))
            except (TypeError, ValueError):
                return default
        return v

    def _save(self, *keys):
        for k in keys or self.s:
            self.store.setValue(k, self.s[k] if self.s[k] is not None else "")

    def set_shared(self, prefs):
        """The page's toggles changed (or the page loaded)."""
        for k in SHARED_DEFAULTS:
            if k in prefs:
                self.shared[k] = float(prefs[k] or 0) if k == "nudge" else bool(prefs[k])
        self.key = None

    def _toggle_shared(self, key):
        self.shared[key] = not self.shared[key]
        self.key = None
        self.shared_changed.emit(dict(self.shared))

    # -- where it sits
    def _default_place(self):
        g = QGuiApplication.primaryScreen().availableGeometry()
        self.s["width"] = min(self.s["width"], g.width() - 40)
        self.s["x"], self.s["bottom"] = g.center().x(), g.bottom() - 60

    def _stuck(self):
        return bool(self.s["stick"] and self.target_rect)

    def _box_width(self):
        w = self.s["width"]
        if self._stuck():
            w = min(w, self.target_rect[2] - self.target_rect[0] - 40)
        return max(240, int(w))

    def _anchor(self):
        """Bottom centre of the overlay, in logical screen coordinates."""
        if self._stuck():
            l, t, r, b = self.target_rect
            dy = self.s["anchor_dy"] if self.s["anchor_dy"] is not None else max(70.0, (b - t) * 0.1)
            return (l + r) / 2 + self.s["anchor_dx"], b - dy
        return self.s["x"], self.s["bottom"]

    def attach(self, pid):
        """Sit on this program's window from now on (None: float freely)."""
        self.target_pid, self.target, self.target_rect, self.target_checked = pid, None, None, 0.0
        if pid:
            self.user_hidden = False
        self.key = None

    def _track(self):
        if not (IS_WIN and self.target_pid):
            return
        user32 = ctypes.windll.user32
        now = time.time()
        if not self.target or not user32.IsWindow(self.target[0]) or now - self.target_checked > 1.0:
            self.target_checked = now
            self.target = _window_of(self.target_pid)
        if not self.target:
            self.target_rect = None
            return
        hwnd = self.target[0]
        minimized = bool(user32.IsIconic(hwnd))
        self.target = (hwnd, minimized)
        r = None if minimized else _rect(hwnd)
        if r:
            (l, t), (rt, b) = _to_logical(r[0], r[1]), _to_logical(r[2], r[3])
            self.target_rect = (l, t, rt, b)

    def _target_minimized(self):
        return bool(self.s["stick"] and self.target and self.target[1])

    # -- layout
    def _rows_for(self, l, maxw):
        """One line as rows of [(x, baseline, text, font, color, faded)], each with its width and height."""
        F, sh = self.fonts, self.shared
        partial = not l.get("final")
        rows = []
        if sh["showJa"] and l.get("ja"):
            furi = sh["showFuri"]
            units = _units(l.get("parts") or [[l["ja"], ""]], furi)
            row, roww, groups = [], 0.0, []
            # Furigana may reach a little past its word (a quarter character each side) before it pushes words apart.
            overhang = F.m_ja.horizontalAdvance("あ") * 0.5
            for t, r in units:
                w = max(F.m_ja.horizontalAdvance(t), F.m_furi.horizontalAdvance(r) - overhang if r else 0)
                if row and roww + w > maxw:
                    groups.append((row, roww))
                    row, roww = [], 0.0
                row.append((t, r, w))
                roww += w
            if row:
                groups.append((row, roww))
            for row, roww in groups:
                fh = F.m_furi.height() if furi and any(r for _, r, _ in row) else 0
                ops, x = [], 0.0
                for t, r, w in row:
                    if r:
                        ops.append((x + (w - F.m_furi.horizontalAdvance(r)) / 2, F.m_furi.ascent(), r, F.furi, COLORS["furi"], partial))
                    ops.append((x + (w - F.m_ja.horizontalAdvance(t)) / 2, fh + F.m_ja.ascent(), t, F.ja, COLORS["ja"], partial))
                    x += w
                rows.append((roww, fh + F.m_ja.height() * 1.12, ops))
        if sh["showRom"] and l.get("romaji"):
            for text in _wrap_words(l["romaji"], F.m_rom, maxw):
                rows.append((F.m_rom.horizontalAdvance(text), F.m_rom.height(),
                             [(0, F.m_rom.ascent(), text, F.rom, COLORS["rom"], partial)]))
        if sh["showEn"]:
            text, faded = (l.get("en"), partial) if l.get("en") else ("…", True)
            for t in _wrap_words(text, F.m_en, maxw):
                rows.append((F.m_en.horizontalAdvance(t), F.m_en.height() * 1.08,
                             [(0, F.m_en.ascent(), t, F.en, COLORS["en"], faded)]))
        return rows

    def _layout(self, lines):
        """Boxes to draw, bottom one newest: [(QRectF, ops, old)] in window coordinates, plus the window size."""
        W = self._box_width()
        pad_x, pad_y = self.s["size"] * 0.45, self.s["size"] * 0.22
        maxw = W - 2 * pad_x
        built = []
        for i, l in enumerate(lines):
            rows = self._rows_for(l, maxw)
            if not rows:
                continue
            cw, ch = max(r[0] for r in rows), sum(r[1] for r in rows)
            built.append((cw + 2 * pad_x, ch + 2 * pad_y, rows, i < len(lines) - 1))
        if not built and not self.locked:  # something to grab and right-click
            F = self.fonts
            text = f"Live Subtitles · {status_label(self.tl.status)} · right-click for options"
            w = F.m_status.horizontalAdvance(text) + 24
            built.append((w, F.m_status.height() + 12,
                          [(w - 24, F.m_status.height(), [(0, F.m_status.ascent(), text, F.status, COLORS["status"], False)])], False))
            pad_x, pad_y = 12, 6
        gap = 6
        H = sum(b[1] for b in built) + gap * max(0, len(built) - 1)
        boxes, y = [], 0.0
        for bw, bh, rows, old in built:
            rect = QRectF((W - bw) / 2, y, bw, bh)
            ops, ry = [], y + pad_y
            for rw, rh, row_ops in rows:
                rx = rect.x() + (bw - rw) / 2
                ops += [(rx + x, ry + base, *rest) for x, base, *rest in row_ops]
                ry += rh
            boxes.append((rect, ops, old))
            y += bh + gap
        return boxes, W, max(1, int(H + 1))

    # -- loop
    def _tick(self):
        self._track()
        if self.user_hidden or self._target_minimized():
            if self.isVisible():
                self.hide()
            return
        lines = self.tl.visible(self.shared["showPrev"], self.shared["nudge"])
        key = (tuple((l["id"], l.get("ja"), l.get("en"), l.get("final")) for l in lines), self.locked,
               self.tl.status if not lines else "", self._anchor(), self._box_width())
        if not self.isVisible():
            self.show()
            self._keep_on_top()
        if key == self.key:
            return
        self.key = key
        self.boxes, W, H = self._layout(lines)
        cx, bottom = self._anchor()
        self.setGeometry(round(cx - W / 2), round(bottom - H), W, H)
        self.update()

    def _keep_on_top(self):
        """Some full-screen players push themselves above other top-most windows; climb back up."""
        if not self.isVisible():
            return
        if IS_WIN:
            # HWND_TOPMOST, SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
            ctypes.windll.user32.SetWindowPos(int(self.winId()), -1, 0, 0, 0, 0, 0x1 | 0x2 | 0x10)
        else:
            self.raise_()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        outline = self.s["style"] == "outline"
        for rect, ops, old in self.boxes:
            p.setOpacity(0.6 if old else 1.0)
            if not outline:
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(0, 0, 0, round(255 * BOX_ALPHA)))
                p.drawRoundedRect(rect, 6, 6)
            elif not self.locked:
                # Nearly invisible, but Windows only lets clicks through fully transparent pixels,
                # so the text stays easy to grab and right-click.
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(0, 0, 0, 2))
                p.drawRoundedRect(rect, 6, 6)
            for x, y, text, font, color, faded in ops:
                c = QColor(color)
                if faded:
                    c.setAlphaF(0.6)
                if outline:
                    path = QPainterPath()
                    path.addText(QPointF(x, y), font, text)
                    p.setPen(QPen(QColor(0, 0, 0, 230), max(2.0, font.pixelSize() / 7), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                    p.setBrush(Qt.NoBrush)
                    p.drawPath(path)
                    p.fillPath(path, c)
                else:
                    p.setFont(font)
                    p.setPen(c)
                    p.drawText(QPointF(x, y), text)
        p.end()

    # -- mouse and keys (while unlocked)
    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.drag = e.globalPosition() - QPointF(*self._anchor())

    def mouseMoveEvent(self, e):
        if self.drag is None:
            return
        x, bottom = (e.globalPosition() - self.drag).toTuple()
        if self._stuck():
            l, t, r, b = self.target_rect
            self.s["anchor_dx"], self.s["anchor_dy"] = x - (l + r) / 2, b - bottom
        else:
            self.s["x"], self.s["bottom"] = x, bottom
        self._tick()

    def mouseReleaseEvent(self, e):
        if self.drag is not None:
            self.drag = None
            self._save()

    def mouseDoubleClickEvent(self, e):
        """Back to the default spot (the bottom of the program's window, or of the screen)."""
        if self._stuck():
            self.s["anchor_dx"], self.s["anchor_dy"] = 0.0, None
        else:
            self._default_place()
        self._save()
        self._tick()

    def wheelEvent(self, e):
        d = 1 if e.angleDelta().y() > 0 else -1
        if e.modifiers() & Qt.ControlModifier:
            self.set_width(self.s["width"] + 60 * d)
        else:
            self.set_size(self.s["size"] + 2 * d)

    def keyPressEvent(self, e):
        k = e.key()
        toggles = {Qt.Key_J: "showJa", Qt.Key_F: "showFuri", Qt.Key_R: "showRom", Qt.Key_E: "showEn"}
        if k in toggles:
            self._toggle_shared(toggles[k])
        elif k in (Qt.Key_Plus, Qt.Key_Equal):
            self.set_size(self.s["size"] + 2)
        elif k == Qt.Key_Minus:
            self.set_size(self.s["size"] - 2)
        elif k in (Qt.Key_BracketLeft, Qt.Key_BracketRight):
            self.shared["nudge"] = round(self.shared["nudge"] + (0.5 if k == Qt.Key_BracketRight else -0.5), 1)
            self.shared_changed.emit(dict(self.shared))
        elif k == Qt.Key_Escape:
            self.toggle_hidden()

    def contextMenuEvent(self, e):
        self.menu().exec(e.globalPos())

    # -- actions
    def set_size(self, n):
        self.s["size"] = max(14, min(72, int(n)))
        self.fonts = Fonts(self.s["size"])
        self.key = None
        self._save("size")

    def set_width(self, w):
        screen = (self.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        self.s["width"] = max(300, min(screen.width(), int(w)))
        self.key = None
        self._save("width")

    def set_style(self, style):
        self.s["style"] = style
        self._save("style")
        self.update()

    def toggle_stick(self):
        self.s["stick"] = not self.s["stick"]
        self._save("stick")
        self.key = None

    def toggle_hidden(self):
        self.user_hidden = not self.user_hidden
        self.key = None
        self._tick()

    def show_overlay(self):
        self.user_hidden = False
        self.key = None
        self._tick()

    def toggle_lock(self):
        """Let every click go through to whatever is underneath (Ctrl+Alt+L to undo)."""
        self.locked = not self.locked
        if IS_WIN:
            user32 = ctypes.windll.user32
            hwnd = int(self.winId())
            GWL_EXSTYLE, WS_EX_LAYERED, WS_EX_TRANSPARENT = -20, 0x80000, 0x20
            style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            style = (style | WS_EX_LAYERED | WS_EX_TRANSPARENT) if self.locked else (style & ~WS_EX_TRANSPARENT)
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
        else:
            self.setWindowFlag(Qt.WindowTransparentForInput, self.locked)
            self.show()
        self.key = None
        self._tick()

    def menu(self, m=None):
        """The overlay's options; also the tray icon's menu (filled in again each time it opens)."""
        m = m if m is not None else QMenu()
        m.clear()

        def check(label, on, fn, enabled=True):
            a = QAction(label, m, checkable=True, checked=on, enabled=enabled)
            a.triggered.connect(fn)
            m.addAction(a)

        sh = self.shared
        check("日本語  (J)", sh["showJa"], lambda: self._toggle_shared("showJa"))
        check("Furigana  (F)", sh["showFuri"], lambda: self._toggle_shared("showFuri"), sh["showJa"])
        check("Romaji  (R)", sh["showRom"], lambda: self._toggle_shared("showRom"))
        check("English  (E)", sh["showEn"], lambda: self._toggle_shared("showEn"))
        check("Previous line", sh["showPrev"], lambda: self._toggle_shared("showPrev"))
        m.addSeparator()
        m.addAction("Bigger text  (scroll up)", lambda: self.set_size(self.s["size"] + 2))
        m.addAction("Smaller text  (scroll down)", lambda: self.set_size(self.s["size"] - 2))
        m.addAction("Wider  (Ctrl+scroll up)", lambda: self.set_width(self.s["width"] + 60))
        m.addAction("Narrower  (Ctrl+scroll down)", lambda: self.set_width(self.s["width"] - 60))
        styles = QActionGroup(m)
        for key, label in [("box", "Dark box behind the text"), ("outline", "Outlined text, no box")]:
            a = QAction(label, styles, checkable=True, checked=self.s["style"] == key)
            a.triggered.connect(lambda _=False, k=key: self.set_style(k))
            m.addAction(a)
        m.addSeparator()
        if self.target_pid and IS_WIN:
            check("Stick to the program's window", self.s["stick"], self.toggle_stick)
        check("Lock: clicks go through  (Ctrl+Alt+L)", self.locked, self.toggle_lock)
        if self.user_hidden or not self.isVisible():
            m.addAction("Show subtitles  (Ctrl+Alt+H)", self.show_overlay)
        else:
            m.addAction("Hide  (Ctrl+Alt+H, Esc)", self.toggle_hidden)
        m.addSeparator()
        m.addAction("Show the main window", self.show_main.emit)
        m.addAction("Quit", self.quit_app.emit)
        return m

"""The desktop app (python live_subs.py --app): the subtitle page in its own window, plus the native overlay.

The main window shows the same page as the browser version (search, YouTube embed, transcript,
toggles) in Qt's built-in Chromium. The overlay (qt_overlay.py) is a real see-through Qt window
that reads lines straight from the app's Hub. The two share the furigana/romaji/... toggles: the
page's changes reach the overlay through a QWebChannel, and the overlay's go back into the page.
"""

import json
import os
import sys

from PySide6.QtCore import QFile, QIODevice, QObject, QStandardPaths, Qt, QUrl, Slot
from PySide6.QtGui import QColor, QDesktopServices, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineScript, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication, QMainWindow, QMenu, QSystemTrayIcon

from qt_overlay import Feed, Overlay, Timeline

# Runs in the page before its own script: gives it window.desktopApp, and passes on every change
# to the page's saved toggles (localStorage "yls.prefs").
BRIDGE_JS = """
(() => {
  new QWebChannel(qt.webChannelTransport, ch => {
    const b = ch.objects.bridge;
    window.desktopApp = { overlay: () => b.overlay(), close_overlay: () => b.close_overlay() };
    const setItem = Storage.prototype.setItem;
    Storage.prototype.setItem = function (k, v) {
      setItem.call(this, k, v);
      if (k === 'yls.prefs') b.prefs(String(v));
    };
    const v = localStorage.getItem('yls.prefs');
    if (v) b.prefs(v);
  });
})();
"""


class Bridge(QObject):
    """What the page can call, as window.desktopApp.*"""

    def __init__(self, overlay):
        super().__init__()
        self.ov = overlay

    @Slot()
    def overlay(self):
        self.ov.show_overlay()

    @Slot()
    def close_overlay(self):
        if not self.ov.user_hidden:
            self.ov.toggle_hidden()

    @Slot(str)
    def prefs(self, text):
        try:
            prefs = json.loads(text)
        except ValueError:
            return
        if isinstance(prefs, dict):
            self.ov.set_shared(prefs)


class Page(QWebEnginePage):
    """Our page stays in the window; links that lead elsewhere open in the normal browser."""

    def __init__(self, profile, home, parent=None):
        super().__init__(profile, parent)
        self.home = QUrl(home)

    def acceptNavigationRequest(self, url, kind, is_main_frame):
        if is_main_frame and (url.host(), url.port()) != (self.home.host(), self.home.port()):
            QDesktopServices.openUrl(url)
            return False
        return True

    def createWindow(self, _kind):
        # window.open / target=_blank: catch the URL in a throwaway page and hand it to the browser.
        page = Page(self.profile(), self.home.toString(), self)
        page.urlChanged.connect(lambda url: (QDesktopServices.openUrl(url), page.deleteLater()))
        return page

    def javaScriptConsoleMessage(self, level, message, line, source):
        if level == QWebEnginePage.JavaScriptConsoleMessageLevel.ErrorMessageLevel and "youtube" not in source:
            print(f"[page] {message} ({source}:{line})", file=sys.stderr, flush=True)


class MainWindow(QMainWindow):
    closed = None

    def closeEvent(self, e):
        super().closeEvent(e)
        if self.closed:
            self.closed()


def app_icon():
    pix = QPixmap(64, 64)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor("#d81e1e"))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(2, 2, 60, 60, 12, 12)
    f = QFont()
    f.setFamilies(["Yu Gothic UI", "Meiryo", "Noto Sans CJK JP"])
    f.setPixelSize(40)
    f.setBold(True)
    p.setFont(f)
    p.setPen(QColor("white"))
    p.drawText(pix.rect(), Qt.AlignCenter, "字")
    p.end()
    return QIcon(pix)


def _read_qrc(path):
    f = QFile(path)
    if not f.open(QIODevice.ReadOnly):
        raise RuntimeError(f"missing Qt resource {path}")
    return bytes(f.readAll()).decode()


def run(page_url, hub):
    """Open the app window and the overlay; returns when the main window is closed."""
    # The page starts the YouTube player muted (browser rules), but there's no reason to wait for a click here.
    os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--autoplay-policy=no-user-gesture-required")
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("Live Subtitles")
    app.setWindowIcon(app_icon())

    # A named profile keeps the page's saved settings, recent links and any YouTube sign-in between runs.
    profile = QWebEngineProfile("yt-live-subs", app)
    profile.setPersistentStoragePath(os.path.join(
        QStandardPaths.writableLocation(QStandardPaths.AppLocalDataLocation), "web"))
    profile.setPersistentCookiesPolicy(QWebEngineProfile.ForcePersistentCookies)
    settings = profile.settings()
    settings.setAttribute(QWebEngineSettings.PlaybackRequiresUserGesture, False)
    settings.setAttribute(QWebEngineSettings.FullScreenSupportEnabled, True)

    timeline = Timeline()
    overlay = Overlay(timeline)
    feed = Feed(hub)

    def on_event(ev):
        timeline.handle(ev)
        if ev.get("type") == "meta":
            # A program's sound: the subtitles go over that program. A video: they're on the page,
            # and the overlay only shows if you pop it out.
            overlay.attach(ev.get("pid") if ev.get("app") else None)
            if ev.get("app"):
                overlay.show_overlay()
        elif ev.get("type") == "reset":
            overlay.attach(None)
        overlay.key = None

    feed.event.connect(on_event, Qt.QueuedConnection)  # arrives from the hub thread

    window = MainWindow()
    window.setWindowTitle("Live Subtitles")
    window.resize(1280, 820)
    window.setMinimumSize(480, 400)
    view = QWebEngineView(window)
    page = Page(profile, page_url, view)
    view.setPage(page)
    channel = QWebChannel(page)
    bridge = Bridge(overlay)
    channel.registerObject("bridge", bridge)
    page.setWebChannel(channel)
    script = QWebEngineScript()
    script.setName("desktop-bridge")
    script.setSourceCode(_read_qrc(":/qtwebchannel/qwebchannel.js") + BRIDGE_JS)
    script.setInjectionPoint(QWebEngineScript.DocumentCreation)
    script.setWorldId(QWebEngineScript.MainWorld)
    script.setRunsOnSubFrames(False)
    page.scripts().insert(script)
    page.titleChanged.connect(window.setWindowTitle)

    def full_screen(request):  # the page's full-screen button
        request.accept()
        window.showFullScreen() if request.toggleOn() else window.showNormal()

    page.fullScreenRequested.connect(full_screen)

    def push_shared(shared):
        """The overlay changed a toggle: set the same one on the page, which saves it."""
        js = ("(() => { const p = %s; for (const id of ['showJa','showFuri','showRom','showEn','showPrev']) "
              "{ const el = document.getElementById(id); if (el) el.checked = p[id]; } "
              "nudge = p.nudge; applyPrefs(); if (typeof showTiming === 'function') showTiming(); })()") % json.dumps(shared)
        page.runJavaScript(js)

    overlay.shared_changed.connect(push_shared)

    def show_main():
        window.showNormal()
        window.raise_()
        window.activateWindow()

    overlay.show_main.connect(show_main)
    overlay.quit_app.connect(window.close)

    tray = None
    if QSystemTrayIcon.isSystemTrayAvailable():
        tray = QSystemTrayIcon(app_icon(), app)
        tray.setToolTip("Live Subtitles")
        tray_menu = QMenu()
        tray_menu.aboutToShow.connect(lambda: overlay.menu(tray_menu))  # rebuilt, so the checkmarks are current
        overlay.menu(tray_menu)
        tray.setContextMenu(tray_menu)
        # A click on the tray icon shows or hides the subtitles.
        tray.activated.connect(lambda reason: reason == QSystemTrayIcon.Trigger and overlay.toggle_hidden())
        tray.show()

    # Closing the main window quits, overlay included.
    window.setCentralWidget(view)
    app.setQuitOnLastWindowClosed(False)
    window.closed = app.quit
    window.show()
    view.load(QUrl(page_url))
    app.exec()
    if tray:
        tray.hide()
    overlay.close()

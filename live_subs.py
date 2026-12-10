#!/usr/bin/env python3
"""Live YouTube subtitles: Japanese speech -> Japanese (with furigana/romaji) + English.

  yt-dlp finds the stream's audio -> ffmpeg turns it into 16 kHz mono PCM
  -> engine: Soniox real-time translation (default) or offline Whisper
  -> local web page that shows the subtitles live (Server-Sent Events).
"""

import argparse
import getpass
import json
import os
import queue
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from dotenv import load_dotenv

from readings import annotate

load_dotenv(Path(__file__).resolve().parent / ".env")

SAMPLE_RATE = 16000
CACHE = Path(os.environ.get("YT_LIVE_SUBS_CACHE", Path(__file__).resolve().parent / "models"))  # Whisper models
KEY_FILE = Path.home() / ".cache" / "yt-live-subs" / "soniox_key"  # outside the project, so it never gets shared
STATIC = Path(__file__).resolve().parent / "static"
ASSETS = {"/basecoat.css": "text/css; charset=utf-8", "/basecoat.js": "text/javascript; charset=utf-8",
          "/range.js": "text/javascript; charset=utf-8"}  # Basecoat, served from static/


def log(*a):
    print(time.strftime("[%H:%M:%S]"), *a, file=sys.stderr, flush=True)


def lan_ip():
    """This computer's address on the local network, if one can be found."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))  # picks the outbound interface; sends nothing
        return s.getsockname()[0]
    except OSError:
        try:
            return socket.gethostbyname(socket.gethostname())
        except OSError:
            return None
    finally:
        s.close()


# ---------------------------------------------------------------- audio

def resolve_stream(url):
    """Ask yt-dlp for a direct audio URL (an HLS manifest for live streams)."""
    import yt_dlp

    opts = {"quiet": True, "no_warnings": True, "format": "bestaudio/best", "noplaylist": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    live = bool(info.get("is_live"))
    log(f"Stream: {info.get('title')} ({'LIVE' if live else 'not live, playing from the start'})")
    headers = "".join(f"{k}: {v}\r\n" for k, v in (info.get("http_headers") or {}).items())
    return info["url"], headers, live, info.get("title", url), info.get("id")


# ---------------------------------------------------------------- YouTube search

SEARCH_TTL = 300  # seconds a search result is reused, so repeating a search is instant
SEARCH_LIMIT = 12
LIVE_LIMIT = 8
LIVE_FILTER = "EgJAAQ%3D%3D"  # YouTube's "Live now" search filter
_search_cache = {}  # (query, limit, live_only) -> (when, results)
_search_lock = threading.Lock()


def _youtube_result(e):
    return {
        "id": e["id"],
        "title": e.get("title") or e["id"],
        "channel": e.get("uploader") or e.get("channel") or "",
        "duration": e.get("duration"),
        "live": bool(e.get("is_live")) or e.get("live_status") == "is_live",
        "url": f"https://www.youtube.com/watch?v={e['id']}",
        "thumbnail": f"https://i.ytimg.com/vi/{e['id']}/mqdefault.jpg",
    }


def search_youtube(query, limit=SEARCH_LIMIT, live_only=False):
    """Search YouTube with yt-dlp (no API key) and return a small list for the page.

    `live_only` uses YouTube's "Live now" filter, which finds a channel's stream
    even when a plain search buries it under older videos."""
    import yt_dlp

    key = (query.strip().lower()[:200], limit, live_only)
    now = time.time()
    with _search_lock:
        hit = _search_cache.get(key)
        if hit and now - hit[0] < SEARCH_TTL:
            return hit[1]

    opts = {"quiet": True, "no_warnings": True, "extract_flat": True,
            "noplaylist": True, "skip_download": True, "playlistend": limit + 8}
    if live_only:
        url = f"https://www.youtube.com/results?search_query={quote(query)}&sp={LIVE_FILTER}"
    else:
        url = f"ytsearch{limit + 8}:{query}"  # a few extra, to replace channel/playlist cards
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)

    results = []
    for e in info.get("entries") or []:
        vid = (e or {}).get("id") or ""
        # Search pages mix in channel and playlist cards (long ids); keep only videos.
        if len(vid) != 11:
            continue
        r = _youtube_result(e)
        if live_only and not r["live"]:
            continue
        results.append(r)
        if len(results) >= limit:
            break

    with _search_lock:
        _search_cache[key] = (now, results)
        while len(_search_cache) > 50:  # oldest first
            _search_cache.pop(next(iter(_search_cache)))
    return results


def search_youtube_page(query):
    """Plain search plus YouTube's live filter, run together.

    Returns (live, videos), with live streams first and no duplicates."""
    with ThreadPoolExecutor(max_workers=2) as pool:
        live_future = pool.submit(search_youtube, query, LIVE_LIMIT, True)
        all_future = pool.submit(search_youtube, query, SEARCH_LIMIT, False)
        try:
            live = live_future.result()
        except Exception as e:
            log(f"Live search failed: {e}")
            live = []
        try:
            videos = all_future.result()
        except Exception:
            if not live:
                raise
            videos = []

    seen = set()
    live_out = []
    for r in live + [r for r in videos if r["live"]]:
        if r["id"] not in seen:
            seen.add(r["id"])
            live_out.append(r)
    return live_out, [r for r in videos if not r["live"]]


def start_ffmpeg(src, headers="", live=False, realtime=False, start=0.0):
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin"]
    if headers and src.startswith("http"):
        cmd += ["-headers", headers]
    if start > 0:
        cmd += ["-ss", f"{start:.2f}"]  # overlay: begin where the YouTube tab currently is
    if live:
        cmd += ["-live_start_index", "-1"]  # start at the newest HLS segment for the lowest delay
    if realtime:
        cmd += ["-re"]  # read files / VODs at playback speed, like a live stream
    cmd += ["-i", src, "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "pipe:1"]
    return subprocess.Popen(cmd, stdout=subprocess.PIPE)


class Playback:
    """Hands a video's audio to the engine at playback speed, and holds it while the
    video on the page is paused, so the subtitles stay in step with what you see."""

    def __init__(self, stop):
        self.f = None
        self.stop = stop
        self.playing = threading.Event()
        self.playing.set()
        self.lock = threading.Lock()
        self.sent = 0
        self.base = None       # when audio position 0 "played", moved forward by every pause
        self.paused_at = None

    def set_playing(self, on):
        with self.lock:
            now = time.monotonic()
            if on and self.paused_at is not None:
                if self.base is not None:
                    self.base += now - self.paused_at
                self.paused_at = None
                self.playing.set()
            elif not on and self.paused_at is None:
                self.paused_at = now
                self.playing.clear()

    def read(self, n):
        while not self.playing.wait(0.5):
            if self.stop.is_set():
                return b""
        with self.lock:
            if self.base is None:
                self.base = time.monotonic()
            ahead = self.sent / (SAMPLE_RATE * 2) - (time.monotonic() - self.base)
        if ahead > 0.3:
            time.sleep(ahead - 0.3)
        data = self.f.read(n)
        self.sent += len(data)
        return data


# ---------------------------------------------------------------- broadcasting

class Hub:
    """Fan-out of subtitle events to every open browser tab (Server-Sent Events)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.clients = []
        self.seen_client = False  # a page has connected at least once
        self.lines = OrderedDict()
        self.meta = None
        self.status = {"type": "status", "text": "starting"}

    def publish(self, event):
        with self.lock:
            if event["type"] == "status":
                self.status = event
            elif event["type"] == "meta":
                self.meta = event
            elif event["type"] == "line":
                self.lines[event["id"]] = event  # lines update in place while they are being heard
                while len(self.lines) > 500:
                    self.lines.popitem(last=False)
            for q in self.clients:
                q.put(event)

    def reset(self):
        """A new stream: drop the old lines and tell open pages to clear."""
        with self.lock:
            self.lines.clear()
            self.meta = None
            self.status = {"type": "status", "text": "starting"}
            for q in self.clients:
                q.put({"type": "reset"})

    def subscribe(self):
        q = queue.Queue()
        with self.lock:
            self.clients.append(q)
            self.seen_client = True
            for e in [self.status, self.meta, *self.lines.values()]:
                if e:
                    q.put(e)
        return q

    def unsubscribe(self, q):
        with self.lock:
            if q in self.clients:
                self.clients.remove(q)


# A reload reconnects the subtitle page in well under a second; a closed tab never does.
PAGE_GONE_GRACE = 8


# ---------------------------------------------------------------- Soniox key

def soniox_key(args):
    key = args.soniox_key or os.environ.get("SONIOX_API_KEY")
    saved = KEY_FILE
    if not key and saved.exists():
        key = saved.read_text().strip()
    if key:
        return key
    if not sys.stdin.isatty():
        sys.exit("No Soniox API key. Set SONIOX_API_KEY or pass --soniox-key. Get one at https://console.soniox.com")
    print("\nSoniox needs an API key (create one at https://console.soniox.com).")
    print("Or press Enter to use the free offline Whisper engine instead.")
    key = getpass.getpass("Soniox API key (hidden): ").strip()
    if not key:
        return None
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_text(key)
    os.chmod(saved, 0o600)
    print(f"Saved to {saved} (delete that file to forget it).\n")
    return key


# ---------------------------------------------------------------- web page

def make_handler(hub, config, start, set_playing, stop_stream):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, body, ctype, code=200):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path
            if path in ("/", "/index.html"):
                self._send((STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
            elif path in ASSETS:
                self._send((STATIC / path[1:]).read_bytes(), ASSETS[path])
            elif path == "/programs":  # window titles: only for this computer, not the LAN
                if self.client_address[0] != "127.0.0.1":
                    return self._send(b"forbidden", "text/plain", 403)
                import app_audio
                progs = app_audio.programs() if sys.platform == "win32" else []
                self._send(json.dumps(progs, ensure_ascii=False).encode(), "application/json")
            elif path == "/config":
                self._send(json.dumps(config).encode(), "application/json")
            elif path == "/search":
                q = (parse_qs(parsed.query).get("q") or [""])[0].strip()
                if not q:
                    return self._send(b"missing q", "text/plain", 400)
                try:
                    live, results = search_youtube_page(q)
                except Exception as e:
                    log(f"Search failed: {e}")
                    return self._send(json.dumps({"error": "search failed, check your connection"}).encode(),
                                      "application/json", 502)
                self._send(json.dumps({"live": live, "results": results},
                                      ensure_ascii=False).encode(), "application/json")
            elif path == "/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                q = hub.subscribe()
                try:
                    while True:
                        try:
                            ev = q.get(timeout=5)
                            self.wfile.write(f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode())
                        except queue.Empty:
                            self.wfile.write(b": ping\n\n")  # also notices a closed tab soon
                        self.wfile.flush()
                except OSError:
                    pass  # page closed, refreshed, or the network dropped (Windows: WinError 10053)
                finally:
                    hub.unsubscribe(q)
            else:
                self._send(b"not found", "text/plain", 404)

        def do_POST(self):
            path = urlparse(self.path).path
            if path not in ("/start", "/playing", "/stop"):
                return self._send(b"not found", "text/plain", 404)
            # Only our own page may start a stream: other sites can't send JSON here without
            # a CORS preflight (which we never answer), and their Origin won't match.
            origin = self.headers.get("Origin")
            if (self.headers.get("Content-Type") != "application/json"
                    or (origin and urlparse(origin).netloc != self.headers.get("Host"))):
                return self._send(b"forbidden", "text/plain", 403)
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            except ValueError:
                body = None
            if not isinstance(body, dict):
                return self._send(b"bad request", "text/plain", 400)
            if path == "/stop":
                stop_stream("stopped \u2014 paste a link to start again")
                return self._send(b"{}", "application/json")
            if path == "/playing":
                set_playing(bool(body.get("playing")))
                return self._send(b"{}", "application/json")
            url = body.get("url")
            if not isinstance(url, str) or not url.strip():
                return self._send(b"missing url", "text/plain", 400)
            if url.startswith("app:") and self.client_address[0] != "127.0.0.1":
                return self._send(b"forbidden", "text/plain", 403)
            start(url.strip())
            self._send(b"{}", "application/json")

    return Handler


# ---------------------------------------------------------------- desktop window

def run_desktop(page):
    """The page in an app window, plus an always-on-top window with only the subtitles.

    shortcut: the overlay window shrinks to fit the subtitle box instead of being see-through, because
    pywebview's transparent=True still paints an opaque window on Windows (tested with 6.2.1) and a
    color key doesn't cut through WebView2. Revisit if pywebview gets real transparency on WinForms.
    """
    try:
        import webview
    except ImportError:
        sys.exit("The app window needs pywebview: pip install pywebview")
    windows = {}

    class Api:  # the page calls these as window.pywebview.api.*
        def overlay(self):
            if windows.get("overlay"):
                return windows["overlay"].show()
            scr = webview.screens[0]
            w, h = min(1100, scr.width - 40), 260
            ov = webview.create_window("Live Subtitles overlay", page + "?mode=overlay&clear=1", js_api=self,
                                       width=w, height=h, x=(scr.width - w) // 2, y=scr.height - h - 70,
                                       frameless=True, easy_drag=True, on_top=True, min_size=(20, 10),
                                       background_color="#000000")
            ov.events.closed += lambda: windows.pop("overlay", None)
            windows["overlay"] = ov

        def fit(self, w, h):
            """Size the overlay to the subtitles, keeping its bottom centre where the user put it."""
            ov = windows.get("overlay")
            if ov:
                cx, bottom = ov.x + ov.width / 2, ov.y + ov.height
                ov.resize(int(w), int(h))
                ov.move(round(cx - ov.width / 2), round(bottom - ov.height))  # Windows may round the size

        def close_overlay(self):
            if windows.get("overlay"):
                windows["overlay"].destroy()

    main_window = webview.create_window("Live Subtitles", page, js_api=Api(), width=1280, height=820, min_size=(480, 400))
    # Closing the main window quits, overlay included.
    main_window.events.closed += lambda: windows.get("overlay") and windows["overlay"].destroy()
    webview.start()


# ---------------------------------------------------------------- main

def main():
    p = argparse.ArgumentParser(description="Live Japanese YouTube audio -> Japanese + English subtitles")
    p.add_argument("url", nargs="?",
                   help="YouTube URL (live or not), any stream URL, or a local audio/video file. "
                        "Leave it out to paste a link on the page instead.")
    p.add_argument("--engine", choices=["soniox", "whisper"], default="soniox",
                   help="soniox: fast and accurate, paid (~$0.18/hour). whisper: free and offline, slower.")
    p.add_argument("--source", default="ja", help="spoken language, default ja")
    p.add_argument("--target", default="en", help="translation language, default en")
    p.add_argument("--realtime", action="store_true", help="read a local file at playback speed")
    p.add_argument("--host", default="127.0.0.1",
                   help="address to listen on (default 127.0.0.1; use 0.0.0.0 for your local network)")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-browser", action="store_true", help="don't open the subtitle page automatically")
    p.add_argument("--app", action="store_true",
                   help="open in its own window instead of the browser, with an always-on-top subtitle overlay "
                        "(needs: pip install pywebview)")
    g = p.add_argument_group("Soniox")
    g.add_argument("--soniox-key", help="API key (or set SONIOX_API_KEY; otherwise you are asked once)")
    g.add_argument("--soniox-model", default="stt-rt-v6")
    g.add_argument("--soniox-url", default=None, help=argparse.SUPPRESS)
    g = p.add_argument_group("Whisper (offline)")
    g.add_argument("--model", default="small", choices=["tiny", "base", "small", "medium", "large-v1", "large-v2", "large-v3", "turbo"])
    g.add_argument("--model-dir", help="Whisper model folder, faster-whisper (model.bin) or an Optimum/Transformers.js ONNX export, "
                   "e.g. Kotoba-Whisper (Japanese only, no English line); overrides --model")
    g.add_argument("--english-only", action="store_true", help="skip the Japanese line (about 2x faster)")
    g.add_argument("--threads", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    g.add_argument("--max-segment", type=float, default=8.0, help="longest speech chunk in seconds")
    g.add_argument("--min-silence", type=float, default=0.35, help="pause (s) that ends a chunk")
    args = p.parse_args()

    if not shutil.which("ffmpeg"):
        sys.exit("ffmpeg is not installed or not on PATH. See README.md.")

    key = None
    if args.engine == "soniox":
        key = soniox_key(args)
        if not key:
            args.engine = "whisper"
    if args.engine == "soniox":
        import engine_soniox as engine
        args.soniox_url = args.soniox_url or engine.DEFAULT_URL
    else:
        try:
            import engine_whisper as engine
        except ImportError:
            sys.exit("The offline engine needs extra packages: pip install -r requirements-offline.txt")

    hub = Hub()
    session = {"stop": None, "playback": None}
    session_lock = threading.Lock()

    def start(url):
        """Stop whatever is playing and start `url`."""
        with session_lock:
            if session["stop"]:
                session["stop"].set()
            stop = session["stop"] = threading.Event()
            session["playback"] = None
            hub.reset()
        threading.Thread(target=run_stream, args=(url, stop), daemon=True).start()

    def set_playing(on):
        pb = session["playback"]
        if pb:
            pb.set_playing(on)

    def stop_stream(text="page closed \u2014 paste a link to start again"):
        """The page is gone or the user pressed Stop: stop the engine so Soniox stops charging."""
        with session_lock:
            stop = session["stop"]
            if not stop:
                return
            session["stop"] = None
            session["playback"] = None
        stop.set()  # ends ffmpeg and the engine for this stream
        log("Stopping the stream.")
        hub.publish({"type": "status", "text": text})

    def watch_page():
        """Stop a stream when no subtitle page has been connected for a while.

        A reload briefly drops the Server-Sent Events connection and then makes a new
        one, so stopping waits out PAGE_GONE_GRACE; closing the tab never reconnects."""
        gone_since = None
        while True:
            time.sleep(1)
            with hub.lock:
                watching, seen = bool(hub.clients), hub.seen_client
            if watching or not seen:  # no page ever opened (e.g. --no-browser): leave it alone
                gone_since = None
                continue
            gone_since = gone_since or time.time()
            if time.time() - gone_since >= PAGE_GONE_GRACE:
                gone_since = None
                stop_stream()

    def run_stream(url, stop):
        publish = lambda e: stop.is_set() or hub.publish(e)  # a replaced stream goes quiet
        status = lambda text: publish({"type": "status", "text": text})
        logged = set()

        def emit(line_id, ja, en, final, stream_time, delay, first_seen):
            parts, romaji = annotate(ja)
            publish({"type": "line", "id": line_id, "ja": ja, "en": en, "parts": parts, "romaji": romaji,
                     "final": final, "stream_time": round(stream_time, 2), "delay": delay,
                     "first_seen": first_seen or time.time()})
            if final and line_id not in logged and not stop.is_set():
                logged.add(line_id)
                log(f"#{line_id}{f' [{delay}s behind]' if delay is not None else ''} {ja} | {en}")

        log(f"Starting: {url}")
        src, headers, live, realtime = url, "", False, args.realtime
        if url.startswith("app:"):  # one program's audio, picked on the page (Windows)
            import app_audio
            import psutil
            try:
                pid = int(url[4:])
                name = psutil.Process(pid).name()
            except (ValueError, psutil.Error):
                return status("error: that program has closed, pick it again")
            publish({"type": "meta", "title": name, "video_id": None, "live": False, "app": True})
            audio = app_audio.open_capture(pid, stop)
            try:
                if args.engine == "soniox":
                    engine.run(args, key, audio, emit, status, log, stop)
                else:
                    engine.run(args, audio, emit, status, log, stop, CACHE)
            finally:
                audio.close()  # ends the capture thread if the engine stopped first
            if not stop.is_set() and not hub.status["text"].startswith("error"):
                status("stream ended")  # the program closed
            return
        if os.path.exists(url):
            publish({"type": "meta", "title": os.path.basename(url), "video_id": None, "live": False})
        else:
            status("finding stream")
            try:
                src, headers, live, title, vid = resolve_stream(url)
            except Exception as e:
                status("error: couldn't open the stream")
                log(f"Couldn't get the stream from YouTube: {e}")
                log("Check the link, and update yt-dlp: python3 -m pip install -U yt-dlp")
                return
            realtime = realtime or not live
            if not live:  # a video: follow the page's play/pause (set up before the page embeds it)
                with session_lock:
                    if session["stop"] is stop:
                        session["playback"] = Playback(stop)
            publish({"type": "meta", "title": title, "video_id": vid, "live": live})
        if stop.is_set():
            return
        proc = start_ffmpeg(src, headers, live, realtime)
        audio = proc.stdout
        pb = session["playback"]
        if pb and pb.stop is stop:
            pb.f = proc.stdout
            audio = pb
        # Killing ffmpeg ends the audio, which makes the engine wind down.
        threading.Thread(target=lambda: (stop.wait(), proc.kill()), daemon=True).start()
        try:
            if args.engine == "soniox":
                engine.run(args, key, audio, emit, status, log, stop)
            else:
                engine.run(args, audio, emit, status, log, stop, CACHE)
        finally:
            proc.kill()
        if stop.is_set():
            return
        if "rejected the API key" in hub.status["text"]:
            KEY_FILE.unlink(missing_ok=True)
            log("Soniox rejected the API key. Check it at https://console.soniox.com and run again to enter it.")
        elif not hub.status["text"].startswith("error"):
            status("stream ended")
        log("Done. Paste another link on the page, or press Ctrl+C to quit.")

    config = {"engine": args.engine, "desktop": args.app, "programs": sys.platform == "win32", "english_only": args.engine == "whisper" and args.english_only}
    server = ThreadingHTTPServer((args.host, args.port), make_handler(hub, config, start, set_playing, stop_stream))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=watch_page, daemon=True).start()
    page = f"http://127.0.0.1:{args.port}/"
    log(f"Subtitle page: {page}")
    if args.host not in ("127.0.0.1", "localhost"):
        addr = args.host if args.host != "0.0.0.0" else lan_ip()
        if addr and not addr.startswith("127."):
            log(f"From other devices: http://{addr}:{args.port}/")
    if args.url:
        start(args.url)
    else:
        hub.publish({"type": "status", "text": "waiting for a link"})
        log("Paste a YouTube link on the page to start.")
    if args.app:
        run_desktop(page)
        if session["stop"]:
            session["stop"].set()
        return
    if not args.no_browser:
        webbrowser.open(page)

    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        if session["stop"]:
            session["stop"].set()
        log("Bye")


if __name__ == "__main__":
    main()

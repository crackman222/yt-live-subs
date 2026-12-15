#!/usr/bin/env python3
"""Live YouTube subtitles: Japanese speech -> Japanese (with furigana/romaji) + English.

  yt-dlp finds the stream's audio -> ffmpeg turns it into 16 kHz mono PCM
  -> engine, picked on the page (providers.py): Soniox or Azure (speech + translation in one),
     Deepgram or OpenAI (speech) + an LLM for the English (translate_llm.py),
     or local mode: Japanese ASR (Whisper / Kotoba-Whisper) + a local LLM
  -> local web page that shows the subtitles live (Server-Sent Events).
"""

import argparse
import bisect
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
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from dotenv import load_dotenv

from providers import PROVIDERS, Settings
from readings import annotate
from translate_llm import LLM_PRESETS

load_dotenv(Path(__file__).resolve().parent / ".env")

SAMPLE_RATE = 16000
CACHE = Path(os.environ.get("YT_LIVE_SUBS_CACHE", Path(__file__).resolve().parent / "models"))  # Whisper models
KEY_FILE = Path.home() / ".cache" / "yt-live-subs" / "soniox_key"  # outside the project, so it never gets shared
STATIC = Path(__file__).resolve().parent / "static"
ASSETS = {"/basecoat.css": "text/css; charset=utf-8", "/basecoat.js": "text/javascript; charset=utf-8",
          "/range.js": "text/javascript; charset=utf-8",
          "/app.css": "text/css; charset=utf-8"}  # served from static/ (Basecoat + our own styles)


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


BYTES_PER_SEC = SAMPLE_RATE * 2
LIVE_FUDGE = 1.0     # live: our audio is read a little after the player's edge sees it (seconds)
PLAYER_STALE = 3.0   # seconds without a report from the page before the player counts as standing still
SEEK_SILENCE = 0.8   # seconds of silence sent on a seek, to end the sentence from before it


class Source:
    """Audio on its way to the engine. Remembers when each part was handed over (wall clock)
    and where it sits in the video, so every subtitle line can be timed against the player."""

    paced = True  # the engine doesn't need to pace this audio itself

    def __init__(self, f, stop, realtime=False):
        self.f = f
        self.stop = stop
        self.realtime = realtime  # never run more than half a second ahead of the clock
        self.lock = threading.Lock()
        self.pos = 0                       # audio bytes handed to the engine
        self.walls = deque(maxlen=40000)   # (audio seconds handed over so far, wall time), about an hour
        self.segs = [(0.0, 0.0, 0)]        # (audio seconds, video seconds, segment no.): a new one on each seek
        self.t0 = None

    def read(self, n):
        if self.realtime:
            self._pace()
        data = self.f.read(n)
        self._took(data)
        return data

    def _pace(self):
        now = time.time()
        if self.t0 is None:
            self.t0 = now - self.pos / BYTES_PER_SEC
        ahead = self.pos / BYTES_PER_SEC - (now - self.t0)
        if ahead > 0.5:  # live HLS arrives in bursts; hand it over at playing speed
            time.sleep(ahead - 0.5)

    def _took(self, data):
        with self.lock:
            self.pos += len(data)
            self.walls.append((self.pos / BYTES_PER_SEC, time.time()))

    def wall_at(self, sec):
        """When the audio at `sec` (seconds since this source started) went to the engine."""
        with self.lock:
            if not self.walls or sec < self.walls[0][0] - 0.2:
                return None
            i = bisect.bisect_left(self.walls, (sec,))
            return self.walls[min(i, len(self.walls) - 1)][1]

    def media_at(self, sec):
        """(video seconds, segment no.) of the audio at `sec`."""
        with self.lock:
            for a, m, n in reversed(self.segs):
                if sec >= a - 0.05:
                    return m + max(0.0, sec - a), n
            a, m, n = self.segs[0]
            return m, n

    def close(self):
        if hasattr(self.f, "close"):
            self.f.close()


class Playback(Source):
    """A normal video in the page's player. The audio goes to the engine a few seconds ahead of
    the player (the lead), so each line is ready before its moment, and the page shows it when the
    player gets there. Pausing holds the audio; seeking restarts it at the new spot."""

    def __init__(self, stop, open_at, lead):
        super().__init__(None, stop)
        self.open_at = open_at           # video seconds -> ffmpeg process
        self.proc = open_at(0.0)
        self.f = self.proc.stdout
        self.player = None               # latest report from the page; False when it has no player
        self.duration = None
        self.created = time.time()
        self.lead = lead
        self.latencies = deque(maxlen=20)
        self.want = None                 # restart here (a seek)
        self.silence = 0                 # bytes of silence still to send before the new spot
        self.next_seg = None
        self.retries = 0
        self.stall = 0                   # reports in a row where the player says "playing" but does not move
        self.last_seek = None            # (wall time, video seconds) of the latest restart

    # -- engine delay, measured as we go
    def note_latency(self, sec):
        if sec is None or sec < 0 or sec > 30:
            return
        self.latencies.append(sec)
        if len(self.latencies) >= 3:
            xs = sorted(self.latencies)
            self.lead = round(min(10.0, max(2.5, xs[int(0.8 * (len(xs) - 1))] + 1.0)), 1)

    # -- the page's player
    def player_now(self):
        p = self.player
        if not p:
            return None
        # The page reports twice a second. If the reports stop (tab in the background, phone
        # asleep, page closed), assume the player is not moving instead of running ahead forever.
        elapsed = min(time.time() - p["wall"], PLAYER_STALE)
        return p["pos"] + (elapsed * p["rate"] if p["playing"] else 0.0)

    def media_now(self):
        if self.silence and self.next_seg is not None:
            return self.next_seg  # restarting: the old segment's numbers no longer mean anything
        a, m, _ = self.segs[-1]
        return m + self.pos / BYTES_PER_SEC - a

    def update(self, pos, playing, rate, duration):
        with self.lock:
            if pos is None:
                self.player = False  # the video can't play on the page: run at playing speed
                return
            if duration:
                self.duration = duration
            now = time.time()
            prev = self.player or None
            predicted = self.player_now()
            moved = True
            if prev:
                gap = now - prev["wall"]
                moved = abs(pos - prev["pos"]) >= 0.3 or gap < 0.3
                # "Playing" but not moving (buffering after a seek, a phone that paused without
                # saying so): after two such reports treat the player as paused.
                if playing and prev["raw"] and gap >= 0.3 and pos - prev["pos"] < 0.25 * gap * (rate or 1.0):
                    self.stall += 1
                else:
                    self.stall = 0
            effective = playing and self.stall < 2
            # A seek is a jump in the player's position. A player that stands still is not one,
            # and neither is the target we have just restarted at.
            if predicted is not None and moved and abs(pos - predicted) > 1.5:
                media = self.media_now()
                recent = self.last_seek and now - self.last_seek[0] < 3 and abs(pos - self.last_seek[1]) < 1.5
                # A small step back into audio we already sent needs nothing; anything else restarts.
                if not recent and not (media - self.lead - 1 <= pos <= media):
                    self.want = pos
                    self.last_seek = (now, pos)
            self.player = {"pos": pos, "wall": now, "playing": effective, "raw": playing, "rate": rate or 1.0}

    def clock(self):
        p = self.player
        if not p:
            return {"type": "clock", "mode": "free"}
        return {"type": "clock", "mode": "video", "pos": round(p["pos"], 3), "now": p["wall"],
                "playing": p["playing"], "rate": p["rate"], "seg": self.segs[-1][2], "lead": self.lead}

    def _reopen(self, pos, gap=True):
        old = self.proc
        self.proc = self.open_at(pos)
        old.kill()
        with self.lock:
            self.f = self.proc.stdout
            self.t0 = None
            if gap:
                # A moment of silence first, so the engine closes the sentence it was hearing
                # instead of gluing its end onto the first words at the new spot.
                self.silence, self.next_seg = int(SEEK_SILENCE * BYTES_PER_SEC) // 2 * 2, pos
            else:
                self.segs.append((self.pos / BYTES_PER_SEC, pos, self.segs[-1][2] + 1))

    def _send_silence(self, n):
        k = min(n, self.silence)
        self.silence -= k
        self._took(b"\0" * k)
        if not self.silence:
            with self.lock:
                self.segs.append((self.pos / BYTES_PER_SEC, self.next_seg, self.segs[-1][2] + 1))
        return b"\0" * k

    def read(self, n):
        while True:
            if self.stop.is_set():
                return b""
            with self.lock:
                want, self.want = self.want, None
            if want is not None:
                log(f"Seek: restarting the audio at {want:.1f}s")
                self._reopen(max(0.0, want))
            if self.silence:
                return self._send_silence(n)
            player = self.player
            if player is None and time.time() - self.created < 10:
                time.sleep(0.05)  # wait for the page's player to start (it begins at 0:00)
                continue
            now = self.player_now()
            if now is not None:
                self.t0 = None
                if self.media_now() >= now + self.lead:
                    time.sleep(0.05)
                    continue
            else:
                self._pace()  # no player to follow: playing speed
            break
        data = self.f.read(n)
        if not data and self.player and not self.stop.is_set() and self.retries < 3 \
                and self.duration and self.media_now() < self.duration - 2:
            # ffmpeg gave up (a long pause can drop YouTube's connection): pick up where we were.
            self.retries += 1
            log("The audio connection dropped, reconnecting")
            self._reopen(self.media_now(), gap=False)
            return self.read(n)
        if data:
            self.retries = 0
        self._took(data)
        return data

    def close(self):
        self.proc.kill()


# ---------------------------------------------------------------- broadcasting

class Hub:
    """Fan-out of subtitle events to every open browser tab (Server-Sent Events)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.clients = []
        self.seen_client = False  # a page has connected at least once
        self.lines = OrderedDict()
        self.meta = None
        self.clock = None  # how the pages time lines: against the player, live edge, or as they come
        self.status = {"type": "status", "text": "starting"}

    def publish(self, event):
        with self.lock:
            if event["type"] == "status":
                self.status = event
            elif event["type"] == "meta":
                self.meta = event
            elif event["type"] == "clock":
                self.clock = event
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
            self.clock = None
            self.status = {"type": "status", "text": "starting"}
            for q in self.clients:
                q.put({"type": "reset"})

    def subscribe(self):
        q = queue.Queue()
        with self.lock:
            self.clients.append(q)
            self.seen_client = True
            for e in [self.status, self.meta, self.clock, *self.lines.values()]:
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

def make_handler(hub, config, start, player_report, stop_stream, settings):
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
            elif path == "/icon":  # a program's icon for the picker: this computer only
                if self.client_address[0] != "127.0.0.1" or sys.platform != "win32":
                    return self._send(b"forbidden", "text/plain", 403)
                import app_audio
                try:
                    png = app_audio.icon_png(int(parse_qs(parsed.query)["pid"][0]))
                except (KeyError, ValueError):
                    png = None
                if not png:
                    return self._send(b"none", "text/plain", 404)
                self._send(png, "image/png")
            elif path == "/config":
                self._send(json.dumps(config()).encode(), "application/json")
            elif path == "/settings":  # which services are set up (never the keys): this computer only
                if self.client_address[0] != "127.0.0.1":
                    return self._send(b"forbidden", "text/plain", 403)
                self._send(json.dumps(settings.public()).encode(), "application/json")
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
            if path not in ("/start", "/player", "/stop", "/settings"):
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
            if path == "/settings":  # keys are saved here, so only this computer may change them
                if self.client_address[0] != "127.0.0.1":
                    return self._send(b"forbidden", "text/plain", 403)
                try:
                    settings.update(body)
                except ValueError as e:
                    return self._send(json.dumps({"error": str(e)}).encode(), "application/json", 400)
                return self._send(json.dumps(settings.public()).encode(), "application/json")
            if path == "/stop":
                stop_stream("stopped \u2014 paste a link to start again")
                return self._send(b"{}", "application/json")
            if path == "/player":
                player_report(body)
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

def run_desktop(page, hub):
    """The page in an app window, plus a see-through, always-on-top window with only the subtitles (PySide6)."""
    try:
        import desktop_qt
    except ImportError as e:
        sys.exit(f"The app window needs PySide6: python -m pip install PySide6  ({e})")
    desktop_qt.run(page, hub)


# ---------------------------------------------------------------- main

def main():
    p = argparse.ArgumentParser(description="Live Japanese YouTube audio -> Japanese + English subtitles")
    p.add_argument("url", nargs="?",
                   help="YouTube URL (live or not), any stream URL, or a local audio/video file. "
                        "Leave it out to paste a link on the page instead.")
    p.add_argument("--engine", choices=list(PROVIDERS), default=None,
                   help="speech engine (default: the one picked on the page, first run soniox). soniox: fast and accurate, "
                        "paid (~$0.18/hour). deepgram, openai, azure: other cloud services, keys in the page settings. "
                        "whisper: free and offline, slower.")
    p.add_argument("--source", default="ja", help="spoken language, default ja")
    p.add_argument("--target", default="en", help="translation language, default en")
    p.add_argument("--realtime", action="store_true", help="read a local file at playback speed")
    p.add_argument("--host", default="127.0.0.1",
                   help="address to listen on (default 127.0.0.1; use 0.0.0.0 for your local network)")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-browser", action="store_true", help="don't open the subtitle page automatically")
    p.add_argument("--app", action="store_true",
                   help="open in its own window instead of the browser, with an always-on-top subtitle overlay "
                        "(needs: pip install PySide6)")
    g = p.add_argument_group("Soniox")
    g.add_argument("--soniox-key", help="API key (or set SONIOX_API_KEY; otherwise you are asked once)")
    g.add_argument("--soniox-model", default="stt-rt-v6")
    g.add_argument("--soniox-url", default=None, help=argparse.SUPPRESS)
    g = p.add_argument_group("Other cloud engines (keys can also be entered on the page)")
    g.add_argument("--deepgram-key", help="or set DEEPGRAM_API_KEY")
    g.add_argument("--openai-key", help="or set OPENAI_API_KEY (also used for OpenAI translation)")
    g.add_argument("--deepgram-url", default=None, help=argparse.SUPPRESS)
    g.add_argument("--azure-key", help="or set AZURE_SPEECH_KEY")
    g.add_argument("--azure-region", default=None, help="your Speech resource's region, e.g. japaneast (or AZURE_SPEECH_REGION)")
    g = p.add_argument_group("Whisper (offline)")
    g.add_argument("--model", default="small", choices=["tiny", "base", "small", "medium", "large-v1", "large-v2", "large-v3", "turbo"])
    g.add_argument("--model-dir", help="Whisper model folder, faster-whisper (model.bin) or an Optimum/Transformers.js ONNX export, "
                   "e.g. Kotoba-Whisper (Japanese only: add --llm for the English line); overrides --model")
    g.add_argument("--english-only", action="store_true", help="skip the Japanese line (about 2x faster; not with --llm)")
    g.add_argument("--device", choices=["cpu", "cuda", "dml"], default="cpu",
                   help="where --model-dir runs: cpu, cuda (NVIDIA GPU), or dml (DirectML, ONNX models on Windows)")
    g.add_argument("--threads", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    g.add_argument("--max-segment", type=float, default=8.0, help="longest speech chunk in seconds")
    g.add_argument("--min-silence", type=float, default=0.35, help="pause (s) that ends a chunk")
    g = p.add_argument_group("Local LLM translation (Whisper engine)")
    g.add_argument("--llm", metavar="MODEL", help="translate the Japanese lines with this LLM, e.g. qwen3:4b in Ollama")
    g.add_argument("--llm-url", default=os.environ.get("LLM_URL", "http://127.0.0.1:11434"),
                   help="Ollama (default http://127.0.0.1:11434) or an OpenAI-compatible server ending in /v1, "
                        "e.g. http://127.0.0.1:8080/v1 for llama-server")
    g.add_argument("--llm-api", choices=["auto", "ollama", "openai"], default="auto",
                   help="auto: openai if the URL ends in /v1, otherwise ollama")
    g.add_argument("--llm-key", default=os.environ.get("LLM_API_KEY"), help="API key, if the server needs one (or set LLM_API_KEY)")
    g.add_argument("--llm-context", type=int, default=3, help="earlier lines sent along for context (default 3)")
    g.add_argument("--llm-gpu", action="store_true",
                   help="let Ollama use the GPU too (default: CPU only, so the GPU stays free for Whisper)")
    args = p.parse_args()

    if not shutil.which("ffmpeg"):
        sys.exit("ffmpeg is not installed or not on PATH. See README.md.")

    settings = Settings()
    if args.llm and args.engine is None:
        args.engine = "whisper"  # --llm alone means local mode: Soniox translates by itself
    if args.llm and args.english_only:
        sys.exit("--llm translates the Japanese line, so it can't be used with --english-only.")
    if args.engine:
        settings.data["engine"] = args.engine  # for this run only; the page can still change it
    for name, v in (("soniox", args.soniox_key), ("deepgram", args.deepgram_key), ("openai", args.openai_key),
                    ("azure", args.azure_key)):
        if v:
            settings.mem_keys[name] = v
    if args.azure_region:
        settings.data["azure_region"] = args.azure_region
    if args.llm:  # command-line LLM: shown on the page as the matching preset
        url = args.llm_url.rstrip("/")
        preset = next((i for i, v in LLM_PRESETS.items() if i != "custom" and v[2].rstrip("/") == url), None)
        if args.llm_api == "anthropic" or "anthropic.com" in url:
            preset = "anthropic"
        elif preset is None:
            preset = "ollama" if args.llm_api == "ollama" or (args.llm_api == "auto" and not url.endswith("/v1")) else "custom"
        settings.data["llm"] = {"preset": preset, "model": args.llm, "url": "" if preset not in ("ollama", "custom") else url}
        if args.llm_key:
            settings.mem_keys[{"openai": "openai", "anthropic": "anthropic", "gemini": "gemini",
                               "openrouter": "openrouter"}.get(preset, "custom")] = args.llm_key

    if settings.data["engine"] == "soniox" and not settings.key("soniox") and sys.stdin.isatty() and not args.engine == "whisper":
        key = soniox_key(args)  # asks once in the terminal; the page can also take the key
        if not key:
            settings.data["engine"] = "whisper"

    hub = Hub()
    session = {"stop": None, "playback": None, "source": None, "live": False}
    session_lock = threading.Lock()

    def start(url):
        """Stop whatever is playing and start `url`."""
        with session_lock:
            if session["stop"]:
                session["stop"].set()
            stop = session["stop"] = threading.Event()
            session["playback"] = session["source"] = None
            session["live"] = False
            hub.reset()
        threading.Thread(target=run_stream, args=(url, stop), daemon=True).start()

    def num(v):
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    def player_report(body):
        """The main page's player, twice a second: where it is, and whether it plays."""
        pb, stop = session["playback"], session["stop"]
        if not stop:
            return
        if not body.get("player"):
            if pb:
                pb.update(None, False, 1, None)
            return hub.publish({"type": "clock", "mode": "free"})
        playing, now = bool(body.get("playing")), time.time()
        if pb:
            pb.update(num(body.get("time")) or 0.0, playing, num(body.get("rate")) or 1.0, num(body.get("duration")))
            hub.publish(pb.clock())
        elif session["live"]:
            behind = num(body.get("behind"))
            if behind is None or not 0 <= behind < 600:
                return hub.publish({"type": "clock", "mode": "free"})
            # The player is `behind` seconds behind the edge, which is where our audio comes from.
            hub.publish({"type": "clock", "mode": "live", "pos": round(now - behind + LIVE_FUDGE, 3), "now": now,
                         "playing": playing, "rate": 1.0, "seg": 0, "behind": round(behind, 1)})

    def stop_stream(text="page closed \u2014 paste a link to start again"):
        """The page is gone or the user pressed Stop: stop the engine so Soniox stops charging."""
        with session_lock:
            stop = session["stop"]
            if not stop:
                return
            session["stop"] = None
            session["playback"] = session["source"] = None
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
        a = settings.for_stream(args)  # the engine, keys and LLM as set on the page right now
        prov = PROVIDERS[a.engine]
        key = settings.engine_key(a.engine)
        if prov["cloud"] and not key:
            log(f"No {prov['label'].split(' (')[0].split(' +')[0]} API key yet: add one in the settings on the page.")
            return status("error: no API key, add one in the settings")
        if prov.get("needs_region") and not a.azure_region:
            return status("error: Azure needs a region, add it in the settings")
        try:
            engine = __import__(prov["module"])
        except ImportError as e:
            log(f"Couldn't load the {a.engine} engine: {e}")
            return status("error: the offline engine needs extra packages" if a.engine == "whisper"
                          else f"error: missing package ({e.name})")
        if a.engine == "soniox":
            a.soniox_url = a.soniox_url or engine.DEFAULT_URL
        run_engine = ((lambda audio: engine.run(a, key, audio, emit, status, log, stop)) if prov["cloud"]
                      else (lambda audio: engine.run(a, audio, emit, status, log, stop, CACHE)))

        def emit(line_id, ja, en, final, stream_time, delay, first_seen, end=None, translating=False):
            """translating: the Japanese is final but the LLM hasn't written the English yet."""
            parts, romaji = annotate(ja)
            ev = {"type": "line", "id": line_id, "ja": ja, "en": en, "parts": parts, "romaji": romaji,
                  "final": final, "stream_time": round(stream_time, 2), "delay": delay,
                  "first_seen": first_seen or time.time(), "seg": 0}
            src = session["source"] if session["stop"] is stop else None
            end = stream_time if end is None else end
            if isinstance(src, Playback):  # timed in video seconds, against the player
                (t, ev["seg"]), (t_end, _) = src.media_at(stream_time), src.media_at(end)
                ev["stream_time"] = round(t, 2)
            elif src:  # timed by when its audio went to the engine (live edge), or shown as it comes
                t, t_end = src.wall_at(stream_time), src.wall_at(end)
            else:
                t = t_end = None
            ev["t"] = None if t is None else round(t, 3)
            ev["t_end"] = None if t_end is None else round(max(t_end, t), 3)
            publish(ev)
            if final and not translating and line_id not in logged and not stop.is_set():
                logged.add(line_id)
                if isinstance(src, Playback):
                    src.note_latency(delay)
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
            publish({"type": "meta", "title": name, "video_id": None, "live": False, "app": True, "pid": pid})
            publish({"type": "clock", "mode": "free"})  # heard as it's captured: show lines as soon as they're ready
            audio = session["source"] = Source(app_audio.open_capture(pid, stop), stop)
            try:
                run_engine(audio)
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
            if stop.is_set():
                return
            if not live:  # a video: the audio follows the page's player (set up before the page embeds it)
                pb = Playback(stop, lambda pos: start_ffmpeg(src, headers, start=pos),
                              lead=3.0 if prov["cloud"] else 6.0)
                with session_lock:
                    if session["stop"] is stop:
                        session["playback"] = session["source"] = pb
            else:
                session["live"] = True
            publish({"type": "meta", "title": title, "video_id": vid, "live": live})
        if stop.is_set():
            return
        pb = session["playback"]
        if pb and pb.stop is stop:
            audio, kill = pb, pb.close
        else:
            proc = start_ffmpeg(src, headers, live, realtime)
            audio, kill = Source(proc.stdout, stop, realtime=prov["cloud"] or realtime or live), proc.kill
            session["source"] = audio
            publish({"type": "clock", "mode": "free"})  # live: the page's player report takes over from here
        # Killing ffmpeg ends the audio, which makes the engine wind down.
        threading.Thread(target=lambda: (stop.wait(), kill()), daemon=True).start()
        try:
            run_engine(audio)
        finally:
            kill()
        if stop.is_set():
            return
        if "rejected the API key" in hub.status["text"]:
            if a.engine != "azure":  # a wrong region looks the same, so keep Azure's key
                settings.forget_key(a.engine)
            log(f"{a.engine} rejected the API key, so it was forgotten. Enter it again in the settings on the page.")
        elif not hub.status["text"].startswith("error"):
            status("stream ended")
        log("Done. Paste another link on the page, or press Ctrl+C to quit.")

    def config():
        a = settings.for_stream(args)
        prov = PROVIDERS[a.engine]
        return {"engine": a.engine, "label": prov["label"].split(" (")[0].split(" +")[0], "cloud": prov["cloud"],
                "rate": prov["rate"], "desktop": args.app, "programs": sys.platform == "win32",
                "english_only": a.engine == "whisper" and args.english_only and not a.llm,
                "llm": a.llm if (a.engine == "whisper" or not prov["translates"]) else None}

    server = ThreadingHTTPServer((args.host, args.port), make_handler(hub, config, start, player_report, stop_stream, settings))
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
        run_desktop(page, hub)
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

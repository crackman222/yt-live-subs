"""Real-world check of automatic subtitle timing, without a browser.

Starts live_subs.py on a YouTube video, then plays the part of the page's player itself
(play, skip ahead, pause, resume, skip back) and measures, for every subtitle line, how
early it reached the app compared with the moment the player gets to it.

  python autosync_test.py [youtube-url]      (default: first link in test-clips.txt)

Uses the Soniox key the app already uses (SONIOX_API_KEY, .env, or the saved key).
Runs about 2.5 minutes of audio (~$0.01 on Soniox).
"""

import json
import os
import statistics
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
PORT = 8799
B = f"http://127.0.0.1:{PORT}"


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    url = sys.argv[1] if len(sys.argv) > 1 else (HERE / "test-clips.txt").read_text().split()[0]
    app = subprocess.Popen([sys.executable, str(HERE / "live_subs.py"), "--no-browser", "--port", str(PORT)],
                           cwd=HERE, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                           encoding="utf-8", errors="replace")
    app_log = []
    threading.Thread(target=lambda: [app_log.append(l.rstrip()) for l in app.stderr], daemon=True).start()
    try:
        run(url, app, app_log)
    finally:
        app.terminate()
        try:
            app.wait(5)
        except subprocess.TimeoutExpired:
            app.kill()
    print("\n--- app log (last 25 lines) ---")
    print("\n".join(app_log[-25:]))


def run(url, app, app_log):
    for _ in range(40):
        try:
            urllib.request.urlopen(B + "/config", timeout=1).read()
            break
        except OSError:
            if app.poll() is not None:
                sys.exit("live_subs.py quit:\n" + "\n".join(app_log))
            time.sleep(0.5)
    events = []

    def sse():
        while app.poll() is None:
            try:
                for raw in urllib.request.urlopen(B + "/events"):
                    raw = raw.decode("utf-8").strip()
                    if raw.startswith("data: "):
                        events.append((time.time(), json.loads(raw[6:])))
            except OSError:
                time.sleep(0.5)

    threading.Thread(target=sse, daemon=True).start()

    def post(path, body):
        req = urllib.request.Request(B + path, json.dumps(body).encode(), {"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=5).read()

    import yt_dlp
    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True}) as ydl:
        duration = ydl.extract_info(url, download=False).get("duration") or 0
    print(f"Testing {url} ({duration:.0f}s long)")
    post("/start", {"url": url})
    t_start = time.time()
    meta = None
    while time.time() - t_start < 60 and not meta:
        meta = next((e for _, e in events if e["type"] == "meta"), None)
        time.sleep(0.2)
    if not meta:
        sys.exit("The app never opened the video. Last status: " +
                 str([e for _, e in events if e["type"] == "status"][-1:]))
    live = meta.get("live")
    print(f"Opened: {meta.get('title')} ({'LIVE' if live else 'video'})")

    player = {"pos": 0.0, "playing": True, "wall": time.time()}
    plog = []

    def now_pos():
        return player["pos"] + ((time.time() - player["wall"]) if player["playing"] else 0)

    def setp(pos=None, playing=None):
        player["pos"] = now_pos() if pos is None else pos
        player["wall"] = time.time()
        if playing is not None:
            player["playing"] = playing

    def play(sec, behind=None):
        end = time.time() + sec
        while time.time() < end:
            p = now_pos()
            plog.append((time.time(), p))
            body = {"player": True, "time": p, "duration": duration or None, "rate": 1, "playing": player["playing"]}
            if behind is not None:
                body["behind"] = behind
            post("/player", body)
            time.sleep(0.5)

    if live:
        # Pretend the player sits 8 s behind the live edge, and check lines are held about that long.
        print("Live: simulating a player 8 s behind the edge for 60 s")
        play(60, behind=8.0)
        lines = {}
        for w, e in events:
            if e["type"] == "line" and e.get("t") is not None and e["id"] not in lines:
                lines[e["id"]] = (w, e)
        holds = [round(e["t"] + 8.0 - 1.0 - w, 2) for w, e in lines.values()]
        print("Seconds each line waited before showing (want > 0):", holds)
        return

    ahead = max(45.0, min(120.0, duration - 45)) if duration else 120.0
    back = max(5.0, ahead / 2)
    steps = [("play from 0:00", None, True, 30), (f"skip ahead to {ahead:.0f}s", ahead, True, 20),
             ("pause", None, False, 6), ("resume", None, True, 12), (f"skip back to {back:.0f}s", back, True, 20)]
    marks = []
    for name, pos, playing, sec in steps:
        print(f"  {name} ({sec}s)")
        setp(pos, playing)
        marks.append((time.time(), name))
        play(sec)

    def pos_at(t):
        best = None
        for w, p in plog:
            if w <= t:
                best = (w, p)
        if not best:
            return None
        nxt = next((p for w, p in plog if w > t), None)
        moving = nxt is not None and nxt > best[1] + 0.1
        return best[1] + ((t - best[0]) if moving else 0)

    first, final = {}, {}
    for w, e in events:
        if e["type"] != "line" or e.get("t") is None:
            continue
        first.setdefault(e["id"], (w, e))
        if e["final"]:
            final.setdefault(e["id"], (w, e))
    clocks = [e for _, e in events if e["type"] == "clock" and e.get("mode") == "video"]
    leads = sorted({c["lead"] for c in clocks}, key=[c["lead"] for c in clocks].index)

    print(f"\n{'line':>4} {'seg':>3} {'at':>7} {'early':>6} {'done':>6}  text")
    early, done = [], []
    for i, (w, e) in sorted(first.items()):
        p = pos_at(w)
        if p is None:
            continue
        fe = final.get(i)
        ex = round(e["t"] - p, 2)
        dx = None
        if fe:
            fp = pos_at(fe[0])
            dx = round(fe[1]["t_end"] - fp, 2) if fp is not None else None
        early.append(ex)
        if dx is not None:
            done.append(dx)
        print(f"{i:>4} {e['seg']:>3} {e['t']:>7.1f} {ex:>6} {str(dx):>6}  {(fe or (w, e))[1]['ja'][:30]} | {(fe or (w, e))[1]['en'][:40]}")
    print("\nearly = seconds before the player reaches the line's start that it first arrived (want >= 0)")
    print("done  = seconds before the player reaches the line's end that it was complete with English (want >= 0)")
    if early:
        print(f"\nLines: {len(early)}.  Arrived on time: {sum(x >= 0 for x in early)}/{len(early)}, "
              f"median {statistics.median(early):.2f}s early, worst {min(early):.2f}s.")
    if done:
        print(f"Complete with English by the end of the line: {sum(x >= 0 for x in done)}/{len(done)}, "
              f"median {statistics.median(done):.2f}s, worst {min(done):.2f}s.")
    print(f"Head start (lead) over time: {leads}")
    print("Measured engine delays:", [e["delay"] for _, e in final.values() if e.get("delay") is not None][:30])


if __name__ == "__main__":
    main()

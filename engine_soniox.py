"""Soniox real-time speech translation engine.

One WebSocket stream gives both the Japanese transcript and the English translation,
token by token, with provisional ("non-final") tokens that get corrected as more
audio arrives. Protocol: https://soniox.com/docs/stt/rt/real-time-translation
"""

import json
import re
import threading
import time

from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

DEFAULT_URL = "wss://stt-rt.soniox.com/transcribe-websocket"
BYTES_PER_SEC = 16000 * 2  # 16 kHz, 16-bit mono
TERMINAL = re.compile(r"[.?!。？！]\s*[\"')\]]?\s*$")


class Assembler:
    """Turns the Soniox token stream into subtitle lines (one line per spoken sentence).

    Japanese tokens go into the "open" line until Soniox marks an endpoint (<end>).
    English tokens arrive a little later; they fill the oldest line still waiting for
    its translation and move on once that translation ends a sentence.
    """

    def __init__(self):
        self.lines = {}
        self.next_id = 1
        self.ja_idx = self._new()
        self.en_idx = self.ja_idx
        self.partial_ids = set()

    def _new(self):
        i = self.next_id
        self.next_id += 1
        self.lines[i] = {"ja": "", "en": "", "ja_p": "", "en_p": "", "closed": False,
                         "en_done": False, "translatable": False,
                         "start_ms": None, "start_final": None, "end_ms": None, "first_seen": None}
        return i

    def feed(self, tokens, offset_ms=0):
        """Apply one Soniox message. Returns the ids of lines that changed."""
        changed = set(self.partial_ids)
        for i in self.partial_ids:
            self.lines[i]["ja_p"] = self.lines[i]["en_p"] = ""
        self.partial_ids = set()

        for t in tokens:
            text = t.get("text", "")
            is_tr = t.get("translation_status") == "translation"
            if text == "<fin>":
                continue
            if text == "<end>":
                if t.get("is_final", True):
                    self._close_ja(changed)
                continue
            if not is_tr and t.get("start_ms") is not None:
                ln = self.lines[self.ja_idx]
                # Set from the first word heard, even a provisional one, so a line has its time
                # (and the page can place it against the video) as soon as it appears.
                if ln["start_ms"] is None or (t.get("is_final") and ln["start_final"] is False):
                    ln["start_ms"] = t["start_ms"] + offset_ms
                    ln["start_final"] = bool(t.get("is_final"))
            if not t.get("is_final"):
                i = self.en_idx if is_tr else self.ja_idx
                self.lines[i]["en_p" if is_tr else "ja_p"] += text
                self.partial_ids.add(i)
                changed.add(i)
                continue
            if is_tr:
                line = self.lines[self.en_idx]
                line["en"] += text
                changed.add(self.en_idx)
                self._advance_en()
            else:
                line = self.lines[self.ja_idx]
                line["ja"] += text
                # "none" is spoken text that Soniox did not translate (usually English,
                # the target language). If it is all a line contains, no translation
                # will ever arrive for it, and it must not hold up the next line's English.
                if t.get("translation_status") != "none":
                    line["translatable"] = True
                if t.get("end_ms") is not None:
                    line["end_ms"] = t["end_ms"] + offset_ms
                changed.add(self.ja_idx)

        for i in changed:
            if self.lines[i]["first_seen"] is None and (self.lines[i]["ja"] or self.lines[i]["ja_p"]):
                self.lines[i]["first_seen"] = time.time()
        return sorted(i for i in changed if self.text(i)[0] or self.text(i)[1])

    def _close_ja(self, changed):
        line = self.lines[self.ja_idx]
        if not line["ja"].strip():
            return
        line["closed"] = True
        if not line["translatable"]:
            line["en_done"] = True  # nothing to translate: don't wait for English
        changed.add(self.ja_idx)
        self.ja_idx = self._new()
        # The translation often finishes before <end> arrives: move on now, or the next
        # sentence's English lands on this line.
        self._advance_en()

    def _advance_en(self):
        while self.en_idx < self.ja_idx:
            line = self.lines[self.en_idx]
            if not line["closed"]:
                break
            if not (line["en_done"] or TERMINAL.search(line["en"])):
                break
            line["en_done"] = True
            self.en_idx += 1

    def close_all(self):
        """End of stream: everything is final."""
        for line in self.lines.values():
            line["closed"] = line["en_done"] = True
            line["ja_p"] = line["en_p"] = ""
        return [i for i in self.lines if self.text(i)[0] or self.text(i)[1]]

    def text(self, i):
        line = self.lines[i]
        return (line["ja"] + line["ja_p"]).strip(), (line["en"] + line["en_p"]).strip()

    def is_final(self, i):
        line = self.lines[i]
        return line["closed"] and (line["en_done"] or i < self.en_idx) and not line["ja_p"] and not line["en_p"]


def run(args, key, audio, emit, status, log, stop):
    """Stream `audio` (a file-like object of 16 kHz s16le PCM) to Soniox until it ends.

    emit(line_id, ja, en, final, stream_time, delay, first_seen, end=...) is called for every change.
    stream_time and end are seconds of audio since the start; delay is how long after its last
    audio went out the line arrived. An `audio` with `paced` set paces itself, and its wall_at(sec)
    says when the audio at `sec` was handed over.
    """
    paced = getattr(audio, "paced", False)
    wall_at = getattr(audio, "wall_at", None)
    asm = Assembler()
    sent_bytes = 0          # audio bytes sent over all sessions
    t0 = None               # wall-clock time when the first byte was sent
    eof = threading.Event()
    attempts = 0

    while not stop.is_set():
        session_start_ms = sent_bytes * 1000 // BYTES_PER_SEC
        try:
            ws = connect(args.soniox_url, max_size=None, open_timeout=15)
        except Exception as e:
            attempts += 1
            log(f"Could not connect to Soniox: {e}")
            if attempts > 5:
                status("error: can't reach Soniox")
                return
            time.sleep(min(30, 2 ** attempts))
            continue
        config = {
            "api_key": key,
            "model": args.soniox_model,
            "audio_format": "pcm_s16le",
            "sample_rate": 16000,
            "num_channels": 1,
            "language_hints": [args.source],
            "language_hints_strict": True,
            "enable_endpoint_detection": True,
            "translation": {"type": "one_way", "target_language": args.target},
        }
        ws.send(json.dumps(config))
        status("listening")
        log(f"Connected to Soniox ({args.soniox_model}), translating {args.source} -> {args.target}")

        session_done = threading.Event()
        last_send = [time.time()]

        def keepalive():
            # While the video is paused no audio is sent, and Soniox ends a stream after 20 s without messages.
            while not session_done.wait(5):
                if time.time() - last_send[0] > 8:
                    try:
                        ws.send(json.dumps({"type": "keepalive"}))
                        last_send[0] = time.time()
                    except ConnectionClosed:
                        return

        def sender():
            nonlocal sent_bytes, t0
            chunk = BYTES_PER_SEC // 10  # 100 ms
            try:
                while not stop.is_set() and not session_done.is_set():
                    waited = time.time()
                    data = audio.read(chunk)
                    waited = time.time() - waited
                    if t0 is not None and waited > 1:
                        t0 += waited  # video paused (or the source stalled): not part of the delay
                    if not data:
                        eof.set()
                        ws.send("")  # tell Soniox the audio is over; it finalizes and closes
                        return
                    if t0 is None:
                        t0 = time.time()
                    # Never run ahead of real time (live HLS arrives in bursts), unless the source paces
                    # itself (a video sent a few seconds ahead of its player).
                    ahead = (sent_bytes / BYTES_PER_SEC) - (time.time() - t0)
                    if ahead > 0.5 and not paced:
                        time.sleep(ahead - 0.5)
                    ws.send(data)
                    sent_bytes += len(data)
                    last_send[0] = time.time()
                if stop.is_set():
                    ws.close()  # replaced or quitting: unblock the receive loop
            except ConnectionClosed:
                pass

        th = threading.Thread(target=sender, daemon=True)
        th.start()
        threading.Thread(target=keepalive, daemon=True).start()
        error = None
        try:
            for raw in ws:
                msg = json.loads(raw)
                attempts = 0
                if msg.get("error_code") or msg.get("error_message"):
                    error = f"{msg.get('error_code')}: {msg.get('error_message')}"
                    break
                ids = asm.feed(msg.get("tokens", []), session_start_ms)
                for i in ids:
                    ja, en = asm.text(i)
                    line = asm.lines[i]
                    final = asm.is_final(i)
                    delay = None
                    if line["closed"] and line["end_ms"] is not None and t0:
                        sent = wall_at(line["end_ms"] / 1000) if wall_at else t0 + line["end_ms"] / 1000
                        delay = round(time.time() - sent, 2) if sent else None
                    end = (line["end_ms"] if line["end_ms"] is not None else line["start_ms"] or 0) / 1000
                    emit(i, ja, en, final, (line["start_ms"] or 0) / 1000, delay, line["first_seen"], end=end)
                if msg.get("finished"):
                    break
        except ConnectionClosed as e:
            error = error or f"connection closed ({e.code})"
        finally:
            session_done.set()
            try:
                ws.close()
            except Exception:
                pass
            th.join(timeout=2)

        if stop.is_set() or (eof.is_set() and not error):
            break
        if error:
            log(f"Soniox error: {error}")
            if "401" in error or "auth" in error.lower() or "api key" in error.lower():
                status("error: Soniox rejected the API key")
                return
            attempts += 1
            if attempts > 5:
                status(f"error: {error}")
                return
            status("reconnecting")
            time.sleep(min(30, 2 ** attempts))
            # Lines still waiting on Soniox from the dropped session will never finish.
            asm._close_ja(set())
            asm.en_idx = asm.ja_idx

    for i in asm.close_all():
        ja, en = asm.text(i)
        line = asm.lines[i]
        end = (line["end_ms"] if line["end_ms"] is not None else line["start_ms"] or 0) / 1000
        emit(i, ja, en, True, (line["start_ms"] or 0) / 1000, None, line["first_seen"], end=end)

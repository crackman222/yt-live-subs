"""OpenAI realtime transcription (gpt-4o-transcribe and friends). It only transcribes, so the English
line comes from the translation LLM chosen in the settings.

Protocol: https://developers.openai.com/api/docs/guides/realtime-transcription
A WebSocket at /v1/realtime?intent=transcription takes base64 PCM16 at 24 kHz and answers with
transcription deltas and a completed transcript per speech turn (server-side voice detection).
OpenAI changes this API often (beta -> GA), so the model and URL can be overridden.
"""

import base64
import json
import sys
import threading
import time
from array import array

from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

from engine_common import Lines, Pump, delay_of

DEFAULT_URL = "wss://api.openai.com/v1/realtime?intent=transcription"


class Resampler:
    """16 kHz -> 24 kHz s16le by linear interpolation (the realtime API wants 24 kHz)."""

    def __init__(self):
        self.carry = array("h")
        self.t = 0.0

    def feed(self, data):
        new = array("h")
        new.frombytes(data[: len(data) // 2 * 2])
        if sys.byteorder == "big":
            new.byteswap()
        s, t, out = self.carry + new, self.t, array("h")
        while t + 1 < len(s):
            i = int(t)
            out.append(int(s[i] + (s[i + 1] - s[i]) * (t - i)))
            t += 2 / 3  # 16000 / 24000
        i = int(t)
        self.carry, self.t = s[i:], t - i
        if sys.byteorder == "big":
            out.byteswap()
        return out.tobytes()


def session_update(args):
    return {"type": "session.update", "session": {
        "type": "transcription",
        "audio": {"input": {
            "format": {"type": "audio/pcm", "rate": 24000},
            "transcription": {"model": args.openai_model, "language": args.source},
            "turn_detection": {"type": "server_vad", "silence_duration_ms": 500},
        }}}}


def run(args, key, audio, emit, status, log, stop):
    lines = Lines(args, emit, log, stop)
    url = getattr(args, "openai_url", None) or DEFAULT_URL
    offset, attempts = 0.0, 0
    try:
        while not stop.is_set():
            try:
                ws = connect(url, additional_headers={"Authorization": f"Bearer {key}"}, max_size=None, open_timeout=15)
            except Exception as e:
                if "401" in str(e) or "403" in str(e):
                    return status("error: OpenAI rejected the API key")
                attempts += 1
                log(f"Could not connect to OpenAI: {e}")
                if attempts > 5:
                    return status("error: can't reach OpenAI")
                time.sleep(min(30, 2 ** attempts))
                continue
            ws.send(json.dumps(session_update(args)))
            status("listening")
            log(f"Connected to OpenAI realtime ({args.openai_model}), transcribing {args.source}")
            session_done = threading.Event()
            rs = Resampler()

            def send(data):
                ws.send(json.dumps({"type": "input_audio_buffer.append",
                                    "audio": base64.b64encode(rs.feed(data)).decode()}))

            pump = Pump(audio, send, stop, session_done)  # no eof message: closing ends the session

            def sender():
                try:
                    pump.run()
                    if pump.eof:
                        # Let the last turn finish: commit what is buffered, then give OpenAI a moment.
                        ws.send(json.dumps({"type": "input_audio_buffer.commit"}))
                        session_done.wait(3)
                    if stop.is_set() or pump.eof:
                        ws.close()
                except (ConnectionClosed, Exception):
                    pass

            threading.Thread(target=sender, daemon=True).start()
            items = {}  # item_id -> {"id", "text", "start", "end"}
            error = None

            def item(iid):
                if iid not in items:
                    items[iid] = {"id": lines.new_id(), "text": "", "start": None, "end": None}
                return items[iid]

            try:
                for raw in ws:
                    msg = json.loads(raw)
                    attempts = 0
                    kind = msg.get("type", "")
                    if kind == "error":
                        e = msg.get("error") or {}
                        error = f"{e.get('code') or ''} {e.get('message') or ''}".strip() or "error"
                        break
                    iid = msg.get("item_id")
                    if kind == "input_audio_buffer.speech_started" and iid:
                        item(iid)["start"] = offset + msg.get("audio_start_ms", 0) / 1000
                    elif kind == "input_audio_buffer.speech_stopped" and iid:
                        item(iid)["end"] = offset + msg.get("audio_end_ms", 0) / 1000
                    elif kind.endswith("input_audio_transcription.delta") and iid:
                        it = item(iid)
                        it["text"] += msg.get("delta", "")
                        now = offset + pump.seconds()
                        lines.show(it["id"], it["text"].strip(), it["start"] if it["start"] is not None else now - 1,
                                   it["end"] if it["end"] is not None else now)
                    elif kind.endswith("input_audio_transcription.completed") and iid:
                        it = item(iid)
                        now = offset + pump.seconds()
                        start = it["start"] if it["start"] is not None else max(0.0, now - 2)
                        end = it["end"] if it["end"] is not None else now
                        lines.close(it["id"], (msg.get("transcript") or it["text"]).strip(), start, end,
                                    delay_of(audio, pump.t0, end))
                        items.pop(iid, None)
                    elif kind.endswith("input_audio_transcription.failed"):
                        log(f"OpenAI could not transcribe one turn: {(msg.get('error') or {}).get('message')}")
            except ConnectionClosed as e:
                error = error or (f"connection closed ({e.code})" if e.code not in (1000, 1001) else None)
            finally:
                session_done.set()
                try:
                    ws.close()
                except Exception:
                    pass
            offset += pump.seconds()
            if stop.is_set() or (pump.eof and not error):
                break
            if error:
                log(f"OpenAI error: {error}")
                if any(w in error.lower() for w in ("invalid_api_key", "incorrect api key", "401", "authentication")):
                    return status("error: OpenAI rejected the API key")
                attempts += 1
                if attempts > 5:
                    return status(f"error: {error}")
                status("reconnecting")
                time.sleep(min(30, 2 ** attempts))
    finally:
        lines.finish()

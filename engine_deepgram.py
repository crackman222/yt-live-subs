"""Deepgram Nova-3 live transcription. Deepgram only transcribes, so the English line comes from
the translation LLM chosen in the settings (translate_llm.py).

Protocol: https://developers.deepgram.com/reference/speech-to-text/listen-streaming
One WebSocket, raw 16 kHz PCM in, "Results" messages out. is_final=false results are provisional;
speech_final (or an UtteranceEnd message) marks the end of what the speaker said.
"""

import json
import re
import threading
import time
from urllib.parse import urlencode

from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

from engine_common import Lines, Pump, delay_of

DEFAULT_URL = "wss://api.deepgram.com/v1/listen"
SENTENCE_END = re.compile(r"[。？！?!]\s*$")
CJK_GAP = re.compile(r"(?<=[^\x00-\x7f]) (?=[^\x00-\x7f])")


def tidy(text):
    """Deepgram can put spaces between Japanese words; Japanese is written without them."""
    return CJK_GAP.sub("", text.strip())


def query(args):
    return urlencode({
        "model": args.deepgram_model, "language": args.source, "encoding": "linear16", "sample_rate": 16000,
        "channels": 1, "interim_results": "true", "endpointing": 300, "utterance_end_ms": 1000,
        "smart_format": "true", "punctuate": "true"})


def run(args, key, audio, emit, status, log, stop):
    lines = Lines(args, emit, log, stop)
    url = getattr(args, "deepgram_url", None) or DEFAULT_URL
    offset = 0.0            # seconds of audio sent in earlier connections
    attempts = 0
    t0_box = [None]
    try:
        while not stop.is_set():
            try:
                ws = connect(f"{url}?{query(args)}", additional_headers={"Authorization": f"Token {key}"},
                             max_size=None, open_timeout=15)
            except Exception as e:
                if "401" in str(e) or "403" in str(e):
                    log(f"Deepgram error: {e}")
                    return status("error: Deepgram rejected the API key")
                attempts += 1
                log(f"Could not connect to Deepgram: {e}")
                if attempts > 5:
                    return status("error: can't reach Deepgram")
                time.sleep(min(30, 2 ** attempts))
                continue
            status("listening")
            log(f"Connected to Deepgram ({args.deepgram_model}), transcribing {args.source}")
            session_done = threading.Event()

            def send(data):
                ws.send(data)

            def on_eof():
                ws.send(json.dumps({"type": "CloseStream"}))  # Deepgram finishes what it has, then closes

            pump = Pump(audio, send, stop, session_done, on_eof)

            def sender():
                try:
                    pump.run()
                    if stop.is_set():
                        ws.close()
                except ConnectionClosed:
                    pass

            def keepalive():
                # Deepgram closes a stream after 10 s without audio (a paused video sends none).
                while not session_done.wait(4):
                    if time.time() - pump.last_send > 6:
                        try:
                            ws.send(json.dumps({"type": "KeepAlive"}))
                            pump.last_send = time.time()
                        except ConnectionClosed:
                            return

            threading.Thread(target=sender, daemon=True).start()
            threading.Thread(target=keepalive, daemon=True).start()
            cur = {"id": None, "text": "", "start": None, "end": 0.0}

            def close_line():
                if cur["id"] is not None and cur["text"]:
                    lines.close(cur["id"], cur["text"], cur["start"], cur["end"],
                                delay_of(audio, t0_box[0] or pump.t0, cur["end"]))
                cur.update(id=None, text="", start=None)

            error = None
            try:
                for raw in ws:
                    msg = json.loads(raw)
                    attempts = 0
                    t0_box[0] = pump.t0 or t0_box[0]
                    kind = msg.get("type")
                    if kind == "Error" or msg.get("err_code"):
                        error = f"{msg.get('err_code') or ''} {msg.get('err_msg') or msg.get('description') or ''}".strip()
                        break
                    if kind == "UtteranceEnd":
                        close_line()
                        continue
                    if kind != "Results":
                        continue
                    alt = ((msg.get("channel") or {}).get("alternatives") or [{}])[0]
                    text = tidy(alt.get("transcript", ""))
                    words = alt.get("words") or []
                    if text:
                        if cur["id"] is None:
                            cur["id"] = lines.new_id()
                        t_start = offset + (words[0]["start"] if words else msg.get("start", 0.0))
                        t_end = offset + (words[-1]["end"] if words else msg.get("start", 0.0) + msg.get("duration", 0.0))
                        if cur["start"] is None:
                            cur["start"] = t_start
                        cur["end"] = max(cur["end"], t_end)
                        if msg.get("is_final"):
                            cur["text"] += text
                            lines.show(cur["id"], cur["text"], cur["start"], cur["end"])
                        else:
                            lines.show(cur["id"], cur["text"] + text, cur["start"], cur["end"])
                    if msg.get("is_final") and (msg.get("speech_final") or SENTENCE_END.search(cur["text"])):
                        close_line()
            except ConnectionClosed as e:
                error = error or (f"connection closed ({e.code})" if e.code not in (1000, 1001) else None)
            finally:
                session_done.set()
                try:
                    ws.close()
                except Exception:
                    pass
            close_line()
            offset += pump.seconds()
            if stop.is_set() or (pump.eof and not error):
                break
            if error:
                log(f"Deepgram error: {error}")
                if any(w in error.lower() for w in ("auth", "401", "403", "credentials")):
                    return status("error: Deepgram rejected the API key")
                attempts += 1
                if attempts > 5:
                    return status(f"error: {error}")
                status("reconnecting")
                time.sleep(min(30, 2 ** attempts))
    finally:
        lines.finish()

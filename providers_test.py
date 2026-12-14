"""Tests for the pluggable speech providers, against fake servers built from each service's documented
protocol (nothing here talks to a real service). Run: python providers_test.py"""
import base64, json, os, sys, tempfile, threading, time, types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from websockets.sync.server import serve

CHUNK = 3200  # 100 ms of 16 kHz s16le


class Audio:
    """n chunks of audio, handed over as fast as asked for (it says it paces itself)."""
    paced = True
    def __init__(self, n): self.n = n; self.i = 0
    def read(self, k):
        if self.i >= self.n: return b""
        self.i += 1; return b"\x01\x00" * (k // 2)


def ns(**kw):
    d = dict(source="ja", target="en", deepgram_model="nova-3", openai_model="gpt-4o-transcribe", llm=None, llm_url="",
             llm_api="auto", llm_key=None, llm_context=3, llm_gpu=False, azure_region="japaneast")
    d.update(kw); return types.SimpleNamespace(**d)


class Collect:
    def __init__(self): self.ev, self.logs, self.statuses = [], [], []
    def emit(self, i, ja, en, final, st, delay, seen, end=None, translating=False):
        self.ev.append(dict(id=i, ja=ja, en=en, final=final, start=st, end=end, delay=delay, translating=translating))
    def log(self, *a): self.logs.append(" ".join(map(str, a)))
    def status(self, t): self.statuses.append(t)
    def last(self, i): return [e for e in self.ev if e["id"] == i][-1]


# ---- a fake translation LLM (OpenAI-style, Anthropic-style, Ollama-style), recording what it was sent
SEEN = []
class LLM(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _json(self, obj, code=200):
        b = json.dumps(obj).encode(); self.send_response(code)
        self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        SEEN.append(("GET", self.path, {k.lower(): v for k, v in self.headers.items()}, None))
        if self.path == "/v1/models" and self.headers.get("x-api-key"):
            return self._json({"data": []}) if self.headers["x-api-key"] == "sk-ant-ok" else self._json({"error": "bad"}, 401)
        self._json({"data": []})
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN.append(("POST", self.path, {k.lower(): v for k, v in self.headers.items()}, body))
        last = body["messages"][-1]["content"]
        if self.path == "/v1/messages":
            return self._json({"content": [{"type": "text", "text": f"CLAUDE[{last}]"}]})
        if self.path == "/strict/v1/chat/completions":  # a newer OpenAI model: no max_tokens / temperature
            if "max_tokens" in body or "temperature" in body:
                return self._json({"error": {"message": "Unsupported parameter: 'max_tokens'"}}, 400)
            return self._json({"choices": [{"message": {"content": f"STRICT[{last}]"}}]})
        self._json({"choices": [{"message": {"content": f"EN[{last}]"}}]})
llm_srv = ThreadingHTTPServer(("127.0.0.1", 0), LLM); threading.Thread(target=llm_srv.serve_forever, daemon=True).start()
LLM_URL = f"http://127.0.0.1:{llm_srv.server_address[1]}"

# ---------------------------------------------------------------- translate_llm: Anthropic, OpenAI quirks
from translate_llm import LLMTranslator, LLM_PRESETS
t = LLMTranslator("claude-haiku-4-5", url=LLM_URL, api="anthropic", key="sk-ant-ok", context=2)
assert t.check() is None and t.translate("猫") == "CLAUDE[猫]"
m, path, hdr, body = SEEN[-1]
assert path == "/v1/messages" and hdr["x-api-key"] == "sk-ant-ok" and hdr["anthropic-version"] == "2023-06-01"
assert "authorization" not in hdr and body["system"].startswith("You translate") and body["messages"] == [{"role": "user", "content": "猫"}]
t.translate("犬"); assert [m_["role"] for m_ in SEEN[-1][3]["messages"]] == ["user", "assistant", "user"]
assert LLMTranslator("x", url=LLM_URL, api="anthropic", key="wrong").check().endswith("rejected the API key")
assert LLMTranslator("x", url="https://api.anthropic.com/v1").api == "anthropic" and \
    LLMTranslator("x", url="https://api.anthropic.com").base == "https://api.anthropic.com"
g = LLMTranslator("gemini-2.5-flash", url=LLM_PRESETS["gemini"][2], api="openai", key="k")
assert g.api == "openai" and g.base == LLM_PRESETS["gemini"][2]
s = LLMTranslator("gpt-5-mini", url=LLM_URL + "/strict/v1", api="openai", key="k")
assert s.translate("鳥") == "STRICT[鳥]"
assert "max_completion_tokens" in SEEN[-1][3] and "temperature" not in SEEN[-1][3]
print("translator presets ok")

# ---------------------------------------------------------------- providers.Settings
from providers import Settings, PROVIDERS
tmp = Path(tempfile.mkdtemp())
for v in ("SONIOX_API_KEY", "DEEPGRAM_API_KEY", "OPENAI_API_KEY", "AZURE_SPEECH_KEY", "ANTHROPIC_API_KEY"): os.environ.pop(v, None)
st = Settings(tmp / "settings.json", tmp / "keys")
assert st.data["engine"] == "soniox" and not st.key("deepgram")
st.update({"engine": "deepgram", "keys": {"deepgram": "dg-secret", "anthropic": "sk-ant-secret"},
           "llm": {"preset": "anthropic", "model": "claude-haiku-4-5"}, "deepgram_model": "nova-3"})
pub = json.dumps(st.public())
assert "dg-secret" not in pub and "sk-ant-secret" not in pub
assert next(p for p in st.public()["providers"] if p["id"] == "deepgram")["has_key"] is True and st.public()["llm"]["has_key"] is True
if os.name != "nt": assert oct((tmp / "keys" / "deepgram_key").stat().st_mode & 0o777) == "0o600"
st2 = Settings(tmp / "settings.json", tmp / "keys")  # survives a restart
a = st2.for_stream(types.SimpleNamespace(llm_gpu=False, source="ja"))
assert a.engine == "deepgram" and a.llm == "claude-haiku-4-5" and a.llm_api == "anthropic" and a.llm_key == "sk-ant-secret"
assert a.llm_url == "https://api.anthropic.com"
st2.update({"llm": {"preset": "gemini", "model": "gemini-2.5-flash"}}); a = st2.for_stream(types.SimpleNamespace(llm_gpu=False))
assert a.llm_api == "openai" and "generativelanguage" in a.llm_url and a.llm_key is None
for bad in ({"engine": "nope"}, {"llm": {"preset": "x"}}, {"llm": {"url": "file:///etc"}}, {"keys": {"deepgram": "a\nb"}},
            {"keys": {"../evil": "x"}}):
    try: st2.update(bad); raise SystemExit(f"accepted {bad}")
    except ValueError: pass
st2.update({"forget": ["deepgram"]}); assert not st2.key("deepgram") and not (tmp / "keys" / "deepgram_key").exists()
os.environ["OPENAI_API_KEY"] = "sk-env"; assert st2.key("openai") == "sk-env"; del os.environ["OPENAI_API_KEY"]
print("settings ok")

# ---------------------------------------------------------------- Deepgram (fake server)
import engine_deepgram
dg_seen = {}
def dg_result(text, final, speech_final=False, start=0.0, dur=1.0):
    words = [{"word": text, "start": start, "end": start + dur, "confidence": .9}]
    return json.dumps({"type": "Results", "start": start, "duration": dur, "is_final": final, "speech_final": speech_final,
                       "channel": {"alternatives": [{"transcript": text, "words": words}]}})
def dg_handler(ws):
    dg_seen["auth"] = ws.request.headers.get("Authorization"); dg_seen["path"] = ws.request.path
    n = 0
    script = {5: dg_result("今日は", False, start=0.2), 10: dg_result("今日は いい", True, start=0.2, dur=1.0),
              14: dg_result("天気ですね", False, start=1.3),
              18: dg_result("天気ですね。", True, True, start=1.3, dur=0.9),
              25: dg_result("さようなら", True, False, start=2.4), 26: json.dumps({"type": "UtteranceEnd", "last_word_end": 3.0})}
    for m in ws:
        if isinstance(m, bytes):
            n += 1; dg_seen["bytes"] = dg_seen.get("bytes", 0) + len(m)
            if n in script: ws.send(script[n])
        else:
            dg_seen.setdefault("text", []).append(json.loads(m)["type"])
            if json.loads(m)["type"] == "CloseStream": return
dg_srv = serve(dg_handler, "127.0.0.1", 0); threading.Thread(target=dg_srv.serve_forever, daemon=True).start()
engine_deepgram.DEFAULT_URL = f"ws://127.0.0.1:{dg_srv.socket.getsockname()[1]}/v1/listen"
c = Collect()
engine_deepgram.run(ns(llm="m", llm_url=LLM_URL + "/v1", llm_key="k"), "dg-key", Audio(30), c.emit, c.status, c.log, threading.Event())
assert dg_seen["auth"] == "Token dg-key" and dg_seen["bytes"] == 30 * CHUNK and "CloseStream" in dg_seen["text"], dg_seen
q = parse_qs(urlparse(dg_seen["path"]).query)
assert q["model"] == ["nova-3"] and q["language"] == ["ja"] and q["encoding"] == ["linear16"] and q["sample_rate"] == ["16000"]
assert q["interim_results"] == ["true"] and q["endpointing"] == ["300"]
l1, l2 = c.last(1), c.last(2)
assert (l1["ja"], l1["en"], l1["final"]) == ("今日はいい天気ですね。", "EN[今日はいい天気ですね。]", True), l1
assert (l2["ja"], l2["en"], l2["final"]) == ("さようなら", "EN[さようなら]", True), l2
assert [e for e in c.ev if e["id"] == 1][0]["final"] is False and any(e["translating"] for e in c.ev if e["id"] == 1)
assert abs(l1["start"] - 0.2) < 1e-6 and abs(l1["end"] - 2.3) < 1e-6 and "listening" in c.statuses
print("deepgram ok:", [(e["id"], e["final"], e["ja"], e["en"]) for e in c.ev if e["final"]])

c = Collect()  # no LLM set: Japanese only, and it says why
dg_seen.clear()
engine_deepgram.run(ns(), "dg-key", Audio(30), c.emit, c.status, c.log, threading.Event())
assert c.last(1)["ja"] == "今日はいい天気ですね。" and c.last(1)["en"] == "" and any("No translation LLM" in l for l in c.logs)

def reject(ws): pass
def deny(conn, req):
    return conn.respond(401, "no\n")
dg2 = serve(reject, "127.0.0.1", 0, process_request=deny); threading.Thread(target=dg2.serve_forever, daemon=True).start()
engine_deepgram.DEFAULT_URL = f"ws://127.0.0.1:{dg2.socket.getsockname()[1]}/v1/listen"
c = Collect(); engine_deepgram.run(ns(), "bad", Audio(5), c.emit, c.status, c.log, threading.Event())
assert c.statuses[-1] == "error: Deepgram rejected the API key", c.statuses
print("deepgram auth error ok")

# ---------------------------------------------------------------- OpenAI realtime (fake server)
import engine_openai
oa = {}
def oa_handler(ws):
    oa["auth"] = ws.request.headers.get("Authorization"); oa["path"] = ws.request.path
    n = 0; oa["audio"] = 0
    for m in ws:
        msg = json.loads(m)
        if msg["type"] == "session.update": oa["session"] = msg["session"]
        elif msg["type"] == "input_audio_buffer.append":
            n += 1; oa["audio"] += len(base64.b64decode(msg["audio"]))
            if n == 3: ws.send(json.dumps({"type": "input_audio_buffer.speech_started", "item_id": "i1", "audio_start_ms": 200}))
            if n == 6: ws.send(json.dumps({"type": "conversation.item.input_audio_transcription.delta", "item_id": "i1", "delta": "こんにち"}))
            if n == 9: ws.send(json.dumps({"type": "conversation.item.input_audio_transcription.delta", "item_id": "i1", "delta": "は"}))
            if n == 12:
                ws.send(json.dumps({"type": "input_audio_buffer.speech_stopped", "item_id": "i1", "audio_end_ms": 1100}))
                ws.send(json.dumps({"type": "conversation.item.input_audio_transcription.completed", "item_id": "i1", "transcript": "こんにちは。"}))
            if n == 15: ws.send(json.dumps({"type": "input_audio_buffer.speech_started", "item_id": "i2", "audio_start_ms": 1400}))
            if n == 18: ws.send(json.dumps({"type": "conversation.item.input_audio_transcription.completed", "item_id": "i2", "transcript": "元気ですか"}))
        elif msg["type"] == "input_audio_buffer.commit": oa["commit"] = True
oa_srv = serve(oa_handler, "127.0.0.1", 0); threading.Thread(target=oa_srv.serve_forever, daemon=True).start()
engine_openai.DEFAULT_URL = f"ws://127.0.0.1:{oa_srv.socket.getsockname()[1]}/v1/realtime?intent=transcription"
c = Collect()
engine_openai.run(ns(llm="m", llm_url=LLM_URL + "/v1"), "sk-oa", Audio(20), c.emit, c.status, c.log, threading.Event())
assert oa["auth"] == "Bearer sk-oa" and "intent=transcription" in oa["path"]
sess = oa["session"]; assert sess["type"] == "transcription" and sess["audio"]["input"]["format"]["rate"] == 24000
assert sess["audio"]["input"]["transcription"] == {"model": "gpt-4o-transcribe", "language": "ja"}
assert abs(oa["audio"] - 20 * CHUNK * 1.5) < 6, oa["audio"]   # 16 kHz -> 24 kHz
assert oa.get("commit")
l1, l2 = c.last(1), c.last(2)
assert (l1["ja"], l1["en"], l1["final"]) == ("こんにちは。", "EN[こんにちは。]", True), l1
assert (l2["ja"], l2["en"]) == ("元気ですか", "EN[元気ですか]")
assert abs(l1["start"] - 0.2) < 1e-6 and abs(l1["end"] - 1.1) < 1e-6
assert any(e["id"] == 1 and not e["final"] and e["ja"] == "こんにちは" for e in c.ev)
from engine_openai import Resampler
r = Resampler(); out = r.feed(b"\x00\x00" * 160) + r.feed(b"\x00\x00" * 160)
assert abs(len(out) - 960) <= 4
import array; ramp = array.array("h", range(0, 3000, 10)).tobytes()
o = array.array("h"); o.frombytes(Resampler().feed(ramp)); assert o[0] == 0 and abs(o[3] - 20) <= 1  # in position 2/3*3=2 -> 20
print("openai realtime ok")

# ---------------------------------------------------------------- Azure (a fake of the Speech SDK's documented API)
class Ev:
    def __init__(self): self.fns = []
    def connect(self, f): self.fns.append(f)
    def fire(self, *a):
        for f in self.fns: f(*a)
class Res:
    def __init__(self, text, tr, off, dur, reason=None): self.text, self.translations, self.offset, self.duration, self.reason = text, tr, off, dur, reason
class Evt:
    def __init__(self, **kw): self.__dict__.update(kw)
class Push:
    def __init__(self, stream_format=None): self.data = bytearray(); self.closed = False
    def write(self, b): self.data += b
    def close(self): self.closed = True
class Fmt:
    def __init__(self, **kw): Fmt.kw = kw
holder = {}
class Rec:
    def __init__(self, translation_config, audio_config):
        self.cfg, self.audio = translation_config, audio_config
        self.recognizing, self.recognized, self.canceled, self.session_stopped = Ev(), Ev(), Ev(), Ev()
        holder["rec"] = self
    def start_continuous_recognition(self):
        def feed():
            time.sleep(0.2)
            self.recognizing.fire(Evt(result=Res("今日は", {"en": "Today"}, 2_000_000, 8_000_000)))
            self.recognized.fire(Evt(result=Res("今日は晴れです。", {"en": "It is sunny today."}, 2_000_000, 15_000_000, "TranslatedSpeech")))
            self.recognized.fire(Evt(result=Res("", {}, 0, 0, "NoMatch")))
            self.recognizing.fire(Evt(result=Res("さよなら", {"en": "Bye"}, 20_000_000, 5_000_000)))
            self.recognized.fire(Evt(result=Res("さよなら", {"en": "Goodbye."}, 20_000_000, 9_000_000, "TranslatedSpeech")))
            while not self.audio.stream.closed: time.sleep(0.02)
            self.session_stopped.fire(Evt())
        threading.Thread(target=feed, daemon=True).start()
    def stop_continuous_recognition(self): holder["stopped"] = True
sdk = types.ModuleType("azure.cognitiveservices.speech")
class Cfg:
    def __init__(self, subscription, region): self.sub, self.region, self.targets = subscription, region, []; holder["cfg"] = self
    def add_target_language(self, l): self.targets.append(l)
sdk.translation = types.SimpleNamespace(SpeechTranslationConfig=Cfg, TranslationRecognizer=Rec)
sdk.audio = types.SimpleNamespace(PushAudioInputStream=Push, AudioStreamFormat=Fmt,
                                  AudioConfig=lambda stream: types.SimpleNamespace(stream=stream))
sdk.ResultReason = types.SimpleNamespace(TranslatedSpeech="TranslatedSpeech", NoMatch="NoMatch")
sdk.CancellationReason = types.SimpleNamespace(Error="Error")
for name, mod in (("azure", types.ModuleType("azure")), ("azure.cognitiveservices", types.ModuleType("azure.cognitiveservices")),
                  ("azure.cognitiveservices.speech", sdk)): sys.modules[name] = mod
import engine_azure
c = Collect()
engine_azure.run(ns(), "az-key", Audio(30), c.emit, c.status, c.log, threading.Event())
cfg = holder["cfg"]; assert (cfg.sub, cfg.region, cfg.targets, cfg.speech_recognition_language) == ("az-key", "japaneast", ["en"], "ja-JP")
assert Fmt.kw == dict(samples_per_second=16000, bits_per_sample=16, channels=1) and holder["stopped"]
assert holder["rec"].audio.stream.closed and len(holder["rec"].audio.stream.data) == 30 * CHUNK
l1, l2 = c.last(1), c.last(2)
assert (l1["ja"], l1["en"], l1["final"]) == ("今日は晴れです。", "It is sunny today.", True) and abs(l1["start"] - 0.2) < 1e-6 and abs(l1["end"] - 1.7) < 1e-6
assert (l2["ja"], l2["en"], l2["final"]) == ("さよなら", "Goodbye.", True) and [e["final"] for e in c.ev if e["id"] == 1][0] is False
c = Collect(); engine_azure.run(ns(azure_region=""), "k", Audio(3), c.emit, c.status, c.log, threading.Event())
assert "region" in c.statuses[-1]
c = Collect(); Rec.start_continuous_recognition = lambda self: threading.Thread(
    target=lambda: self.canceled.fire(Evt(reason="Error", error_code="AuthenticationFailure", error_details="Authentication error (401)")), daemon=True).start()
engine_azure.run(ns(), "bad", Audio(30), c.emit, c.status, c.log, threading.Event())
assert c.statuses[-1] == "error: Azure rejected the API key or region", c.statuses
for k in [k for k in sys.modules if k.startswith("azure")]: del sys.modules[k]
c = Collect(); engine_azure.run(ns(), "k", Audio(1), c.emit, c.status, c.log, threading.Event())
assert "SDK missing" in c.statuses[-1]
print("azure ok (against a fake SDK)")

# ---------------------------------------------------------------- the page's endpoints
import live_subs
cfg_state = Settings(tmp / "s2.json", tmp / "k2")
class A: llm = None; llm_gpu = False; app = False; english_only = False
Handler = live_subs.make_handler(live_subs.Hub(), lambda: {"engine": "x"}, None, None, None, cfg_state)
srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler); threading.Thread(target=srv.serve_forever, daemon=True).start()
import urllib.request, urllib.error
base = f"http://127.0.0.1:{srv.server_address[1]}"
def call(path, body=None, headers=None):
    req = urllib.request.Request(base + path, json.dumps(body).encode() if body is not None else None,
                                 {"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req) as r: return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try: return e.code, json.loads(raw or b"{}")
        except ValueError: return e.code, {"text": raw.decode()}
code, pub = call("/settings"); assert code == 200 and pub["engine"] == "soniox" and len(pub["providers"]) == 5
code, pub = call("/settings", {"engine": "azure", "azure_region": "japaneast", "keys": {"azure": "az-secret-123"}})
assert code == 200 and pub["engine"] == "azure" and "az-secret-123" not in json.dumps(pub)
assert cfg_state.key("azure") == "az-secret-123"
assert call("/settings", {"engine": "bogus"})[0] == 400
assert call("/settings", {"engine": "soniox"}, {"Origin": "http://evil.example"})[0] == 403  # cross-site pages can't change settings
print("endpoints ok")
print("ALL OK")

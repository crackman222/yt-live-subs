"""Which speech engine and which translation LLM the app uses, and where their API keys live.

Each speech provider is one adapter file (engine_<name>.py) with
    run(args, key, audio, emit, status, log, stop)
and one entry in PROVIDERS below. Keys are saved on this computer only, one file per service
in ~/.cache/yt-live-subs/<service>_key (never inside the project folder, so they don't get
shared). The page can store a key but never gets one back: it only learns whether one is saved.
"""

import copy
import json
import os
import threading
from pathlib import Path

from translate_llm import LLM_PRESETS

CACHE_DIR = Path.home() / ".cache" / "yt-live-subs"
SETTINGS_FILE = CACHE_DIR / "settings.json"

# id -> what the page shows and how the engine is run.
#   translates: the service also translates (otherwise an LLM writes the English line)
#   rate: rough US dollars per hour of audio, for the cost badge. Check the provider's price page.
PROVIDERS = {
    "soniox": dict(label="Soniox (speech + translation)", module="engine_soniox", cloud=True, translates=True,
                   rate=0.18, key_url="https://console.soniox.com"),
    "deepgram": dict(label="Deepgram Nova-3 (speech) + LLM translation", module="engine_deepgram", cloud=True,
                     translates=False, rate=0.46, key_url="https://console.deepgram.com"),
    "openai": dict(label="OpenAI realtime transcription + LLM translation", module="engine_openai", cloud=True,
                   translates=False, rate=0.36, key_url="https://platform.openai.com/api-keys"),
    "azure": dict(label="Azure Speech Translation (speech + translation)", module="engine_azure", cloud=True,
                  translates=True, rate=2.5, key_url="https://portal.azure.com", needs_region=True),
    "whisper": dict(label="Local Whisper (offline, free)", module="engine_whisper", cloud=False, translates=False,
                    rate=0.0, key_url=None),
}

# Key names (a service's key file is <name>_key). OpenAI's one key serves both speech and LLM use.
KEY_ENV = {"soniox": "SONIOX_API_KEY", "deepgram": "DEEPGRAM_API_KEY", "openai": "OPENAI_API_KEY",
           "azure": "AZURE_SPEECH_KEY", "anthropic": "ANTHROPIC_API_KEY", "gemini": "GEMINI_API_KEY",
           "openrouter": "OPENROUTER_API_KEY", "custom": "LLM_API_KEY"}
LLM_KEY = {"openai": "openai", "anthropic": "anthropic", "gemini": "gemini", "openrouter": "openrouter",
           "custom": "custom", "ollama": None}

DEFAULTS = {"engine": "soniox", "azure_region": "", "deepgram_model": "nova-3",
            "openai_model": "gpt-4o-transcribe",
            "llm": {"preset": "ollama", "model": "", "url": ""}}


def _clean(v, limit=300):
    v = v.strip() if isinstance(v, str) else ""
    if len(v) > limit or any(c in v for c in "\r\n\0"):
        raise ValueError("bad value")
    return v


class Settings:
    def __init__(self, path=SETTINGS_FILE, key_dir=CACHE_DIR):
        self.path, self.key_dir = Path(path), Path(key_dir)
        self.lock = threading.Lock()
        self.mem_keys = {}  # keys given on the command line: used, never written to disk
        self.data = copy.deepcopy(DEFAULTS)
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            for k in ("engine", "azure_region", "deepgram_model", "openai_model"):
                if isinstance(saved.get(k), str):
                    self.data[k] = saved[k]
            if isinstance(saved.get("llm"), dict):
                self.data["llm"].update({k: v for k, v in saved["llm"].items() if k in self.data["llm"] and isinstance(v, str)})
        except (OSError, ValueError):
            pass
        if self.data["engine"] not in PROVIDERS:
            self.data["engine"] = "soniox"
        if self.data["llm"]["preset"] not in LLM_PRESETS:
            self.data["llm"]["preset"] = "ollama"

    # -- keys
    def _file(self, name):
        return self.key_dir / f"{name}_key"

    def key(self, name):
        if name in self.mem_keys:
            return self.mem_keys[name]
        env = os.environ.get(KEY_ENV.get(name, ""), "").strip()
        if env:
            return env
        try:
            return self._file(name).read_text(encoding="utf-8").strip() or None
        except OSError:
            return None

    def set_key(self, name, value):
        if name not in KEY_ENV:
            raise ValueError("unknown service")
        value = _clean(value, 500)
        f = self._file(name)
        if not value:
            f.unlink(missing_ok=True)
            return
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(value, encoding="utf-8")
        try:
            os.chmod(f, 0o600)
        except OSError:
            pass
        self.mem_keys.pop(name, None)

    def forget_key(self, name):
        self.mem_keys.pop(name, None)
        self._file(name).unlink(missing_ok=True)

    # -- the page
    def public(self):
        with self.lock:
            d = copy.deepcopy(self.data)
        llm = d["llm"]
        pk = LLM_KEY.get(llm["preset"])
        return {
            "engine": d["engine"], "azure_region": d["azure_region"] or os.environ.get("AZURE_SPEECH_REGION", ""),
            "deepgram_model": d["deepgram_model"], "openai_model": d["openai_model"],
            "providers": [{"id": i, "label": p["label"], "cloud": p["cloud"], "translates": p["translates"],
                           "rate": p["rate"], "key_url": p["key_url"], "has_key": bool(self.key(i)) if p["cloud"] else True,
                           "needs_region": bool(p.get("needs_region"))} for i, p in PROVIDERS.items()],
            "llm": {"preset": llm["preset"], "model": llm["model"], "url": llm["url"],
                    "has_key": bool(self.key(pk)) if pk else True, "needs_key": bool(pk)},
            "presets": [{"id": i, "label": p[0], "url": p[2], "model": p[3], "key_url": p[4], "needs_key": bool(LLM_KEY.get(i))}
                        for i, p in LLM_PRESETS.items()],
            "keys": {n: bool(self.key(n)) for n in KEY_ENV},
        }

    def update(self, body):
        """Apply a change from the page. Raises ValueError for anything it doesn't understand."""
        with self.lock:
            d = self.data
            if "engine" in body:
                if body["engine"] not in PROVIDERS:
                    raise ValueError("unknown engine")
                d["engine"] = body["engine"]
            for k in ("azure_region", "deepgram_model", "openai_model"):
                if k in body:
                    d[k] = _clean(body[k], 60)
            llm = body.get("llm")
            if isinstance(llm, dict):
                if "preset" in llm:
                    if llm["preset"] not in LLM_PRESETS:
                        raise ValueError("unknown preset")
                    d["llm"]["preset"] = llm["preset"]
                for k in ("model", "url"):
                    if k in llm:
                        v = _clean(llm[k])
                        if k == "url" and v and not v.startswith(("http://", "https://")):
                            raise ValueError("the URL must start with http:// or https://")
                        d["llm"][k] = v
            for name, value in (body.get("keys") or {}).items():
                self.set_key(name, value)
            for name in body.get("forget") or []:
                if name in KEY_ENV:
                    self.forget_key(name)
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(json.dumps(d, indent=1), encoding="utf-8")
            except OSError:
                pass

    # -- one stream
    def for_stream(self, args):
        """A copy of the command-line args with this page's current choices filled in."""
        with self.lock:
            d = copy.deepcopy(self.data)
        a = copy.copy(args)
        a.engine = d["engine"]
        a.azure_region = d["azure_region"] or os.environ.get("AZURE_SPEECH_REGION", "")
        a.deepgram_model, a.openai_model = d["deepgram_model"] or "nova-3", d["openai_model"] or "gpt-4o-transcribe"
        label, api, url, model, _ = LLM_PRESETS[d["llm"]["preset"]]
        if d["llm"]["preset"] == "ollama":
            url = d["llm"]["url"] or os.environ.get("LLM_URL", url)
        else:
            url = d["llm"]["url"] or url
        a.llm = d["llm"]["model"] or None
        a.llm_url, a.llm_api = url, api
        pk = LLM_KEY.get(d["llm"]["preset"])
        a.llm_key = (self.key(pk) if pk else None) or None
        return a

    def engine_key(self, engine):
        return self.key(engine) if PROVIDERS[engine]["cloud"] else None

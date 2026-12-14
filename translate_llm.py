"""Translate Japanese subtitle lines with a local LLM (or any OpenAI-compatible API).

Local mode does speech recognition and translation in two steps: a Japanese ASR model
(Kotoba-Whisper) writes the Japanese line, then this module asks an instruction-following
LLM for the English. Two kinds of server work:

  ollama  Ollama's own API (http://127.0.0.1:11434/api/chat). Lets us turn Qwen3's
          "thinking" off and keep the model on the CPU, so the GPU stays free for Whisper.
  openai  Any OpenAI-compatible /v1/chat/completions server: llama.cpp's llama-server,
          LM Studio, vLLM, Ollama's /v1, or a cloud API with a key (OpenAI, Google Gemini's
          OpenAI-compatible endpoint, OpenRouter, Groq ...).
  anthropic  Anthropic's own Messages API (https://api.anthropic.com/v1/messages) for Claude models.

Only the standard library is used, so there is nothing extra to install.
"""

import json
import queue
import re
import threading
import time
import urllib.error
import urllib.request
from collections import deque

# Settings-page presets: id -> (label, api, base URL, example model, where to get a key)
LLM_PRESETS = {
    "ollama": ("Ollama (local)", "ollama", "http://127.0.0.1:11434", "qwen3:4b", None),
    "openai": ("OpenAI", "openai", "https://api.openai.com/v1", "gpt-5-mini", "https://platform.openai.com/api-keys"),
    "anthropic": ("Anthropic (Claude)", "anthropic", "https://api.anthropic.com", "claude-haiku-4-5",
                  "https://console.anthropic.com/settings/keys"),
    "gemini": ("Google Gemini", "openai", "https://generativelanguage.googleapis.com/v1beta/openai",
               "gemini-2.5-flash", "https://aistudio.google.com/apikey"),
    "openrouter": ("OpenRouter", "openai", "https://openrouter.ai/api/v1", "openai/gpt-5-mini",
                   "https://openrouter.ai/keys"),
    "custom": ("Other (OpenAI-compatible URL)", "openai", "http://127.0.0.1:8080/v1", "", None),
}
ANTHROPIC_VERSION = "2023-06-01"

LANGS = {"ja": "Japanese", "en": "English", "ko": "Korean", "zh": "Chinese", "id": "Indonesian",
         "es": "Spanish", "fr": "French", "de": "German"}

PROMPT = """You translate live {src} speech into {tgt} subtitles.
The {src} text comes from automatic speech recognition of a YouTube stream, so it can have \
misheard words, missing punctuation, or a sentence cut off in the middle. Earlier lines are \
given for context only.
Reply with the {tgt} translation of the newest line and nothing else: no notes, no quotes, \
no romanization, no explanations. Keep names as they are. If the line is only a filler or \
a sound (like えー or あの), reply with a short natural {tgt} equivalent."""

THINK = re.compile(r"<think>.*?(</think>|$)", re.S)
QUOTES = {'"': '"', "'": "'", "「": "」", "『": "』", "“": "”"}
LABEL = re.compile(r"^(english|translation|英訳|訳)\s*[:：]\s*", re.I)


def clean_reply(text):
    text = THINK.sub("", text or "").strip()
    lines = [LABEL.sub("", l).strip() for l in text.splitlines() if l.strip()]
    text = " ".join(lines)
    if len(text) > 1 and QUOTES.get(text[0]) == text[-1]:
        text = text[1:-1].strip()
    return text


class LLMTranslator:
    """Translates one line at a time, with the last few lines (and their translations) as context."""

    def __init__(self, model, url="http://127.0.0.1:11434", api="auto", key=None, source="ja", target="en",
                 context=3, gpu=False, timeout=60, log=print):
        self.model, self.key, self.gpu, self.timeout, self.log = model, key, gpu, timeout, log
        url = url.rstrip("/")
        if api == "auto":
            if "anthropic.com" in url:
                api = "anthropic"
            else:
                api = "openai" if url.endswith("/v1") or "/v1/" in url or "/openai" in url else "ollama"
        self.api = api
        if api == "ollama":
            self.base = url[:-4] if url.endswith("/api") else url
        elif api == "anthropic":
            self.base = url[:-3] if url.endswith("/v1") else url
        else:
            # Gemini's OpenAI-compatible endpoint ends in /openai, not /v1
            self.base = url if url.endswith(("/v1", "/openai")) else url + "/v1"
        self.system = PROMPT.format(src=LANGS.get(source, source), tgt=LANGS.get(target, target))
        self.history = deque(maxlen=max(0, context))

    def _headers(self):
        headers = {"Content-Type": "application/json"}
        if self.api == "anthropic":
            headers.update({"x-api-key": self.key or "", "anthropic-version": ANTHROPIC_VERSION})
        elif self.key:
            headers["Authorization"] = f"Bearer {self.key}"
        return headers

    def _post(self, path, body):
        headers = self._headers()
        req = urllib.request.Request(self.base + path, json.dumps(body).encode(), headers)
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return json.load(r)

    def check(self):
        """Is the server up and does it have the model? Returns an error message, or None."""
        try:
            path = {"ollama": "/api/tags", "anthropic": "/v1/models"}.get(self.api, "/models")
            headers = self._headers()
            del headers["Content-Type"]
            req = urllib.request.Request(self.base + path, headers=headers)
            with urllib.request.urlopen(req, timeout=5) as r:
                data = json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                return f"the LLM server at {self.base} rejected the API key"
            if e.code == 404 and self.api == "openai":
                return None  # some servers have no model list; a real request will tell
            return f"the LLM server at {self.base} answered {e.code}"
        except (OSError, ValueError) as e:
            if self.api == "ollama":
                return f"can't reach Ollama at {self.base} ({e}). Is Ollama running?"
            return f"can't reach the LLM server at {self.base} ({e})"
        if self.api == "ollama":
            names = {m.get("name", "") for m in data.get("models", [])}
            if self.model not in names and f"{self.model}:latest" not in names:
                return f"Ollama doesn't have {self.model} yet. Run: ollama pull {self.model}"
        return None

    def warm_up(self):
        """Load the model now, so the first subtitle doesn't wait for it."""
        try:
            self.translate("こんにちは", remember=False)
        except Exception as e:  # reported again on the first real line if it persists
            self.log(f"LLM warm-up failed: {e}")

    def translate(self, text, remember=True):
        messages = [{"role": "system", "content": self.system}]
        for ja, en in self.history:
            messages += [{"role": "user", "content": ja}, {"role": "assistant", "content": en}]
        messages.append({"role": "user", "content": text})
        if self.api == "ollama":
            body = {"model": self.model, "messages": messages, "stream": False, "think": False,
                    "keep_alive": "30m", "options": {"temperature": 0.2, "num_predict": 200}}
            if not self.gpu:
                body["options"]["num_gpu"] = 0  # all layers on the CPU: the GPU is Whisper's
            try:
                reply = self._post("/api/chat", body)["message"]["content"]
            except urllib.error.HTTPError as e:
                if e.code != 400 or "think" not in e.read().decode("utf-8", "replace"):
                    raise
                del body["think"]  # a model with no thinking switch
                reply = self._post("/api/chat", body)["message"]["content"]
        elif self.api == "anthropic":
            # The Messages API takes the system prompt on its own and wants user/assistant turns.
            body = {"model": self.model, "system": self.system, "messages": messages[1:],
                    "max_tokens": 200, "temperature": 0.2}
            data = self._post("/v1/messages", body)
            reply = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        else:
            body = {"model": self.model, "messages": messages, "temperature": 0.2, "max_tokens": 200}
            try:
                reply = self._post("/chat/completions", body)["choices"][0]["message"]["content"]
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")
                if e.code != 400 or not ("max_tokens" in detail or "temperature" in detail):
                    raise
                # Newer OpenAI models want max_completion_tokens and only the default temperature.
                body.pop("temperature", None)
                body["max_completion_tokens"] = body.pop("max_tokens")
                reply = self._post("/chat/completions", body)["choices"][0]["message"]["content"]
        en = clean_reply(reply)
        if remember and en:
            self.history.append((text, en))
        return en


class TranslationQueue:
    """Runs translations one after another on their own thread, so recognition never waits.

    If the LLM can't keep up, the oldest waiting lines are passed on untranslated rather than
    letting the subtitles fall further and further behind."""

    def __init__(self, translator, done, log, max_waiting=3, warm_up=True):
        self.tr, self.done, self.log, self.max_waiting, self.warm = translator, done, log, max_waiting, warm_up
        self.q = queue.Queue()
        self.th = threading.Thread(target=self._work, daemon=True)
        self.th.start()

    def put(self, text, job):
        """Translate `text`; then done(job, english, seconds) is called (english is "" on failure)."""
        self.q.put((text, job))

    def close(self, wait=True):
        self.q.put(None)
        if wait:
            self.th.join()

    def _work(self):
        if self.warm:  # loading the model can take a while; recognition starts meanwhile
            t0 = time.time()
            self.tr.warm_up()
            self.log(f"Translation model ready ({time.time() - t0:.1f}s)")
        failed = 0
        while True:
            item = self.q.get()
            if item is None:
                return
            skipped = 0
            while self.q.qsize() >= self.max_waiting:  # behind: pass the oldest on untranslated
                nxt = self.q.get()
                if nxt is None:
                    self.q.put(None)
                    break
                self.done(item[1], "", 0.0)
                item, skipped = nxt, skipped + 1
            if skipped:
                self.log(f"Translation is falling behind: skipped {skipped} line(s). A smaller model "
                         "(for example qwen3:4b instead of qwen3:8b) keeps up better.")
            text, job = item
            t0 = time.time()
            try:
                en = self.tr.translate(text)
                failed = 0
            except Exception as e:
                en = ""
                failed += 1
                if failed <= 3 or failed % 20 == 0:
                    self.log(f"Translation failed: {e}")
            self.done(job, en, time.time() - t0)


def make_translator(args, log):
    """The LLM that writes the English line, or None when no model is set (args.llm)."""
    if not getattr(args, "llm", None):
        return None
    tr = LLMTranslator(args.llm, url=args.llm_url, api=args.llm_api, key=args.llm_key, source=args.source,
                       target=args.target, context=args.llm_context, gpu=args.llm_gpu, log=log)
    problem = tr.check()
    if problem:
        log(f"Translation: {problem}")
    log(f"Translating with {args.llm} ({tr.api} at {tr.base}{', CPU only' if tr.api == 'ollama' and not args.llm_gpu else ''})")
    return tr

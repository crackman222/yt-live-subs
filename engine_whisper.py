"""Free offline engine: Silero VAD + Whisper (sherpa-onnx) on your CPU.

Slower and less accurate than Soniox, but needs no account or internet once the
model is downloaded. Install its extras with: pip install -r requirements-offline.txt
"""

import os
import queue
import re
import shutil
import tarfile
import threading
import time
import urllib.request
from pathlib import Path

import numpy as np
import sherpa_onnx

SAMPLE_RATE = 16000
RELEASES = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models"

# Phrases Whisper tends to invent on silence, music or applause in Japanese streams.
HALLUCINATIONS = [
    "ご視聴ありがとうございました", "ご視聴ありがとうございます", "チャンネル登録", "お疲れ様でした",
    "thank you for watching", "thanks for watching", "please subscribe", "subtitles by",
]


def _download(url, dest, log, tries=10):
    for i in range(tries):
        try:
            return _fetch(url, dest, log)
        except OSError as e:  # timeouts, resets, URLError; .part is kept, so the retry resumes
            if i == tries - 1:
                raise
            log(f"  download interrupted ({e}), retrying")
            time.sleep(3)


def _fetch(url, dest, log):
    tmp = dest.with_suffix(dest.suffix + ".part")
    have = tmp.stat().st_size if tmp.exists() else 0
    log(f"Downloading {url}" + (f" (resuming at {have >> 20} MB)" if have else ""))
    req = urllib.request.Request(url, headers={"Range": f"bytes={have}-"} if have else {})
    try:
        r = urllib.request.urlopen(req, timeout=60)
    except urllib.error.HTTPError as e:
        if e.code != 416:  # 416 = nothing left to send: the .part is already complete
            raise
        return tmp.rename(dest)
    with r:
        if r.status != 206:  # server ignored the Range: start over
            have = 0
        total = have + int(r.headers.get("Content-Length") or 0)
        done, last = have, have
        with open(tmp, "ab" if have else "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
                done += len(chunk)
                if total and done - last > total / 10:
                    last = done
                    log(f"  {done * 100 // total}% of {total >> 20} MB")
    tmp.rename(dest)


def ensure_models(size, cache, log):
    """Download the Whisper model (int8 only) and the Silero VAD into the cache."""
    cache.mkdir(parents=True, exist_ok=True)
    vad = cache / "silero_vad.onnx"
    if not vad.exists():
        _download(f"{RELEASES}/silero_vad.onnx", vad, log)
    if size is None:  # using a model folder instead: only the VAD is needed
        return vad, None
    mdir = cache / f"whisper-{size}"
    files = {k: mdir / f"{size}-{k}" for k in ("encoder.int8.onnx", "decoder.int8.onnx", "tokens.txt")}
    if not all(p.exists() for p in files.values()):
        mdir.mkdir(exist_ok=True)
        archive = cache / f"sherpa-onnx-whisper-{size}.tar.bz2"
        if not archive.exists():
            _download(f"{RELEASES}/sherpa-onnx-whisper-{size}.tar.bz2", archive, log)
        log("Unpacking model, this takes a minute or two the first time")
        wanted = {p.name for p in files.values()}
        with tarfile.open(archive, "r:bz2") as tar:
            for m in tar:
                name = os.path.basename(m.name)
                if m.isfile() and name in wanted:
                    with tar.extractfile(m) as src, open(mdir / name, "wb") as dst:
                        shutil.copyfileobj(src, dst)
        archive.unlink()
    return vad, files


def clean(text):
    text = text.strip()
    if not text or any(h in text.lower() for h in HALLUCINATIONS):
        return ""
    return re.sub(r"(.{1,6}?)\1{4,}", r"\1\1", text)  # collapse runaway repetition


class Recognizers:
    def __init__(self, files, source, threads, english_only, transcribe_only=False):
        enc, dec, tok = (str(files[k]) for k in ("encoder.int8.onnx", "decoder.int8.onnx", "tokens.txt"))
        mk = lambda task: sherpa_onnx.OfflineRecognizer.from_whisper(
            enc, dec, tok, language=source, task=task, num_threads=threads)
        if transcribe_only:  # an LLM writes the English
            self.jobs = [("ja", mk("transcribe"))]
        else:
            self.jobs = [("en", mk("translate"))] + ([] if english_only else [("ja", mk("transcribe"))])

    def __call__(self, audio):
        out = {}

        def work(key, rec):
            s = rec.create_stream()
            s.accept_waveform(SAMPLE_RATE, audio)
            rec.decode_stream(s)
            out[key] = clean(s.result.text)

        # Original and translation run in parallel; each recognizer has its own threads.
        ts = [threading.Thread(target=work, args=j) for j in self.jobs]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        return out.get("ja", ""), out.get("en", "")


def _mel_filters(n_mels=128, n_fft=400, sr=SAMPLE_RATE):
    """Slaney-style mel filterbank, the same one Whisper's feature extractor uses."""
    hz2mel = lambda f: np.where(f < 1000, 3 * f / 200, 15 + 27 * np.log(np.maximum(f, 1e-9) / 1000) / np.log(6.4))
    mel2hz = lambda m: np.where(m < 15, 200 * m / 3, 1000 * 6.4 ** ((m - 15) / 27))
    pts = mel2hz(np.linspace(hz2mel(0.0), hz2mel(sr / 2), n_mels + 2))
    freqs = np.linspace(0, sr / 2, n_fft // 2 + 1)
    lo, ce, hi = pts[:-2, None], pts[1:-1, None], pts[2:, None]
    w = np.maximum(0, np.minimum((freqs - lo) / (ce - lo), (hi - freqs) / (hi - ce)))
    return w * (2 / (hi - lo))


class HFWhisper:
    """A Whisper exported with Optimum / for Transformers.js (encoder_model + decoder_model_merged),
    e.g. Kotoba-Whisper. Transcribes only: Kotoba-Whisper cannot translate, so English stays empty."""

    def __init__(self, folder, source, threads, device="cpu"):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        d = Path(folder)
        pick = lambda stem: next(p for p in (d / "onnx" / f"{stem}_quantized.onnx", d / "onnx" / f"{stem}.onnx") if p.exists())
        o = ort.SessionOptions()
        o.intra_op_num_threads = threads
        # cuda needs onnxruntime-gpu; dml (any DirectX 12 GPU on Windows) needs onnxruntime-directml
        want = {"cuda": "CUDAExecutionProvider", "dml": "DmlExecutionProvider"}.get(device)
        providers = ([want] if want in ort.get_available_providers() else []) + ["CPUExecutionProvider"]
        if want and want not in providers:
            print(f"{want} isn't available in this onnxruntime, using the CPU", flush=True)
        self.enc = ort.InferenceSession(str(pick("encoder_model")), o, providers=providers)
        self.dec = ort.InferenceSession(str(pick("decoder_model_merged")), o, providers=providers)
        self.tok = Tokenizer.from_file(str(d / "tokenizer.json"))
        n_mels = self.enc.get_inputs()[0].shape[1]
        self.mel = _mel_filters(n_mels)
        self.prompt = [self.tok.token_to_id(t) for t in
                       ("<|startoftranscript|>", f"<|{source}|>", "<|transcribe|>", "<|notimestamps|>")]
        self.eot = self.tok.token_to_id("<|endoftext|>")
        self.past = [(i.name, i.shape[1], i.shape[3]) for i in self.dec.get_inputs() if i.name.startswith("past")]
        self.outs = [o.name for o in self.dec.get_outputs()]

    def features(self, a):
        a = np.pad(a[:30 * SAMPLE_RATE], (0, max(0, 30 * SAMPLE_RATE - len(a))))
        a = np.pad(a, 200, mode="reflect")
        win = 0.5 - 0.5 * np.cos(2 * np.pi * np.arange(400) / 400)
        frames = np.lib.stride_tricks.sliding_window_view(a, 400)[::160][:3000] * win
        m = np.log10(np.maximum(self.mel @ (np.abs(np.fft.rfft(frames, axis=1)) ** 2).T, 1e-10))
        return ((np.maximum(m, m.max() - 8) + 4) / 4).astype(np.float32)[None]

    def __call__(self, audio):
        h = self.enc.run(None, {"input_features": self.features(audio)})[0]
        past = {n: np.zeros((1, heads, 0, dim), np.float32) for n, heads, dim in self.past}
        ids, out = np.array([self.prompt], np.int64), []
        for step in range(224):  # Whisper's max new tokens
            r = self.dec.run(None, {"input_ids": ids, "encoder_hidden_states": h,
                                    "use_cache_branch": np.array([step > 0]), **past})
            nxt = int(r[0][0, -1].argmax())
            if nxt == self.eot:
                break
            out.append(nxt)
            pres = dict(zip(self.outs, r))
            for n in past:
                if step == 0 or ".decoder." in n:  # cross-attention cache is only produced on the first step
                    past[n] = pres[n.replace("past_key_values", "present")]
            ids = np.array([[nxt]], np.int64)
        return clean(self.tok.decode(out)), ""


class FasterWhisper:
    """A CTranslate2 (faster-whisper) model folder, e.g. kotoba-tech/kotoba-whisper-v2.0-faster.
    Transcribes only, like HFWhisper."""

    def __init__(self, folder, source, threads, device="cpu"):
        if device == "cuda":
            _add_nvidia_dlls()
        from faster_whisper import WhisperModel

        # On an NVIDIA GPU, int8_float16 keeps Kotoba-Whisper under ~1 GB of video memory.
        compute = "int8_float16" if device == "cuda" else "int8"
        self.model = WhisperModel(str(folder), device="cuda" if device == "cuda" else "cpu",
                                  compute_type=compute, cpu_threads=threads)
        self.source = source

    def __call__(self, audio):
        segs, _ = self.model.transcribe(audio, language=self.source, task="transcribe", beam_size=1,
                                        condition_on_previous_text=False, without_timestamps=True)
        return clean("".join(s.text for s in segs)), ""


def _add_nvidia_dlls():
    """On Windows, let CTranslate2 find cuBLAS/cuDNN installed with pip (nvidia-cublas-cu12, nvidia-cudnn-cu12)."""
    if os.name != "nt":
        return
    try:
        import nvidia
    except ImportError:
        return
    for root in nvidia.__path__:
        for bin_dir in Path(root).glob("*/bin"):
            os.add_dll_directory(str(bin_dir))
            os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ["PATH"]


def make_translator(args, log):
    """The local LLM that writes the English line, or None when --llm isn't set."""
    if not getattr(args, "llm", None):
        return None
    from translate_llm import LLMTranslator

    tr = LLMTranslator(args.llm, url=args.llm_url, api=args.llm_api, key=args.llm_key, source=args.source,
                       target=args.target, context=args.llm_context, gpu=args.llm_gpu, log=log)
    problem = tr.check()
    if problem:
        log(f"Translation: {problem}")
    log(f"Translating with {args.llm} ({tr.api} at {tr.base}{', CPU only' if tr.api == 'ollama' and not args.llm_gpu else ''})")
    return tr


def run(args, audio, emit, status, log, stop, cache):
    for k, v in (("model_dir", None), ("device", "cpu"), ("llm", None)):  # callers with older options (overlay.py)
        if not hasattr(args, k):
            setattr(args, k, v)
    vad_path, files = ensure_models(None if args.model_dir else args.model, cache, log)
    if args.model_dir:
        log(f"Loading {args.model_dir} ...")
        kind = FasterWhisper if (Path(args.model_dir) / "model.bin").exists() else HFWhisper
        recog = kind(args.model_dir, args.source, args.threads, args.device)
    else:
        log(f"Loading Whisper {args.model} ...")
        recog = Recognizers(files, args.source, args.threads, args.english_only, transcribe_only=bool(args.llm))

    translator = make_translator(args, log)
    tq = None
    if translator:
        from translate_llm import TranslationQueue

        def translated(job, en, took):
            n, ja, start, end, cut_at = job
            if not stop.is_set():
                emit(n, ja, en, True, start, round(time.time() - cut_at + args.min_silence, 2), cut_at, end=end)

        tq = TranslationQueue(translator, translated, log)

    vcfg = sherpa_onnx.VadModelConfig()
    vcfg.silero_vad.model = str(vad_path)
    vcfg.silero_vad.threshold = 0.5
    vcfg.silero_vad.min_silence_duration = args.min_silence
    vcfg.silero_vad.min_speech_duration = 0.25
    vcfg.silero_vad.max_speech_duration = args.max_segment
    vcfg.sample_rate = SAMPLE_RATE
    vad = sherpa_onnx.VoiceActivityDetector(vcfg, buffer_size_in_seconds=60)
    segments = queue.Queue()

    def worker():
        n = 0
        while True:
            seg = segments.get()
            if seg is None:
                return
            samples, start, cut_at = seg
            end = start + len(samples) / SAMPLE_RATE
            # If the CPU fell behind, merge waiting segments into one call so we catch up.
            while not segments.empty() and len(samples) < 25 * SAMPLE_RATE:
                nxt = segments.get()
                if nxt is None:
                    segments.put(None)
                    break
                samples = np.concatenate([samples, np.zeros(SAMPLE_RATE // 5, np.float32), nxt[0]])
                end = nxt[1] + len(nxt[0]) / SAMPLE_RATE
            ja, en = recog(samples)
            if tq and ja:
                n += 1
                # Show the Japanese now; the English follows when the LLM is done (same line id).
                emit(n, ja, "", True, start, None, time.time(), end=end, translating=True)
                tq.put(ja, (n, ja, start, end, cut_at))
            elif ja or en:
                n += 1
                emit(n, ja, en, True, start, round(time.time() - cut_at + args.min_silence, 2), time.time(), end=end)

    th = threading.Thread(target=worker, daemon=True)
    th.start()
    status("listening")

    def push_ready():
        while not vad.empty():
            seg = vad.front
            segments.put((np.array(seg.samples, dtype=np.float32), seg.start / SAMPLE_RATE, time.time()))
            vad.pop()

    try:
        while not stop.is_set():
            data = audio.read(SAMPLE_RATE // 10 * 2)
            if not data:
                break
            vad.accept_waveform(np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0)
            push_ready()
        vad.flush()
        push_ready()
    finally:
        segments.put(None)
        th.join()
        if tq:
            tq.close(wait=not stop.is_set())  # stream ended by itself: finish the last lines

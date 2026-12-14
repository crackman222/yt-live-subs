"""Azure Speech Translation: speech recognition and translation in one step, like Soniox.

Uses Microsoft's Speech SDK (the real-time translation WebSocket protocol is not public):
    pip install azure-cognitiveservices-speech
You need a Speech resource: its key and its region (for example "japaneast").
https://learn.microsoft.com/azure/ai-services/speech-service/speech-translation
"""

import threading
import time

from engine_common import Pump, delay_of

TICKS = 1e7  # the SDK reports times in 100 ns units
LOCALES = {"ja": "ja-JP", "en": "en-US", "ko": "ko-KR", "zh": "zh-CN", "id": "id-ID",
           "es": "es-ES", "fr": "fr-FR", "de": "de-DE"}
TARGETS = {"zh": "zh-Hans"}


def run(args, key, audio, emit, status, log, stop):
    try:
        import azure.cognitiveservices.speech as speechsdk
    except ImportError:
        log("Azure needs its SDK: pip install azure-cognitiveservices-speech")
        return status("error: Azure Speech SDK missing (pip install azure-cognitiveservices-speech)")
    region = getattr(args, "azure_region", "") or ""
    if not region:
        return status("error: Azure needs a region, such as japaneast (set it in the settings)")
    target = TARGETS.get(args.target, args.target)
    cfg = speechsdk.translation.SpeechTranslationConfig(subscription=key, region=region)
    cfg.speech_recognition_language = LOCALES.get(args.source, args.source)
    cfg.add_target_language(target)
    push = speechsdk.audio.PushAudioInputStream(
        stream_format=speechsdk.audio.AudioStreamFormat(samples_per_second=16000, bits_per_sample=16, channels=1))
    rec = speechsdk.translation.TranslationRecognizer(
        translation_config=cfg, audio_config=speechsdk.audio.AudioConfig(stream=push))

    state = {"id": 1, "seen": None, "error": None}
    ended = threading.Event()
    box = {}

    def en_of(result):
        tr = result.translations or {}
        return (tr.get(target) or tr.get(args.target) or next(iter(tr.values()), "")).strip()

    def times(result):
        start = result.offset / TICKS
        return start, start + result.duration / TICKS

    def on_partial(evt):
        r = evt.result
        if r.text:
            state["seen"] = state["seen"] or time.time()
            start, end = times(r)
            emit(state["id"], r.text, en_of(r), False, start, None, state["seen"], end=end)

    def on_final(evt):
        r = evt.result
        if r.reason != speechsdk.ResultReason.TranslatedSpeech or not r.text.strip():
            return
        start, end = times(r)
        emit(state["id"], r.text.strip(), en_of(r), True, start, delay_of(audio, box.get("t0"), end),
             state["seen"] or time.time(), end=end)
        state["id"] += 1
        state["seen"] = None

    def on_canceled(evt):
        if evt.reason == speechsdk.CancellationReason.Error:
            state["error"] = f"{evt.error_code}: {evt.error_details}"
            log(f"Azure error: {state['error']}")
            low = state["error"].lower()
            if "authentication" in low or "401" in low or "403" in low or "subscription" in low:
                status("error: Azure rejected the API key or region")
            else:
                status(f"error: {evt.error_details}"[:200])
        ended.set()

    rec.recognizing.connect(on_partial)
    rec.recognized.connect(on_final)
    rec.canceled.connect(on_canceled)
    rec.session_stopped.connect(lambda evt: ended.set())
    status("listening")
    rec.start_continuous_recognition()
    log(f"Connected to Azure Speech ({region}), translating {args.source} -> {args.target}")

    pump = Pump(audio, push.write, stop, ended, push.close)  # closing the stream ends the session once it has drained

    def sender():
        pump.run()
        box["t0"] = pump.t0

    th = threading.Thread(target=sender, daemon=True)
    th.start()
    try:
        eof_at = None
        while not (ended.is_set() or stop.is_set()):
            box["t0"] = pump.t0
            if pump.eof:
                eof_at = eof_at or time.time()
                if time.time() - eof_at > 10:  # the SDK should say the session is over by now
                    break
            ended.wait(0.2)
    finally:
        ended.set()
        try:
            push.close()
        except Exception:
            pass
        rec.stop_continuous_recognition()
        th.join(timeout=2)

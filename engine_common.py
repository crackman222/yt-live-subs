"""Pieces the cloud speech adapters share: sending audio at the right pace, and turning
transcript-only results into subtitle lines with an LLM-written English line."""

import time


class Pump:
    """Reads 16 kHz s16le audio from `audio` and hands it to send(bytes), never running more than
    half a second ahead of real time unless the source paces itself (a video sent ahead of its player)."""

    BYTES_PER_SEC = 16000 * 2

    def __init__(self, audio, send, stop, done, on_eof=None):
        self.audio, self.send, self.stop, self.done, self.on_eof = audio, send, stop, done, on_eof
        self.paced = getattr(audio, "paced", False)
        self.sent = 0       # bytes sent in this pump
        self.t0 = None
        self.last_send = time.time()
        self.eof = False

    def seconds(self):
        return self.sent / self.BYTES_PER_SEC

    def run(self):
        chunk = self.BYTES_PER_SEC // 10  # 100 ms
        while not self.stop.is_set() and not self.done.is_set():
            waited = time.time()
            data = self.audio.read(chunk)
            waited = time.time() - waited
            if self.t0 is not None and waited > 1:
                self.t0 += waited  # video paused: not part of the delay
            if not data:
                self.eof = True
                if self.on_eof:
                    self.on_eof()
                return
            if self.t0 is None:
                self.t0 = time.time()
            ahead = self.seconds() - (time.time() - self.t0)
            if ahead > 0.5 and not self.paced:
                time.sleep(ahead - 0.5)
            self.send(data)
            self.sent += len(data)
            self.last_send = time.time()


def delay_of(audio, t0, end_sec):
    """Seconds between the audio at `end_sec` going out and now (None if unknown)."""
    wall_at = getattr(audio, "wall_at", None)
    sent = wall_at(end_sec) if wall_at else (t0 + end_sec if t0 else None)
    return round(time.time() - sent, 2) if sent else None


class Lines:
    """Subtitle lines for engines that only transcribe. show() updates a line while it is being
    heard; close() makes it final and, when an LLM is set, sends the English for it afterwards
    (the Japanese is shown first, the English arrives on the same line id)."""

    def __init__(self, args, emit, log, stop):
        from translate_llm import TranslationQueue, make_translator

        self.emit, self.log, self.stop, self.args = emit, log, stop, args
        self.n = 0
        self.first_seen = {}
        self.tq = None
        translator = make_translator(args, log)
        if translator:
            self.tq = TranslationQueue(translator, self._translated, log)
        else:
            log("No translation LLM is set, so only the Japanese line will show. Pick one in the settings.")

    def new_id(self):
        self.n += 1
        return self.n

    def show(self, i, ja, start, end):
        """A line still being heard (the engine may change it)."""
        if ja:
            self.emit(i, ja, "", False, start, None, self.first_seen.setdefault(i, time.time()), end=end)

    def close(self, i, ja, start, end, delay):
        if not ja:
            return
        seen = self.first_seen.pop(i, None) or time.time()
        if self.tq:
            self.emit(i, ja, "", True, start, None, seen, end=end, translating=True)
            self.tq.put(ja, (i, ja, start, end, seen, delay))
        else:
            self.emit(i, ja, "", True, start, delay, seen, end=end)

    def _translated(self, job, en, took):
        i, ja, start, end, seen, delay = job
        if not self.stop.is_set():
            self.emit(i, ja, en, True, start, None if delay is None else round(delay + took, 2), seen, end=end)

    def finish(self):
        if self.tq:
            self.tq.close(wait=not self.stop.is_set())  # the stream ended by itself: finish the last lines

"""Capture one program's audio on Windows (10 build 20348+ / 11) as 16 kHz mono s16le PCM.

Uses the process loopback API (ActivateAudioInterfaceAsync with "VAD\\Process_Loopback"), which
includes the program's child processes, so picking chrome.exe covers all of Chrome's tabs.
Pure ctypes: no extra packages. https://learn.microsoft.com/windows/win32/api/audioclientactivationparams/
"""

import ctypes
import os
import sys
import threading
import time
import uuid
from ctypes import wintypes

import psutil

RATE = 16000
HRESULT = ctypes.HRESULT
REFTIMES_PER_SEC = 10_000_000


def _guid(s):
    return (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(s).bytes_le)


IID_IUnknown = _guid("00000000-0000-0000-C000-000000000046")
IID_IAgileObject = _guid("94ea2b94-e9cc-49e0-c0ff-ee64ca8f5b90")
IID_Handler = _guid("41D949AB-9862-444A-80F6-C261334DA5EB")  # IActivateAudioInterfaceCompletionHandler
IID_IAudioClient = _guid("1CB9AD4C-DBFA-4c32-B178-C2F568A703B2")
IID_IAudioCaptureClient = _guid("C8ADBD64-E71E-48a0-A4DE-185C395CD317")


class _Params(ctypes.Structure):  # AUDIOCLIENT_ACTIVATION_PARAMS, process loopback variant
    _fields_ = [("type", wintypes.DWORD), ("pid", wintypes.DWORD), ("mode", wintypes.DWORD)]


class _PropVariant(ctypes.Structure):  # PROPVARIANT holding a VT_BLOB
    _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort), ("r3", ctypes.c_ushort),
                ("size", ctypes.c_ulong), ("data", ctypes.c_void_p)]


class _WaveFormat(ctypes.Structure):
    _fields_ = [("tag", wintypes.WORD), ("channels", wintypes.WORD), ("rate", wintypes.DWORD),
                ("avg_bytes", wintypes.DWORD), ("align", wintypes.WORD), ("bits", wintypes.WORD), ("size", wintypes.WORD)]


def _method(obj, index, *argtypes):
    """Method `index` of a COM object's vtable, callable as fn(obj, *args). Raises OSError on failure."""
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(HRESULT, ctypes.c_void_p, *argtypes)(vtbl[index])


def _activate(pid):
    """An IAudioClient that hears `pid` and its child processes."""
    done = threading.Event()
    _QI = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
    _Ref = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
    _Done = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)

    def qi(this, riid, out):
        want = bytes((ctypes.c_ubyte * 16).from_address(riid))
        if want in (bytes(IID_IUnknown), bytes(IID_IAgileObject), bytes(IID_Handler)):
            out[0] = this
            return 0
        out[0] = None
        return -2147467262  # E_NOINTERFACE

    # The handler lives on this stack frame until `done` fires, so reference counting can be a no-op.
    funcs = (_QI(qi), _Ref(lambda this: 1), _Ref(lambda this: 1), _Done(lambda this, op: done.set() or 0))
    vtbl = (ctypes.c_void_p * 4)(*[ctypes.cast(f, ctypes.c_void_p) for f in funcs])
    handler = ctypes.pointer(ctypes.c_void_p(ctypes.addressof(vtbl)))

    params = _Params(1, pid, 0)  # PROCESS_LOOPBACK, INCLUDE_TARGET_PROCESS_TREE
    prop = _PropVariant(vt=65, size=ctypes.sizeof(params), data=ctypes.addressof(params))  # VT_BLOB
    op = ctypes.c_void_p()
    fn = ctypes.windll.mmdevapi.ActivateAudioInterfaceAsync
    fn.restype = HRESULT
    fn.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    fn("VAD\\Process_Loopback", IID_IAudioClient, ctypes.byref(prop), handler, ctypes.byref(op))
    if not done.wait(5):
        raise OSError("Windows didn't answer the audio capture request")
    hr, client = ctypes.c_long(), ctypes.c_void_p()
    try:
        _method(op, 3, ctypes.POINTER(ctypes.c_long), ctypes.POINTER(ctypes.c_void_p))(
            op, ctypes.byref(hr), ctypes.byref(client))  # GetActivateResult
    finally:
        _method(op, 2)(op)  # Release
    if hr.value < 0:
        raise ctypes.WinError(hr.value)
    return client


def _capture(pid, out, stop):
    ole32 = ctypes.windll.ole32
    ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED
    try:
        client = _activate(pid)
        fmt = _WaveFormat(1, 1, RATE, RATE * 2, 2, 16, 0)  # PCM, mono, 16-bit
        # LOOPBACK | AUTOCONVERTPCM | SRC_DEFAULT_QUALITY: Windows resamples to our format for us.
        flags = 0x00020000 | 0x80000000 | 0x08000000
        _method(client, 3, ctypes.c_int, wintypes.DWORD, ctypes.c_longlong, ctypes.c_longlong,
                ctypes.c_void_p, ctypes.c_void_p)(client, 0, flags, REFTIMES_PER_SEC, 0, ctypes.byref(fmt), None)
        cap = ctypes.c_void_p()
        _method(client, 14, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(client, IID_IAudioCaptureClient, ctypes.byref(cap))
        get_buffer = _method(cap, 3, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint32),
                             ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p, ctypes.c_void_p)
        release_buffer = _method(cap, 4, ctypes.c_uint32)
        next_size = _method(cap, 5, ctypes.POINTER(ctypes.c_uint32))
        _method(client, 10)(client)  # Start

        data, frames, bflags, size = ctypes.c_void_p(), ctypes.c_uint32(), wintypes.DWORD(), ctypes.c_uint32()
        start, sent, last_check = time.monotonic(), 0, 0.0
        while not stop.is_set():
            next_size(cap, ctypes.byref(size))
            while size.value:
                get_buffer(cap, ctypes.byref(data), ctypes.byref(frames), ctypes.byref(bflags), None, None)
                n = frames.value * 2
                out.write(b"\0" * n if bflags.value & 2 else ctypes.string_at(data, n))  # 2 = SILENT
                release_buffer(cap, frames.value)
                sent += frames.value
                next_size(cap, ctypes.byref(size))
            # A program that isn't playing sends nothing; the engines expect a steady stream, so fill with silence.
            due = int((time.monotonic() - start) * RATE)
            if due - sent > RATE // 10:
                out.write(b"\0" * ((due - sent) * 2))
                sent = due
            if time.monotonic() - last_check > 1:
                last_check = time.monotonic()
                if not psutil.pid_exists(pid):
                    break
            time.sleep(0.02)
        _method(client, 11)(client)  # Stop
    except BrokenPipeError:
        pass  # the reader stopped listening
    except Exception as e:
        print(f"Program audio capture failed: {e}", file=sys.stderr, flush=True)  # the reader sees the stream end
    finally:
        try:
            out.close()
        except OSError:
            pass
        ole32.CoUninitialize()


def open_capture(pid, stop):
    """A file-like object of `pid`'s audio (16 kHz mono s16le) that ends when `stop` is set or the program exits."""
    r, w = os.pipe()
    out = os.fdopen(w, "wb", buffering=0)
    threading.Thread(target=_capture, args=(pid, out, stop), daemon=True).start()
    return os.fdopen(r, "rb")


def programs():
    """Programs with a visible window: [{pid, name, title}], one per program, biggest window title first."""
    user32 = ctypes.windll.user32
    found = {}

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        n = user32.GetWindowTextLengthW(hwnd)
        if not n or not user32.IsWindowVisible(hwnd) or user32.GetWindow(hwnd, 4):  # 4 = GW_OWNER: skip dialogs
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        found.setdefault(pid.value, buf.value)
        return True

    user32.EnumWindows(each, 0)
    out, seen = [], set()
    for pid, title in found.items():
        try:
            p = psutil.Process(pid)
            name = p.name()
            # Capture from the program's top process, so its whole process tree is heard.
            while (parent := p.parent()) and parent.name() == name:
                p = parent
        except psutil.Error:
            continue
        if p.pid in seen or p.pid == os.getpid() or name.lower() in ("explorer.exe", "textinputhost.exe",
                                                                       "applicationframehost.exe", "systemsettings.exe"):
            continue
        seen.add(p.pid)
        out.append({"pid": p.pid, "name": name, "title": title})
    return sorted(out, key=lambda x: x["name"].lower())


def icon_png(pid):
    """The program's icon as PNG bytes (its exe's first icon, usually 32x32), or None."""
    import struct
    import zlib
    shell32, user32, gdi32 = ctypes.windll.shell32, ctypes.windll.user32, ctypes.windll.gdi32
    shell32.ExtractIconExW.argtypes = [wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.HICON), ctypes.POINTER(wintypes.HICON), wintypes.UINT]
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.GetIconInfo.argtypes = [wintypes.HICON, ctypes.c_void_p]
    user32.DestroyIcon.argtypes = [wintypes.HICON]
    gdi32.GetObjectW.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p]
    gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
    gdi32.DeleteObject.argtypes = [wintypes.HANDLE]

    class ICONINFO(ctypes.Structure):
        _fields_ = [("fIcon", wintypes.BOOL), ("x", wintypes.DWORD), ("y", wintypes.DWORD),
                    ("mask", wintypes.HBITMAP), ("color", wintypes.HBITMAP)]

    class BITMAP(ctypes.Structure):
        _fields_ = [("type", wintypes.LONG), ("w", wintypes.LONG), ("h", wintypes.LONG), ("wbytes", wintypes.LONG),
                    ("planes", wintypes.WORD), ("bpp", wintypes.WORD), ("bits", ctypes.c_void_p)]

    class BMIH(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("w", wintypes.LONG), ("h", wintypes.LONG), ("planes", wintypes.WORD),
                    ("bpp", wintypes.WORD), ("comp", wintypes.DWORD), ("img", wintypes.DWORD), ("xp", wintypes.LONG),
                    ("yp", wintypes.LONG), ("used", wintypes.DWORD), ("imp", wintypes.DWORD)]

    try:
        path = psutil.Process(pid).exe()
    except psutil.Error:
        return None
    icon = wintypes.HICON()
    if shell32.ExtractIconExW(path, 0, ctypes.byref(icon), None, 1) < 1 or not icon:
        return None
    info = ICONINFO()
    try:
        if not user32.GetIconInfo(icon, ctypes.byref(info)):
            return None
        bm = BITMAP()
        gdi32.GetObjectW(info.color, ctypes.sizeof(bm), ctypes.byref(bm))
        w, h = bm.w, bm.h
        hdr = BMIH(ctypes.sizeof(BMIH), w, -h, 1, 32, 0)  # negative height: rows top-down
        raw = (ctypes.c_ubyte * (w * h * 4))()
        dc = user32.GetDC(None)
        ok = gdi32.GetDIBits(dc, info.color, 0, h, raw, ctypes.byref(hdr), 0)
        user32.ReleaseDC(None, dc)
        if not ok:
            return None
        px = bytearray(raw)
        if not any(px[3::4]):  # an old icon without alpha: show it opaque
            px[3::4] = b"\xff" * (w * h)
        px[0::4], px[2::4] = bytes(px[2::4]), bytes(px[0::4])  # BGRA -> RGBA
        rows = b"".join(b"\0" + bytes(px[y * w * 4:(y + 1) * w * 4]) for y in range(h))
        chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
    finally:
        for b in (info.color, info.mask):
            if b:
                gdi32.DeleteObject(b)
        user32.DestroyIcon(icon)


if __name__ == "__main__":  # self-check: list programs, then record 5 s from one: python app_audio.py <pid>
    import wave
    if len(sys.argv) < 2:
        for x in programs():
            print(x["pid"], x["name"], "-", x["title"][:60])
        sys.exit()
    stop = threading.Event()
    f = open_capture(int(sys.argv[1]), stop)
    pcm = f.read(RATE * 2 * 5)
    stop.set()
    assert len(pcm) == RATE * 2 * 5, f"got {len(pcm)} bytes"
    with wave.open("capture-test.wav", "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(RATE), w.writeframes(pcm)
    peak = max(abs(int.from_bytes(pcm[i:i + 2], "little", signed=True)) for i in range(0, len(pcm), 2))
    print(f"wrote capture-test.wav, peak {peak} (0 means silence)")

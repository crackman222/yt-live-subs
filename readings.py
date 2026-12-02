"""Furigana and romaji for Japanese text, using pykakasi (offline, no API)."""

import re

import pykakasi

_kks = pykakasi.kakasi()
_KANJI = re.compile(r"[㐀-䶿一-鿿豈-﫿々〆ヶ]")
_PUNCT = {"、": ",", "。": ".", "？": "?", "！": "!", "「": '"', "」": '"', "『": '"', "』": '"', "・": " ", "…": "..."}
# Particles that are spelled differently from how they are said.
_PARTICLES = {"は": "wa", "を": "o", "へ": "e"}


def _hepburn(hira):
    return "".join(x["hepburn"] for x in _kks.convert(hira)) if hira else ""


def _ruby(orig, hira):
    """Split one word into [text, reading] parts, keeping kana outside the ruby.

    持って / もって  ->  [["持", "も"], ["って", ""]]
    """
    if not _KANJI.search(orig) or not hira or hira == orig:
        return [[orig, ""]]
    pre = 0
    while pre < min(len(orig), len(hira)) - 1 and orig[pre] == hira[pre] and not _KANJI.match(orig[pre]):
        pre += 1
    suf = 0
    while (suf < min(len(orig), len(hira)) - pre - 1 and orig[-1 - suf] == hira[-1 - suf]
           and not _KANJI.match(orig[-1 - suf])):
        suf += 1
    core_o = orig[pre:len(orig) - suf]
    core_h = hira[pre:len(hira) - suf]
    parts = []
    if pre:
        parts.append([orig[:pre], ""])
    parts.append([core_o, core_h])
    if suf:
        parts.append([orig[len(orig) - suf:], ""])
    return parts


def annotate(text):
    """Return (parts, romaji) for a Japanese string.

    parts: list of [text, furigana] pairs; furigana is "" where none is needed.
    romaji: Hepburn romaji with spaces between words and particles spelled as said.
    """
    if not text:
        return [], ""
    parts, words = [], []
    double_next = False
    for tok in _kks.convert(text):
        orig, hira = tok["orig"], tok["hira"]
        parts.extend(_ruby(orig, hira))

        if orig in _PUNCT or all(c in _PUNCT for c in orig):
            words.append("".join(_PUNCT.get(c, c) for c in orig))
            continue
        if orig in _PARTICLES:
            words.append(_PARTICLES[orig])
            continue
        trailing_tsu = hira.endswith("っ") or hira.endswith("ッ")
        rom = _hepburn(hira[:-1] if trailing_tsu else hira) if hira else tok["hepburn"]
        if double_next and rom and rom[0] in "bcdfghjkmnpqrstvwz":
            rom = ("t" if rom.startswith("ch") else rom[0]) + rom
        if double_next and words:
            words[-1] += rom  # 持っ + ていない -> motteinai
        else:
            words.append(rom)
        double_next = trailing_tsu

    # Merge neighbouring plain-text parts to keep the payload small.
    merged = []
    for t, r in parts:
        if merged and not r and not merged[-1][1]:
            merged[-1][0] += t
        else:
            merged.append([t, r])

    romaji = ""
    for w in words:
        if not w:
            continue
        if romaji and w not in {",", ".", "?", "!", "...", '"'} and not romaji.endswith(" "):
            romaji += " "
        romaji += w
    return merged, romaji.strip()


if __name__ == "__main__":
    import sys
    for line in sys.argv[1:] or ["持っていない場合は50円の学校販売のパンを買う。東京タワーに行きました。"]:
        p, r = annotate(line)
        print("".join(f"{t}[{f}]" if f else t for t, f in p))
        print(r)

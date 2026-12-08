# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Primary: Japanese learners who watch Japanese YouTube live streams and videos to practice listening, using furigana, romaji and English as a study aid. Secondary: casual viewers who just want to follow Japanese streams in English. Design decisions favor the learner first.

## Product Purpose

yt-live-subs shows live subtitles for Japanese YouTube streams: the Japanese line (optional furigana and romaji) with the English translation under it, in step with the video. Success is a learner who can follow a live stream in real time and tell what was said, how it is read, and what it means.

## Positioning

- Live Japanese line plus furigana and romaji plus English translation together, built for learning rather than plain captions.
- Floating overlay that follows whatever YouTube video is open in the user's own browser, via a bridge extension.
- Runs on the user's own computer with their own Soniox API key (about $0.18 per hour of audio); a free offline Whisper engine is also included.
- Search YouTube or paste a link inside the tool and switch streams without leaving the page.

## Operating Context

Python app (`live_subs.py`, `overlay.py`) using yt-dlp, ffmpeg and Soniox real-time translation. It serves a local page at http://127.0.0.1:8765 (`static/index.html`) with the video, subtitles and a transcript. A second mode, `overlay.py`, shows an always-on-top subtitle window, fed by a Chrome/Edge/Firefox bridge extension (`extension/`). Closing the page stops the stream so Soniox stops charging.

## Capabilities and Constraints

- Per-part toggles: 日本語 / Furigana / Romaji / English, remembered between visits.
- Sync delay control, pop-out subtitles window, transcript download.
- Interim text shows faded while the speaker is still talking, then firms up.
- Pausing the embedded player pauses subtitles (not for videos on youtube.com).
- The extension talks only to 127.0.0.1.
- Undecided: whether the overlay and the local page should share one visual language.

## Brand Commitments

None established. Name: yt-live-subs.

## Evidence on Hand

Public GitHub repo with LICENSE and README. No testimonials, user counts or benchmarks; do not fabricate any.

## Product Principles

- Learner first: readings and translation are the point, and every part can be hidden for self-testing.
- Subtitles must stay readable over live video, without hiding what the viewer is watching.
- Stay in step with the speech: fast, honest about what is still uncertain (interim vs. final text).
- Local and transparent: the user's own key, their own machine, a clear cost.
- Setup must be clear enough for strangers to install from the README.

## Accessibility & Inclusion

Users are non-native readers of Japanese, so readings must stay legible at small sizes. No product-specific standard established.

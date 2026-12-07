# Live YouTube subtitles (Japanese → English)

Watch a Japanese YouTube live stream with live subtitles: the Japanese line (with optional furigana and romaji) and the English translation under it. Built for learning Japanese.

```
YouTube live ──yt-dlp──▶ ffmpeg (16 kHz audio) ──▶ Soniox real-time translation
   ──▶ furigana + romaji added on your computer ──▶ subtitle page in your browser
```

Speech recognition and translation use **Soniox** (about $0.18 per hour of audio). A free offline engine (Whisper, on your CPU) is also included; it's slower and its English is weaker.

## Setup (once)

1. Install **Python 3.9+** and **ffmpeg**
   - macOS: `brew install python ffmpeg`
   - Windows: `winget install Python.Python.3.12 Gyan.FFmpeg`
   - Linux: `sudo apt install python3-pip ffmpeg`
2. In this folder:
   ```
   python3 -m pip install -r requirements.txt
   ```
3. Create a Soniox account and an API key at https://console.soniox.com. The first time you run the app it asks for the key (typing is hidden) and saves it to `~/.cache/yt-live-subs/soniox_key`. You can also set `SONIOX_API_KEY` instead, or copy `.env.example` to `.env` and put the key there.

## Run

```
python3 live_subs.py "https://www.youtube.com/watch?v=VIDEO_ID"
```

Or run `python3 live_subs.py` with no link and use the box at the top of the page: paste a link, or type words to search YouTube and pick a result. Pasting a new link or choosing another result at any time switches to that stream. Search uses yt-dlp, so it needs no YouTube API key; it also uses YouTube's “Live now” filter, so a channel's current stream is listed at the top.

A page opens at http://127.0.0.1:8765 with the video, subtitles on top and a transcript on the right. Text appears while the person is still speaking (faded) and firms up as Soniox becomes sure. Press Ctrl+C in the terminal to stop. Closing the page stops the stream after a few seconds, so Soniox stops charging; reloading the page keeps it running.

On the page:
- **日本語 / Furigana / Romaji / English** turn each part on or off. Your choices are remembered. Tip: hide English to test yourself, then turn it back on.
- **Sync +Ns** holds subtitles back if they show up before the speech in the video.
- **Pop out subtitles** opens a subtitles-only window. Use it when a stream can't be embedded: watch on youtube.com and put the window under the video.
- **Save transcript** downloads every line (Japanese, reading, romaji, English) as a text file.

For normal (not live) videos, pausing the embedded video pauses the subtitles too, so they stay in step. This only works with the embedded player, not a video playing on youtube.com.

It also works on normal videos and local files, played at real speed: `python3 live_subs.py lecture.mp4 --realtime`.

## Overlay mode: subtitles floating over your browser

`overlay.py` is a second way to use the app. Instead of a web page, it shows only the subtitles in a small window that stays on top of everything, and it follows whatever YouTube video you're watching in Chrome, Edge or Firefox. You don't paste any links.

**One-time setup: install the bridge extension.** It tells the overlay which YouTube video is open and whether it's playing, paused or skipped ahead. It only talks to the overlay on your own computer (127.0.0.1).
1. Open `chrome://extensions` (or `edge://extensions` in Edge).
2. Turn on **Developer mode**.
3. Click **Load unpacked** and pick the `extension` folder inside this folder.

**Firefox** (version 140 or newer) uses the same `extension` folder:
1. Open `about:debugging#/runtime/this-firefox`.
2. Click **Load Temporary Add-on…** and pick `extension/manifest.json`.
3. Firefox can leave the extension's access to YouTube turned off, and then the overlay never sees your tab. If the extension's toolbar icon shows a red **!**, click it, allow access, then reload the YouTube tab. (You can also turn it on in `about:addons` → **Live Subtitles Bridge** → **Permissions**.)

Firefox removes temporary add-ons when it restarts, so you'll repeat steps 1 and 2 after each restart. To keep it installed for good, Firefox needs the add-on signed. You can do that for free by uploading the folder as an unlisted add-on at addons.mozilla.org, or use Firefox Developer Edition with `xpinstall.signatures.required` set to `false` in `about:config`.

**Run it:** double-click `start_overlay.bat` (or run `python overlay.py`), then play a YouTube video. The extension's icon shows a green **ON** when it's connected.

- **Follows the video:** for live streams it listens from the live edge and holds subtitles back to match how far behind live your player is ("Auto-sync"). For normal videos it starts where you are, stops when you pause and restarts when you skip. Ads pause it.
- **Which tab:** the YouTube tab you're looking at. If you switch to another tab or app, it keeps following the last YouTube video.
- **Move it** by dragging. **Scroll** to change the text size, **Ctrl+scroll** to change the width. Position and settings are remembered.
- **Right-click** for: 日本語 / Furigana / Romaji / English, show earlier or later, see-through background, lock, hide, quit. Keys while it's focused: `j` `f` `r` `e` toggle the parts, `+`/`-` size, `[`/`]` timing, `Esc` quits.
- **Lock** (Windows) lets clicks pass through to the video underneath. **Ctrl+Alt+L** unlocks it, **Ctrl+Alt+H** hides or shows it.
- It uses the same engine and Soniox key as the main app (`--engine whisper` works too). Subtitles need normal playback speed for non-live videos.
### Use it from a phone or another computer

By default the page listens only on this computer. To reach it from another device on the same Wi-Fi, start it with `--host 0.0.0.0`:

```
python3 live_subs.py --host 0.0.0.0 "https://www.youtube.com/watch?v=VIDEO_ID"
```

The terminal then prints an address such as `http://192.168.1.20:8765/`; open that on the other device. If it doesn't load, allow inbound TCP port 8765 in your firewall (Windows asks the first time; on Linux, `sudo ufw allow 8765/tcp`; on macOS, allow Python in System Settings → Network → Firewall).

Anyone on your network can open the page and start streams, and Soniox charges go to your key. Don't expose the port to the internet.

## Options

| Option | Default | What it does |
|---|---|---|
| `--engine soniox/whisper` | `soniox` | `whisper` is free and offline (needs `pip install -r requirements-offline.txt`, a one-time model download, and a decent CPU; see [Offline models](#offline-models)). Pressing Enter at the key prompt also switches to it. |
| `--soniox-key KEY` | saved key | Use this key for this run. |
| `--soniox-model` | `stt-rt-v6` | Soniox real-time model name. |
| `--source ja` / `--target en` | ja → en | Spoken language and translation language. |
| `--port 8765` | 8765 | Port for the subtitle page. |
| `--host 0.0.0.0` | `127.0.0.1` | Address to listen on. Use `0.0.0.0` to reach the page from other devices on your local network. |
| `--no-browser` | off | Don't open the page automatically. |
| `--model small` | small | Whisper engine only: which model to use. See [Offline models](#offline-models). |
| `--english-only` | off | Whisper engine only: skip the Japanese line, about 2x faster. |

## Offline models

The models are OpenAI's Whisper weights converted to ONNX by the [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) project, and are downloaded from its [asr-models release](https://github.com/k2-fsa/sherpa-onnx/releases/tag/asr-models). The Whisper engine downloads its model the first time you use it and keeps it in the `models` folder inside this project, one folder per model. Later runs use that copy and download nothing. If a download is cut off, the next run continues where it stopped.

| `--model` | Download | Notes |
|---|---|---|
| `tiny` | 110 MB | Fastest, least accurate. For slow computers. |
| `base` | 200 MB | |
| `small` | 610 MB | Default. A good balance on most computers. |
| `medium` | 1.8 GB | More accurate, roughly 3x slower than `small`. |
| `large-v1`, `large-v2`, `large-v3` | 1.0 to 1.1 GB | Most accurate, but too slow for live streams on most CPUs. Fine with `--realtime` files if you can wait. |
| `turbo` | 540 MB | Fast and good Japanese, but it was not trained to translate, so the English line is poor. |

- To free space, delete a model's folder (for example `models/whisper-medium`). It downloads again if you use it later.
- To keep models somewhere else, set `YT_LIVE_SUBS_CACHE` to a folder path.
- English-only Whisper models (`*.en`, `distil-*`) aren't offered because they can't understand Japanese.

## What to expect

- **Delay:** with Soniox, words show up while they're spoken and each sentence's English usually lands within a second or two of the sentence ending (Soniox waits for a pause before it finalizes). The offline Whisper engine shows each sentence about 3 to 4 seconds after it ends, all at once.
- **Furigana and romaji** are generated on your computer by pykakasi from the Japanese text. They're right for most words but can pick the wrong reading for names and some kanji with several readings. Long vowels are written as spelled in kana (とうきょう → toukyou).
- **Wrong key:** the page shows "Soniox rejected the API key" and the saved key is deleted, so the next run asks again.
- **Can't find the stream:** YouTube changes often. Update with `python3 -m pip install -U yt-dlp`.

## License

MIT, see [LICENSE](LICENSE). 

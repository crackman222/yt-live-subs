# Live YouTube subtitles (Japanese → English)

Watch a Japanese YouTube live stream with live subtitles: the Japanese line (with optional furigana and romaji) and the English translation under it. Built for learning Japanese.

```
YouTube live ──yt-dlp──▶ ffmpeg (16 kHz audio) ──▶ Soniox real-time translation
   ──▶ furigana + romaji added on your computer ──▶ subtitle page in your browser
```

Speech recognition and translation use **Soniox** (about $0.18 per hour of audio). A free local mode that runs on your own computer is also included; see [Local mode](#local-mode-free-offline).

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
- **Pop out subtitles** opens a subtitles-only window. Use it when a stream can't be embedded: watch on youtube.com and put the window under the video.
- **Save transcript** downloads every line (Japanese, reading, romaji, English) as a text file.

**Subtitles line up with the video by themselves; there is no sync setting.**
- Normal videos: the app sends the audio to Soniox a few seconds ahead of the embedded player, so each line is ready before it's spoken, and shows it when the player reaches that moment. The head start adjusts itself to how fast the engine answers. Pausing holds the audio, and skipping restarts it at the new spot.
- Live streams: the audio comes from the live edge, and the player runs a few seconds behind it. The app reads that gap from the player and holds each line until the video gets there.
- A program's sound (**Listen to an app**), or a video that can't play on the page: the sound is heard as it's captured, so lines show as soon as they're ready, about a second or two after the speech.

The line under the controls says which of these is running. `[` and `]` nudge subtitles by half a second, in case the automatic timing is off (please say so if you need them).

It also works on normal videos and local files, played at real speed: `python3 live_subs.py lecture.mp4 --realtime`.

## App window: subtitles over any program (Windows)

The app window needs PySide6 (Qt for Python, about 500 MB installed because it brings its own Chromium): `python -m pip install PySide6`. Then double-click `start_app.bat` (or run `python live_subs.py --app`).

The same page opens in its own window instead of the browser, so YouTube links, search and the embedded player work as before. Click **Listen to an app** and pick the program that's playing the sound, such as Chrome, a video player or a game. The app hears only that program (and its child processes, so every Chrome tab counts), and the subtitles appear in a see-through window that stays on top of everything. It sits at the bottom of that program's window, moves when you move it and hides while it's minimized. **Pop out subtitles** opens the same overlay for a YouTube video playing in the app.

The overlay:
- **Drag** to move it (over a program's window, it remembers the spot relative to that window). **Double-click** puts it back in the default spot.
- **Scroll** to change the text size, and **Ctrl+scroll** to change the width.
- **Right-click** it, or the tray icon, for options: which layers show (日本語, furigana, romaji, English, previous line), a dark box or outlined text with no box, sticking to the program's window, lock, and hide. `J` `F` `R` `E` toggle layers while it has focus. The layer toggles are the same ones as on the main window, so changing one changes both.
- **Ctrl+Alt+L** locks it: clicks go through to whatever is underneath. **Ctrl+Alt+H** (or Esc) hides it, and clicking the tray icon brings it back. Both shortcuts work anywhere.
- Closing the main window quits the app. The app window keeps its own cookies, so you can sign in to YouTube inside it for members-only streams.

It needs Windows 10 (build 20348) or Windows 11, and no browser extension. Since it hears the whole program, keep other sound in that program quiet while you watch. In the browser version, **Listen to an app** works too, but the subtitles stay on the page.

## Overlay mode: subtitles floating over your browser (older, uses the browser extension)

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
| `--engine soniox/deepgram/openai/azure/whisper` | the one picked in Settings (first run: `soniox`) | Which speech service to use. See [Other speech services](#other-speech-services-and-translation-models). `whisper` is free and offline (needs `pip install -r requirements-offline.txt`, a one-time model download, and a decent CPU; see [Offline models](#offline-models)). Pressing Enter at the key prompt also switches to it. |
| `--soniox-key KEY` | saved key | Use this key for this run. |
| `--soniox-model` | `stt-rt-v6` | Soniox real-time model name. |
| `--source ja` / `--target en` | ja → en | Spoken language and translation language. |
| `--port 8765` | 8765 | Port for the subtitle page. |
| `--host 0.0.0.0` | `127.0.0.1` | Address to listen on. Use `0.0.0.0` to reach the page from other devices on your local network. |
| `--no-browser` | off | Don't open the page automatically. |
| `--model small` | small | Whisper engine only: which model to use. See [Offline models](#offline-models). |
| `--model-dir PATH` | none | Whisper engine only: load a Whisper ONNX export from a folder instead, such as Kotoba-Whisper. Japanese only. See [Local mode](#local-mode-free-offline). |
| `--english-only` | off | Whisper engine only: skip the Japanese line, about 2x faster. Not with `--llm`. |
| `--device cpu/cuda/dml` | `cpu` | Where the `--model-dir` model runs. `cuda` = NVIDIA GPU (faster-whisper or ONNX), `dml` = DirectML (ONNX models on Windows, any DirectX 12 GPU). See [Run Whisper on the GPU](#run-whisper-on-the-gpu). |
| `--llm MODEL` | none | Translate the Japanese lines with this LLM, for example `qwen3:4b`. Without `--engine` it turns on the Whisper engine (local mode). See [Local mode](#local-mode-free-offline). |
| `--llm-url URL` | `http://127.0.0.1:11434` | The LLM server. Ollama's address, or any OpenAI-compatible server whose URL ends in `/v1` (llama.cpp's `llama-server`, LM Studio, vLLM, a cloud API). Also `LLM_URL`. |
| `--llm-api auto/ollama/openai/anthropic` | `auto` | Which API to speak. `auto` picks `anthropic` for api.anthropic.com, `openai` when the URL ends in `/v1`, otherwise `ollama`. |
| `--deepgram-key`, `--openai-key`, `--azure-key`, `--azure-region` | saved key | Keys for this run only (or the matching `DEEPGRAM_API_KEY`, `OPENAI_API_KEY`, `AZURE_SPEECH_KEY`, `AZURE_SPEECH_REGION`). Normally you enter them in Settings instead. |
| `--llm-key KEY` | none | API key, if the server needs one. Also `LLM_API_KEY` (or put it in `.env`). |
| `--llm-context N` | 3 | How many earlier lines (with their translations) are sent along, so names and topics stay consistent. |
| `--llm-gpu` | off | Let Ollama use the GPU too. Off by default, so the LLM stays on the CPU and the GPU is free for Whisper. |

## Other speech services and translation models (DEV)

Press **Settings** on the page (top right) to pick the speech service and the translation model. Keys typed there are saved on this computer only, in `~/.cache/yt-live-subs/` (one `<service>_key` file each, outside the project folder), and the page can never read them back. The choice is remembered and applies the next time you press Start. Soniox stays the default.

| Speech service | Translates by itself? | Needs | Roughly |
|---|---|---|---|
| Soniox | yes | API key | $0.18/h |
| Azure Speech Translation (UNTESTED) | yes | key and region (e.g. `japaneast`) and `pip install azure-cognitiveservices-speech` | $2.50/h |
| Deepgram Nova-3 (UNTESTED) | no, an LLM writes the English | API key | $0.46/h |
| OpenAI realtime transcription (`gpt-4o-transcribe`) (UNTESTED) | no, an LLM writes the English | API key | $0.36/h |
| Local Whisper | Whisper can translate, or an LLM can | nothing | free |

The prices are rough and only feed the cost badge; check each provider's price page.

When the speech service only transcribes, pick a **translation model**: Ollama (local), OpenAI, Anthropic (Claude, through its own Messages API), Google Gemini, OpenRouter, or any OpenAI-compatible server. Each has its own key and model field. Claude models read text only, so they work as translators, not as speech services. Use a small, fast model (for example `claude-haiku-4-5`, `gpt-5-mini`, `gemini-2.5-flash`), because every line waits for it. Model names change often; type any name the provider lists.

Adding another speech service is one file: `engine_<name>.py` with `run(args, key, audio, emit, status, log, stop)`, plus one entry in `providers.py`. `engine_deepgram.py` is the shortest example for a transcribe-only service, `engine_azure.py` for one that translates too.

`python providers_test.py` checks all of this against fake servers. Azure's check uses a fake of Microsoft's SDK, so the real Azure, Deepgram and OpenAI services have not been tried yet; OpenAI's realtime API changes often, so check that first if it fails.

## Local mode (free, offline)

Local mode needs two models on your computer:

1. **A Japanese speech recognition (ASR) model** that turns the audio into Japanese text. The recommended one is [Kotoba-Whisper v2.0](https://huggingface.co/kotoba-tech/kotoba-whisper-v2.0), a Whisper large-v3 distilled for Japanese.
2. **A local LLM** that translates the Japanese lines into English, for example `qwen3:4b` in [Ollama](https://ollama.com).

Doing it in two steps is usually more accurate than a small all-in-one model such as Whisper `small` with its built-in translation: a Japanese-only ASR model writes a cleaner transcript, and an LLM writes more natural English than Whisper's translate mode. The cost is extra delay, because each sentence is recognised first and then translated. Soniox still does both in one step, with less delay, in the cloud.

In short: **local mode = Japanese ASR + local LLM.** The Japanese line shows as soon as it's recognised (with furigana and romaji, which you can toggle as usual), and the English fills in a moment later when the LLM has translated it. Without `--llm`, the Whisper engine still uses Whisper's own translation as before, and Kotoba-Whisper gives Japanese only.

### Quick start (Kotoba-Whisper on the GPU + Qwen3 on the CPU)

This is the setup that fits a laptop like an i7-1165G7 with 16 GB of RAM and a 2 GB MX450: Whisper uses the GPU, the LLM uses the CPU and RAM, so they don't fight over the same chip.

1. Install [Ollama](https://ollama.com/download). To keep its models off a full C: drive, first set `OLLAMA_MODELS` to a folder on D: (Windows: Settings > System > About > Advanced system settings > Environment Variables, add `OLLAMA_MODELS` = `D:\ollama\models`), then restart Ollama.
2. Download the translation model: `ollama pull qwen3:4b` (about 2.5 GB). `qwen3:8b` (about 5 GB) translates a bit better but is roughly twice as slow on a laptop CPU.
3. Download Kotoba-Whisper as in [Kotoba-Whisper (faster-whisper)](#kotoba-whisper-faster-whisper-recommended) below, and set up the GPU as in [Run Whisper on the GPU](#run-whisper-on-the-gpu).
4. Run:
   ```
   python live_subs.py --model-dir D:\HF\kotoba-whisper-v2.0-faster --device cuda --llm qwen3:4b
   ```
   (`--llm` switches to local mode by itself, so `--engine whisper` isn't needed.) Leave out `--device cuda` to run Whisper on the CPU, which is slower and shares the CPU with the LLM.

The page's engine label shows `Local · Whisper + qwen3:4b`. While a line is waiting for its English, the English slot shows a faded `…`.

**How translation works.** Each finished Japanese line goes to the LLM with the last few lines and their translations, so names and the topic stay consistent. Qwen3's "thinking" is turned off, because it would add seconds per line for no benefit here. If the LLM can't keep up during nonstop speech, the oldest waiting lines are shown without English (the terminal says so) instead of letting the subtitles drift further and further behind; a smaller model fixes that. For normal videos the automatic timing measures the full delay (recognition plus translation) and plays the video that much behind the audio, so lines still appear on time.

**Other models and servers.** Any instruction-following model works, since the prompt is plain: try `gemma3:4b`, `qwen2.5:3b`, or a Japanese-tuned model. Any OpenAI-compatible server works too, for example llama.cpp:
```
llama-server -m D:\models\Qwen3-4B-Q4_K_M.gguf --port 8080
python live_subs.py --model-dir D:\HF\kotoba-whisper-v2.0-faster --llm qwen3 --llm-url http://127.0.0.1:8080/v1
```
For a cloud API, pass its `/v1` URL and put the key in `LLM_API_KEY`. That isn't offline any more, but it's still separate from Soniox.

**Status:** the translation step was tested here against a stand-in server that speaks Ollama's and the OpenAI API; it hasn't run with a real Qwen3 model yet, and the GPU options haven't run on a real GPU yet.

### Kotoba-Whisper (faster-whisper, recommended)

kotoba-tech publishes an official [faster-whisper version](https://huggingface.co/kotoba-tech/kotoba-whisper-v2.0-faster) (1.5 GB). It runs on the CPU with int8, or on an NVIDIA GPU with `--device cuda`.

1. `python -m pip install -r requirements-offline.txt`
2. `hf download kotoba-tech/kotoba-whisper-v2.0-faster --local-dir D:\HF\kotoba-whisper-v2.0-faster`
3. `python live_subs.py --engine whisper --model-dir D:\HF\kotoba-whisper-v2.0-faster`

`--model-dir` picks faster-whisper when the folder has a `model.bin`, and ONNX otherwise.

### Run Whisper on the GPU

- **faster-whisper on an NVIDIA GPU (`--device cuda`):** install NVIDIA's runtime libraries with `python -m pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"` (about 1 GB, so check you have room; on Windows the app finds them by itself). It runs with `int8_float16`, which keeps Kotoba-Whisper under about 1 GB of video memory, so it fits a 2 GB card. A recent NVIDIA driver is needed.
- **ONNX models:** `--device cuda` needs `onnxruntime-gpu` instead of `onnxruntime`; `--device dml` needs `onnxruntime-directml` (Windows, works with any DirectX 12 GPU and needs no CUDA install). Install only one onnxruntime package at a time. If the GPU provider isn't available, it falls back to the CPU and says so.

### Kotoba-Whisper (ONNX)

1. `python -m pip install -r requirements-offline.txt`
2. Download the model, for example to `D:\HF`:
   ```
   hf download elkalb/kotoba-whisper-v2.0-ONNX --local-dir D:\HF\kotoba-whisper-v2.0-onnx
   ```
3. Run:
   ```
   python live_subs.py --engine whisper --model-dir D:\HF\kotoba-whisper-v2.0-onnx
   ```

Any Whisper exported with Optimum or for Transformers.js (an `onnx` folder with `encoder_model` and `decoder_model_merged`, plus `tokenizer.json`) works the same way. On a 4-core laptop CPU (i7-1165G7), an 8-second sentence takes about 6 seconds, so during nonstop speech the subtitles fall about 10 seconds behind.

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

- **Delay:** with Soniox, words show up while they're spoken and each sentence's English usually lands within a second or two of the sentence ending (Soniox waits for a pause before it finalizes). The offline Whisper engine shows each sentence about 3 to 4 seconds after it ends, all at once (longer with Kotoba-Whisper on a laptop CPU). In local mode with `--llm`, the Japanese shows at that point and the English follows a few seconds later, depending on the LLM's size and your CPU.
- **Furigana and romaji** are generated on your computer by pykakasi from the Japanese text. They're right for most words but can pick the wrong reading for names and some kanji with several readings. Long vowels are written as spelled in kana (とうきょう → toukyou).
- **Wrong key:** the page shows "Soniox rejected the API key" and the saved key is deleted, so the next run asks again.
- **Can't find the stream:** YouTube changes often. Update with `python3 -m pip install -U yt-dlp`.

## License

MIT, see [LICENSE](LICENSE). 

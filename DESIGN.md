---
name: yt-live-subs
description: A quiet study tool: neutral system-UI chrome around a black video stage, with color-coded live subtitles.
colors:
  signal-red: "#ff0000"
  signal-red-text: "#c20000"
  signal-red-text-night: "#ff6b6b"
  romaji-text: "#35598f"
  romaji-text-night: "#9fc3f0"
  live-red: "#dc2626"
  error-red: "#b91c1c"
  error-text: "#b91c1c"
  error-text-night: "#ff8a8a"
  paper: "#f6f5f2"
  panel: "#ffffff"
  ink: "#1d1d1f"
  muted: "#6b6b70"
  hairline: "#e3e2de"
  night: "#141416"
  night-panel: "#1d1d20"
  night-ink: "#ececee"
  night-muted: "#9a9aa2"
  night-hairline: "#2e2e33"
  stage-black: "#000000"
  stage-muted: "#aaaaaa"
  sub-scrim: "rgba(0,0,0,.72)"
  sub-ja: "#ffe9a8"
  sub-en: "#ffffff"
  sub-romaji: "#b9d7ff"
typography:
  body:
    fontFamily: "system-ui, -apple-system, 'Segoe UI', 'Hiragino Sans', 'Noto Sans JP', sans-serif"
    fontSize: "15px"
    fontWeight: 400
    lineHeight: 1.5
  title:
    fontFamily: "system-ui, -apple-system, 'Segoe UI', 'Hiragino Sans', 'Noto Sans JP', sans-serif"
    fontSize: "16px"
    fontWeight: 650
  label:
    fontFamily: "system-ui, -apple-system, 'Segoe UI', 'Hiragino Sans', 'Noto Sans JP', sans-serif"
    fontSize: "13px"
    fontWeight: 400
  headline:
    fontFamily: "system-ui, -apple-system, 'Segoe UI', 'Hiragino Sans', 'Noto Sans JP', sans-serif"
    fontSize: "20px"
    fontWeight: 650
  body-small:
    fontFamily: "system-ui, -apple-system, 'Segoe UI', 'Hiragino Sans', 'Noto Sans JP', sans-serif"
    fontSize: "14px"
    fontWeight: 400
  transcript-ja:
    fontFamily: "system-ui, -apple-system, 'Segoe UI', 'Hiragino Sans', 'Noto Sans JP', sans-serif"
    fontSize: "17px"
    fontWeight: 400
    lineHeight: 2
  pill:
    fontFamily: "system-ui, -apple-system, 'Segoe UI', 'Hiragino Sans', 'Noto Sans JP', sans-serif"
    fontSize: "12px"
    fontWeight: 400
  caption:
    fontFamily: "system-ui, -apple-system, 'Segoe UI', 'Hiragino Sans', 'Noto Sans JP', sans-serif"
    fontSize: "11px"
    fontWeight: 600
    letterSpacing: "0.08em"
  subtitle-en:
    fontFamily: "system-ui, -apple-system, 'Segoe UI', 'Hiragino Sans', 'Noto Sans JP', sans-serif"
    fontSize: "24px"
    fontWeight: 600
    lineHeight: 1.3
  subtitle-ja:
    fontFamily: "system-ui, -apple-system, 'Segoe UI', 'Hiragino Sans', 'Noto Sans JP', sans-serif"
    fontSize: "22.8px"
    fontWeight: 400
    lineHeight: 1.9
rounded:
  sm: "4px"
  md: "6px"
  lg: "9px"
  xl: "10px"
  pill: "99px"
spacing:
  xs: "6px"
  sm: "10px"
  md: "16px"
components:
  button:
    backgroundColor: "transparent"
    textColor: "{colors.ink}"
    typography: "{typography.label}"
    rounded: "{rounded.md}"
    padding: "3px 10px"
  button-hover:
    backgroundColor: "transparent"
    textColor: "{colors.ink}"
  input-search:
    backgroundColor: "{colors.paper}"
    textColor: "{colors.ink}"
    typography: "{typography.label}"
    rounded: "{rounded.md}"
    padding: "3px 9px"
  pill:
    backgroundColor: "transparent"
    textColor: "{colors.muted}"
    rounded: "{rounded.pill}"
    padding: "2px 9px"
  pill-live:
    backgroundColor: "{colors.live-red}"
    textColor: "#ffffff"
    rounded: "{rounded.pill}"
    padding: "2px 9px"
  side-panel:
    backgroundColor: "{colors.panel}"
    textColor: "{colors.ink}"
    rounded: "{rounded.xl}"
  subtitle-box:
    backgroundColor: "{colors.sub-scrim}"
    textColor: "{colors.sub-en}"
    rounded: "{rounded.md}"
    padding: "0.25em 0.7em 0.35em"
---

# Design System: yt-live-subs

## Overview

**Creative North Star: "The Study Lamp"**

A quiet, neutral study tool. The interface is system-font chrome in warm paper or near-black, held in place by 1px hairlines, so the video and the subtitles carry all the color and attention. The product is for learners sitting with a live Japanese stream for a long time; nothing in the chrome should compete with a stream of changing text.

All expression is concentrated in one place: the subtitles. Each language layer has its own color (warm yellow Japanese, white English, pale-blue romaji), so the eye can find the layer it wants without reading labels. Everything else is flat, hairline-bordered and restrained. One signal red, borrowed from YouTube, marks focus and live state.

**Key Characteristics:**
- Flat by default: borders, not shadows, separate surfaces.
- Subtitle colors are a code, not decoration: yellow = Japanese, white = English, blue = romaji.
- Follows the OS light or dark setting; the video stage and subtitles are always dark.
- System fonts only, with Japanese fallbacks.
- Uncertain (interim) text is faded; firm text is solid.

## Colors

Warm paper neutrals with one red accent and a fixed trio of subtitle colors.

### Primary
- **Signal Red** (#ff0000): focus outline, hover border on buttons, and a 6-9% tint behind hovered search results and pending transcript lines. Same value in light and dark.
- **Signal Red Text** (#c20000 light, #ff6b6b dark): the same red darkened or lightened so small text clears 4.5:1. Used for the "Live now" label and the ok status pill. Signal Red itself stays for focus outlines and borders.
- **Live Red** (#dc2626): the LIVE pill fill. **Error Red** (#b91c1c): the error status pill. **Error Text** (#b91c1c light, #ff8a8a dark): error messages shown in the header title slot, with a next step in the copy.

### Neutral
- **Paper** (#f6f5f2): page background and input fill (light). **Night** (#141416) in dark.
- **Panel** (#ffffff): header, side panel, search dropdown (light). **Night Panel** (#1d1d20) in dark.
- **Ink** (#1d1d1f) text; **Night Ink** (#ececee) in dark.
- **Muted** (#6b6b70) secondary text, **Night Muted** (#9a9aa2) in dark.
- **Hairline** (#e3e2de) every border and divider; **Night Hairline** (#2e2e33) in dark.
- **Stage Black** (#000000): the video stage and the pop-out window. **Stage Muted** (#aaaaaa): secondary text on the stage's first-run state.

### Subtitle trio (fixed in both themes)
- **Sub Japanese** (#ffe9a8), **Sub English** (#ffffff), **Sub Romaji** (#b9d7ff), on **Sub Scrim** (rgba(0,0,0,.72)). Furigana is white at 90% opacity in the on-video subtitles.

### Named Rules
**The Red Is Rare Rule.** Signal Red appears only for focus, live state, and hover affirmation. It never fills a large area or a primary button.

**The Fixed Trio Rule.** On the stage the three subtitle colors do not change with the theme. Each layer keeps its hue family everywhere: in the transcript romaji is blue (Romaji Text, #35598f light, #9fc3f0 dark), never red. The hues are never reused for chrome. Their meaning is the product.

## Typography

**Font:** system-ui stack (system-ui, -apple-system, Segoe UI, Hiragino Sans, Noto Sans JP, sans-serif). No web fonts.

**Japanese:** every Japanese node carries `lang="ja"` (subtitle lines, the 日本語 label, and titles that contain kana), and `:lang(ja)` switches to the OS Japanese faces (Hiragino Sans, Yu Gothic UI, Meiryo, Noto Sans JP). Without it, Windows draws kanji with Chinese glyph forms. Japanese lines break between phrases (`word-break: auto-phrase`, `line-break: strict`). On the stage, the box sets `font-size: var(--fs)` and each line is sized in em, so the Size slider and the 0.8x older line both scale everything together.

**Character:** Invisible and native. Japanese glyph rendering comes from the OS, which is what learners already read.

### Hierarchy
- **Subtitle English** (600, 24px default, 1.3): the main on-video line; the user's Size slider (14-44px) scales every subtitle line from this value.
- **Subtitle Japanese** (400, 0.95x size, 1.9 line-height): tall line-height leaves room for furigana (ruby text at 0.5x).
- **Subtitle Romaji** (400, 0.62x size).
- **Furigana** (ruby): 0.5x the Japanese line on video with a 10px floor, white at 90%; 0.65x in the full text colour in the transcript. Never smaller than 10px.
- **Headline** (650, 20px): the first-run heading on the stage.
- **Title** (650, 16px): the app name only.
- **Body** (400, 15px, 1.5): base text. Transcript Japanese is 17px at line-height 2.
- **Body small** (400, 14px): first-run guidance and the embed hint (13px). Helper lines under controls (12px, Muted) explain jargon such as Sync.
- **Pill** (400, 12px, tabular numerals): status, engine/cost and delay-warning pills all share one size.
- **Label** (400, 13px): buttons, inputs, controls.
- **Caption** (600, 11px, 0.08em, uppercase): search result section headers; result metadata (11px, regular).

### Named Rules
**The Ruby Room Rule.** Japanese lines keep a line-height of at least 1.9 so furigana never collides with the line above.

## Layout

A header bar over a two-column main: the video stage (fluid, 16:9) and a fixed 400px side panel with controls above and the transcript below, with 16px gutters and padding. Under 900px it stacks to one column. The header wraps freely; the search form takes the flexible middle. Subtitles sit on the stage max(6%, 56px) from the bottom (clear of YouTube's control bar), centered, up to 1100px wide. Before video or lines arrive, the stage shows either the first-run sample or a centered "Finding the stream…" state. Full screen is the stage's own (the Full screen button in the panel), so the subtitles come along; YouTube's fullscreen button is turned off. Pop-out mode (`?mode=overlay`) hides everything but the subtitles, centered on black.

Spacing is small and tight (6, 8, 10, 16px). Controls are compact, not touch-sized; this is a desktop tool.

## Elevation & Depth

Flat. Surfaces are separated by 1px Hairline borders and the paper/panel color step. The only shadow is the search results dropdown (`box-shadow: 0 12px 32px rgba(0,0,0,.22)`), which floats over the video. Old subtitle lines recede by opacity (.55), not shadow.

### Named Rules
**The Flat-By-Default Rule.** No shadow on any resting surface. A shadow means "this floats above the page".

## Shapes

Small, quiet radii: 4px thumbnails, 6px buttons, inputs and subtitle boxes, 9px dropdown, 10px stage and side panel. Status and LIVE indicators are full pills (99px). No decorative geometry.

## Components

### Buttons
- **Shape:** 6px radius, 3px 10px padding, 13px text.
- **Default:** transparent, 1px Hairline border, Ink text.
- **Hover:** border turns Signal Red. No fill change.
- **Stop:** the one emphasized button: 600 weight, Ink border, a small square icon. It sits right after the status pill and only shows while a stream runs. Never a red fill.

### Pills (status)
- Fully rounded, 12px text, Hairline border, Muted text. **LIVE** is filled Live Red with white text; **ok** (Listening) is a neutral Hairline pill in Ink with a small breathing dot (still under reduced motion), so red never means both success and failure; **error** is filled Error Red.
- Status labels are short and sentence case (Ready, Finding stream…, Listening, Stopped, Ended, Error); the next step goes in the title slot, not the pill.
- The engine pill carries the cost: "Soniox · about $0.18/h" when idle, "Soniox · 12:34 · ~$0.04" while listening.
- The delay pill (Ink outline) appears only when subtitles run more than 5s behind; the normal delay is told under the Sync slider.

### Search input and results
- Input: Paper fill, 1px Hairline border, 6px radius; focus draws a 2px Signal Red outline inset.
- Results dropdown: Panel fill, 9px radius, floating shadow, sticky uppercase section headers, 80x45 thumbnails, rows tinted 9% red on hover.

### Controls
- Checkboxes and sliders in the neutral Ink accent (not red) for Japanese, Furigana, Romaji, English; range sliders for Size and Sync; both sit in muted 13px text.

### Self-testing (peek)
- J / F / R / E toggle the Japanese, Furigana, Romaji and English layers (not while typing). Holding Space peeks at every hidden layer; clicking or pressing Enter on a transcript line keeps that line's hidden layers showing (faint 4% tint). Keys are shown as `kbd` chips in a helper line under the toggles.
- Search box: focused and empty, it lists the last five streams that opened ("Recent").

### Subtitle box (signature)
- Scrim background, 6px radius, centered; stacked Japanese (with ruby), romaji, English. Interim text is 80% opacity on the stage (the newest line is usually still interim, so it must stay readable) and 65% in the transcript; superseded lines drop to .55 opacity at 0.8x size.

### Transcript item
- Hairline-separated rows; Japanese 17px, romaji in Romaji Text blue, English in Muted, timestamp meta at 11px with tabular numerals; pending rows get a 6% tint.

## Do's and Don'ts

### Do:
- **Do** keep chrome neutral and let subtitle colors carry the meaning.
- **Do** separate surfaces with 1px hairlines; reserve shadow for the floating dropdown.
- **Do** keep Japanese line-height at 1.9 or more so furigana has room.
- **Do** show uncertain text faded and firm text solid.
- **Do** support both light and dark through `prefers-color-scheme`; the stage and subtitles stay dark in both.

### Don't:
- **Don't** use Signal Red for large fills or primary buttons.
- **Don't** reuse yellow, white or pale blue from the subtitle trio for UI chrome.
- **Don't** add web fonts; the system stack is deliberate.
- **Don't** put anything over the video other than the subtitles.
- **Don't** make controls touch-sized; the layout assumes a desktop pointer.

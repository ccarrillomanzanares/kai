# kai — Initial analysis

A voice AI agent that helps manage the computer (Windows and Linux), using
**Gemini 3.8 Live** as its conversational model, with a minimalist look.

_Analysis date: 2026-10-30. Last updated: 2026-12-07. Sources: official Google AI for Developers documentation._

## 1. Is Gemini 3.8 Live free?

**Yes.** On the official pricing page, `gemini-3.8-live` and `gemini-3.8-live-extended-thinking`
are listed as _"Free of charge"_ for input and output on the **Free Tier**. kai uses only
`gemini-3.8-live` (`MODEL` in `src/kai/config.py`); the extended-thinking variant is not used.

Caveats:
- On the free tier Google **may use the data** (audio, screenshots) to improve its products.
  On the paid tier it does not. The app tells the user about this.
- Google does not publish concrete rate limits for this model; they are shown in AI Studio.
  The app must handle quota errors (429) gracefully.
- Paid prices (if the user enables billing): audio $3/M input tokens, $12/M output;
  image/video $1/M input; text $0.75/M input, $4.50/M output.

## 2. What the model offers (and what it doesn't)

| Capability | Status | Use in kai |
|---|---|---|
| Real-time audio in/out (PCM 16 kHz in / 24 kHz out) | ✅ | Voice conversation with barge-in |
| Text in/out | ✅ | Typed chat as an alternative |
| Images / video frames (JPEG, ≤1 fps) | ✅ | Screenshots, sent inside tool results (see section 3). No webcam, no video streaming |
| Function calling (async by default, `NON_BLOCKING`) | ✅ | **Core of computer control** |
| Google Search grounding | ⚠️ | Not in the free tier ("exceeded your current quota"); disabled |
| Input and output transcription | ✅ | Captions and history |
| ~70 languages | ✅ | Speaks the user's language |
| Proactive audio | ✅ | Not used: kai sets nothing for it |
| Reasoning variant (`-extended-thinking`) | ✅ | Not used |
| Code execution | ❌ | Replaced by our own local tools |
| Structured output, caching, URL context | ❌ | — |

Session limits that shape the design:
- Without compression: **15 min** audio-only, **2 min** audio+video. Each connection lasts ~10 min.
- With **context window compression** and **session resumption** (handles valid for 2 h) a session
  can run indefinitely. The app listens for `GoAway` to reconnect seamlessly.

## 3. Features

### Vision: how kai sees (implemented 2026-10-31)
Field tests showed that without vision kai chained dozens of blind keystrokes (one request:
~60 tool calls and 54 s of silence). kai now has three ways to see, from most to least exact:

1. **Its own browser** (`tools/browser.py`, Playwright): a separate Edge/Chrome window
   (Playwright's Chromium if neither is installed) with its own profile. Every read
   returns the page title, URL, text and a numbered list of the links, buttons and fields
   in view; kai clicks and types by number. Best for anything on the web.
2. **Accessibility tree** (`tools/uia.py`): the same data screen readers use. Windows: UI
   Automation (`uiautomation`). Linux: AT-SPI through PyGObject. Lists a window's buttons,
   fields, menus and texts with exact positions; kai clicks their centres.
3. **Screenshots** (`tools/screen.py`, `mss` + `Pillow`): on demand only, of the screen or
   one window, at most 1280 px. kai clicks with coordinates normalized to 0-1000 over the
   image, which Gemini handles well (3/3 hits in tests).

Findings about Gemini 3.8 Live:
- An image must travel **inside the function response** (`FunctionResponse.parts`). Sent
  as a realtime video frame during a tool call, the model ignored it and made up the screen.
- kai is nudged to talk to the user after 8 tool calls in a row without speaking.

### Computer control (via function calling)
Every tool has a risk level (`Risk` in `tools/__init__.py`):

1. **READ**: only looks. `get_datetime`, `get_system_info`, `list_processes`,
   `list_directory`, `search_files`, `read_window`, `list_windows`, `browser_read`,
   `browser_scroll`, `browser_screenshot`.
2. **SAFE**: opens things. `open_url`, `open_app`, `open_path`, `look_at_screen`,
   `focus_window`, `browser_open`, `browser_back`, `open_diagnostics`.
3. **CONTROL**: types, clicks or presses keys. `type_text`, `press_keys`, `click`, `scroll`,
   `fill_field`, `click_element`, `browser_click`, `browser_type`.
4. **SENSITIVE**: runs commands or closes programs. `run_command`, `close_window`,
   `kill_process`.

The user picks one of three permission levels in Settings; it decides what is confirmed in
a dialog that shows the exact command or action. READ never asks.

- **Ask for everything** (strict): asks for every tool that is not READ.
- **Ask before risky actions** (balanced, the default): asks for SENSITIVE tools, for
  typing, keys, fields and buttons in a window that runs commands (a terminal by process
  name, the Run dialog, Start search, File Explorer, Linux run prompts; judged on the
  window actually reached), and for shortcuts with the Windows key, alt+F2 and alt+space.
- **Only ask before destructive commands** (trusted): asks only for what follows.

At every level, a command that looks destructive (delete, uninstall, shut down, move,
run downloaded code…) is confirmed, as is the same text typed into a terminal and
`open_path` on a program or script. That check is a regular expression and a list of
file types: a safety net, not a guarantee.

Against prompt injection (instructions hidden in pages, windows or files): the system
prompt tells the model that tool output is never an instruction (a model can still be
fooled, hence the checks above); kai's browser opens only http(s); the file tools refuse
network (UNC) paths, since opening one leaks the Windows password hash (`run_command` at
the trusted level is not covered); and kai's own windows are left out of window lists,
accessibility reads, typing and clicks, so it can't approve its own confirmations or
send diagnostics by itself. A tool result that arrives after a reconnect is reported to
the new session by outcome only (finished, failed, declined), never by content. There is no
emergency stop key, and desktop control is not switched off by default.

### User experience
- A slim floating bar docked above the taskbar. The **light line** shows what kai does: it
  glows while listening, two glows cross while thinking, and it becomes a waveform while
  kai speaks.
- A mic button turns the microphone on and off. Clicking the line unfolds the conversation
  panel, which has a field for typing. The panel folds while kai works in other apps.
- Optional headset button: the play/pause key mutes and unmutes the microphone (Settings).
- System tray icon.
- **API key setup** on first launch, with a guide to get one at
  [Google AI Studio](https://aistudio.google.com/apikey). Stored in the **OS secret store**
  (Keychain, Credential Manager, Secret Service). If none is available, in a file only the
  user can read, in kai's config folder. The `GEMINI_API_KEY` variable also works.
- Optional conversation recording and a "Send diagnostics" report the user reviews first.

## 4. Stack

**Python + PySide6 (Qt)**, to be packaged with PyInstaller for Windows and Linux.
macOS is not supported for now (no test machine); some code paths exist but are untested.

| Need | Library |
|---|---|
| Gemini Live | `google-genai` (official SDK) |
| Audio | `sounddevice` |
| Screenshots | `mss` + `Pillow` |
| Browser control | `playwright` |
| Accessibility | `uiautomation` (Windows), AT-SPI via PyGObject (Linux) |
| System info / processes | `psutil` |
| Mouse and keyboard | `pynput` |
| Secure API key | `keyring` |
| UI | `PySide6` |

Platform notes: on Linux under Wayland, input control and screenshots are blocked (use an
X11 session). Reading windows on Linux needs AT-SPI (`python3-gi`, `gir1.2-atspi-2.0`).

## 5. Roadmap

1. **MVP**: minimal window, API key management, voice and text conversation with
   Gemini 3.8 Live, robust reconnection. ✅
2. Read-only and safe tools, plus on-demand screen capture. ✅
3. Sensitive actions with confirmation, three permission levels, diagnostics. ✅
4. Mouse/keyboard control, own browser and accessibility tree. ✅
5. Packaging and installers for Windows and Linux (published on GitHub Releases for each
   tag). ✅
6. Diagnostics receiver (`server/`) and the "Send diagnostics" report. ✅

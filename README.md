# kai

A minimalist voice assistant that helps you manage your computer, powered by
Google's **Gemini 3.8 Live**. Runs on Windows and Linux (macOS is not supported for now).

Website: https://ccmai.org/kai/

## Install

Installers are published on [GitHub Releases](https://github.com/ccarrillomanzanares/kai/releases/latest)
for every version:

- **Windows**: `kai-X.Y.Z-setup.exe`. It installs for your user only, no administrator
  rights needed.
- **Linux**: `kai-X.Y.Z-x86_64.AppImage`. Run `chmod +x kai-*.AppImage`, then start it.
  It is built on Ubuntu 22.04, so older systems may not run it. Use an X11 session.

You need a free Gemini API key from [Google AI Studio](https://aistudio.google.com/apikey);
kai asks for it on first launch.

The installers are not signed, so Windows may warn before running one. To check that a
file is the one built from this repository, compare its SHA-256 with `SHA256SUMS.txt` in
the same release (`sha256sum -c SHA256SUMS.txt`, or `Get-FileHash` on Windows), or, with
the [GitHub CLI](https://cli.github.com/), run
`gh attestation verify kai-X.Y.Z-setup.exe --repo ccarrillomanzanares/kai`. Both exist
for releases after 0.4.0.

When it starts, kai asks GitHub for the number of the latest version and, if there is a
newer one, adds **Get kai X.Y.Z…** to the ⋯ menu, which opens the download page. kai
never downloads or installs anything by itself. You can turn the check off in Settings.

## Run from source

Requires Python 3.11+ and the same API key.

```sh
git clone https://github.com/ccarrillomanzanares/kai && cd kai
python -m venv .venv
. .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
kai                           # or: python -m kai
```

On Linux, audio needs PortAudio and window management needs `xrandr`:
`sudo apt install libportaudio2 x11-xserver-utils`. Use an X11 session:
Wayland blocks screenshots and mouse/keyboard control. To let kai read app windows,
install AT-SPI and PyGObject and give the virtual environment access to the system
packages:

```sh
sudo apt install python3-gi gir1.2-atspi-2.0
python -m venv --system-site-packages .venv
```

If you install PyGObject with pip instead, it needs
`sudo apt install libgirepository1.0-dev libcairo2-dev pkg-config` to build.

## Command line

```
kai                          start kai
kai --version                print the version
kai --debug                  detailed logs for this run
kai --record                 record this run's conversation for diagnostics (stays on this computer)
kai --send-diagnostics       upload logs and system info (no conversation, no API key) and exit
kai --send-diagnostics --include-conversation
                             also send the recorded conversation
```

## Permissions

In **Settings** you choose how much kai may do without asking. Reading (system info,
files, windows, pages) never asks.

- **Ask for everything**: kai asks before anything that is not read-only, including each
  screenshot, click, key press and command.
- **Ask before risky actions** (default): kai asks before running commands, closing
  programs, and typing, pressing keys, filling fields or clicking where commands run: a
  terminal, a code editor (VS Code and the like), the Run dialog, Start search, File
  Explorer and other file managers, the desktop and the taskbar (judged by the window
  that actually gets them), plus shortcuts with the Windows key, ctrl+Esc and alt+F2.
  In its own browser kai asks before typing or pressing buttons on a site where a
  password was typed in that browser (you probably have an account open there), and
  before opening or acting on pages of this computer or your local network (a router,
  `localhost`).
- **Only ask before destructive commands**: kai asks only before what is listed below.

At every level kai also asks before commands that look destructive (delete, uninstall,
shut down, move, overwrite, run downloaded code…), the same kind of command typed into a
terminal or a code editor, opening a program or script (`.exe`, `.cmd`, `.ps1`, `.sh`,
`.rdp`…), and opening a file downloaded from the Internet unless it is a picture, sound,
video, PDF or plain text. These checks are a safety net, not a guarantee: choose the last
level only for tasks you watch. The confirmation dialog shows the exact command or action.

**To stop kai at once**, press **Esc twice quickly** while it is acting, or pick
**⋯ → Stop what kai is doing**. kai goes quiet, anything waiting for your permission is
declined and it takes no action until you speak or type again. An action already under
way finishes. kai listens for the key only while it is acting and for half a minute
after.

Against instructions hidden in what kai reads (web pages, windows, files): kai is told
that only you give instructions, though no model follows that perfectly, so the checks
above still apply. Its own browser only opens http and https pages, its file tools
refuse network paths (`\\server\share`), and kai is kept from clicking or typing into
its own windows (the permission and diagnostics dialogs are yours to answer). At the
first two levels kai also asks before opening a web address, or typing into another
site, that carries a stretch of text it read on a site where you are signed in, in a
window, in a command's output or in a list of your files; the dialog shows the text and
where it would go. That check misses text that is reworded, encoded or very short, and
what kai saw in a screenshot: sign in, in kai's browser, only to what you would let kai
use.

## How kai sees and acts

- **Web**: kai opens its own browser window (Edge or Chrome if installed, otherwise it
  downloads Chromium on first use). It reads each page as text plus a numbered list of
  links, buttons and fields, and clicks or types by number. Logins you make in that window
  are kept in kai's own profile.
- **Apps**: kai reads a window's buttons, fields and menus through the system
  accessibility tree (UI Automation on Windows, AT-SPI on Linux) and clicks them exactly.
- **Screenshots**: when that isn't enough, kai takes a screenshot (only when needed,
  never in the background) and clicks by position. Screenshots are sent to Google like
  the rest of the conversation. With "Ask for everything" kai asks before each one.
- **Out of the way**: while kai works in another app it folds its conversation panel
  (it comes back when kai speaks), leaves itself out of screenshots and moves its bar if
  a click would land on it.
- **Downloads** from kai's browser are saved to your Downloads folder and marked as come
  from the Internet, as other browsers do, so Windows warns before running them.
- **Headset button**: in Settings you can make the play/pause button of a headset or
  keyboard mute and unmute the microphone.

Without an audio device kai still works as a text chat.

The API key is stored in your OS keychain (Credential Manager, Keychain or Secret
Service). When no keychain is available, kai keeps it in a file only your user can read, in
kai's config folder. You can also set it with the `GEMINI_API_KEY` environment variable,
which takes priority.

## Diagnostics

If something goes wrong, use **⋯ → Send diagnostics…** (or `kai --send-diagnostics`).
It shows the full report first and uploads it to `ccmai.org/kai-diag` only when you press
Send, then gives you a short reference. The report holds kai's recent logs, the versions
of kai, Python and its libraries, your OS and desktop session, your audio devices, and
whether an API key is set and where it comes from. It never includes the key itself, and
keys are redacted from the logs. Reports are deleted from the server after 90 days. Logs
live in kai's config folder under `logs/`; kai does not log what is said.

The report also carries the conversation since kai started (what you and kai said or
typed, every action it took and its last 12 screenshots with its clicks marked) while
**Include the conversation** is ticked; untick it to leave it out. kai keeps that
conversation in memory only, and it is gone when kai closes.

To also keep earlier runs, turn on **Settings → Record conversations for diagnostics**.
kai then saves the same things in `logs/conversation.log` on your computer, and the
report carries that recording instead. Turning the option off deletes the recording.
To record a single run without changing Settings, start kai with `kai --record`, and
send it later from the terminal with `kai --send-diagnostics --include-conversation`.

## Project layout

```
src/kai/
  app.py          entry point, command line, wires UI and agent
  live.py         Gemini Live session: audio streaming, tool calls, reconnection
  audio.py        microphone and speaker
  config.py       API key storage (OS keychain or user-only file) and settings
  voices.py       voices and accents
  headset.py      headset play/pause button mutes the microphone
  stopkey.py      Esc twice stops what kai is doing
  updates.py      tells the user when a newer version is out
  logs.py         log file setup and secret redaction
  diag.py         diagnostics report (no conversations unless opted in, no keys)
  transcript.py   opt-in conversation recording for diagnostics
  selftest.py     `kai --self-test`, run by CI on each build
  tools/          functions the model can call on the computer
    __init__.py   tool list, risk levels, permissions and confirmations
    browser.py    kai's own browser (Playwright)
    uia.py        app windows through the accessibility tree
    screen.py     screenshots and mouse
    desktop.py    windows, typing and key presses
    apps.py       open apps and files
    files.py      list and search files
    shell.py      run commands, processes
    flow.py       notices text read in a private place about to be sent to a website
    system.py     date, system info, open URLs
    overlay.py    keeps kai out of the way while it works in other apps
  ui/             light-line bar, conversation panel, tray icon, dialogs, theme
    lightline.py  the light-line bar
    main_window.py  the bar, mic button and conversation panel with a typing field
    aside.py      folds the panel while kai works in other apps
    confirm_dialog.py, diag_dialog.py, onboarding.py, settings_dialog.py, tray.py, theme.py
packaging/        PyInstaller spec, Windows installer (Inno Setup), Linux AppImage and icons
server/           diagnostics receiver that runs on the VPS
scripts/          maintenance scripts (deploy-web.sh)
website/          static site, deployed to ccmai.org/kai
docs/             design notes (ANALYSIS.md)
tests/            pytest tests
requirements.txt, requirements-dev.txt   the exact versions kai is built and tested with
.github/workflows/release.yml   builds and publishes the installers
.github/workflows/tests.yml     runs the tests and checks dependencies for known vulnerabilities
```

## Development

```sh
pip install -e ".[dev]"
pytest                      # tests
scripts/deploy-web.sh       # publish website/ (on the VPS)
```

### Dependencies

The installers and the tests on GitHub use exactly the versions listed in
`requirements.txt` (what kai needs to run) and `requirements-dev.txt` (pytest,
PyInstaller, PyGObject), each checked against its hash, so a release never picks up a
version nobody tried. `pip install -e ".[dev]"` above takes the newest versions instead.
To move to newer versions, or after changing the dependencies in `pyproject.toml` or
`requirements-dev.in`, write both files again with [uv](https://docs.astral.sh/uv/) and
run the tests:

```sh
uv pip compile pyproject.toml --universal --generate-hashes --python-version 3.11 --no-header --upgrade -o requirements.txt
uv pip compile requirements-dev.in --universal --generate-hashes --python-version 3.11 --no-header --upgrade -o requirements-dev.txt
```

To make a release, set the new version in both `src/kai/__init__.py` and `pyproject.toml`,
then tag it `vX.Y.Z` and push the tag. The workflow builds the Windows installer and the
Linux AppImage and publishes them on GitHub Releases with their checksums. It stops if
the tag and the version in `src/kai/__init__.py` differ.

To report a security problem, see [SECURITY.md](SECURITY.md).

The whole project (code, docs, website) is in English; kai itself answers in
whatever language you speak to it.

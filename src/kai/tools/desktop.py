"""Desktop control: windows, typing and keyboard shortcuts.

Works on Windows and Linux on X11.
Wayland sessions block synthetic input and window control by design.
"""

from __future__ import annotations

import os
import re
import sys
import time

from kai.tools.apps import match_app

FOCUS_DELAY = 0.4  # seconds for the OS to finish switching windows

_TERMINAL = re.compile(
    r"terminal|powershell|cmd\.exe|command prompt|s[ií]mbolo del sistema|bash|zsh|konsole|iterm",
    re.IGNORECASE,
)

# Programs whose windows run what is typed into them: terminals by process name (their
# titles change with what runs inside), and the places Windows runs a typed command from.
_TERMINAL_APPS = {
    "powershell", "pwsh", "cmd", "windowsterminal", "wt", "openconsole", "conhost", "wsl",
    "mintty", "bash", "gnome-terminal-server", "konsole", "xterm", "uxterm", "alacritty",
    "kitty", "wezterm", "wezterm-gui", "tilix", "xfce4-terminal", "mate-terminal",
    "terminator", "foot", "lxterminal", "qterminal", "terminology", "ptyxis", "kgx",
    "tabby", "hyper", "warp", "ghostty", "rio", "putty",
}
# Start search, File Explorer (its address bar runs commands, and it hosts the Run
# dialog) and the Linux run prompts.
_LAUNCHER_APPS = {"searchhost", "searchapp", "startmenuexperiencehost", "explorer",
                  "krunner", "xfce4-appfinder", "albert", "ulauncher", "rofi", "dmenu",
                  "synapse", "gnome-shell"}
# File managers: enter or a double click on a file there opens it, programs included.
_FILE_MANAGERS = {"nautilus", "org.gnome.nautilus", "nemo", "nemo-desktop", "caja", "thunar",
                  "dolphin", "pcmanfm", "pcmanfm-qt", "xfdesktop", "spacefm", "doublecmd",
                  "totalcmd", "totalcmd64", "files"}
# Code editors: they have a terminal inside, and run the file being edited at one key.
# (JetBrains editors on Linux run as "java" and are not recognised.)
_CODE_APPS = {
    "code", "code - insiders", "codium", "vscodium", "cursor", "windsurf", "positron", "zed",
    "devenv", "sublime_text", "fleet", "idea", "idea64", "pycharm", "pycharm64", "webstorm",
    "webstorm64", "phpstorm", "phpstorm64", "clion", "clion64", "goland", "goland64", "rider",
    "rider64", "rubymine", "rubymine64", "rustrover", "rustrover64", "datagrip", "datagrip64",
    "studio64", "eclipse", "netbeans64", "qtcreator", "kate", "gnome-builder", "emacs",
    "gvim", "nvim-qt", "neovide", "rstudio", "spyder",
}
_LAUNCHER_TITLES = {"run", "ejecutar", "executar", "exécuter", "ausführen", "esegui",
                    "uitvoeren", "create new task", "crear nueva tarea"}
# Windows of kai itself, for when a window's process can't be read.
OWN_TITLES = {"kai", "kai needs your permission", "Send diagnostics", "Settings",
              "Welcome to kai"}

# Spoken/common key names -> pynput Key attribute names.
_KEY_ALIASES = {
    "control": "ctrl", "ctl": "ctrl", "option": "alt", "opt": "alt", "win": "cmd",
    "windows": "cmd", "super": "cmd", "meta": "cmd", "command": "cmd", "escape": "esc",
    "return": "enter", "del": "delete", "pgup": "page_up", "pageup": "page_up",
    "pgdn": "page_down", "pagedown": "page_down", "spacebar": "space", "ins": "insert",
}


# Invisible helper windows Windows reports as top-level windows.
_NOISE = {"CoreInput", "DesktopWindowXamlSource", "Chrome Legacy Window",
          "Default IME", "MSCTFIME UI", "Program Manager"}


def _is_real(w) -> bool:
    # On X11 a window that has just opened may not have its title yet: no title at all.
    title = (w.title or "").strip()
    if not title or title in _NOISE or title.startswith("&"):  # "&Save" = a control
        return False
    try:
        # A minimized window has no size of its own (Windows reports 160x28) and on X11
        # it is not even mapped, so "visible" is false for it.
        return bool(w.isMinimized) or (w.isVisible and w.width >= 80 and w.height >= 40)
    except Exception:
        return False


def _pywinctl():
    try:
        import pywinctl
    except SystemExit:
        # pymonctl exits the whole program when it cannot run xrandr (Linux).
        raise RuntimeError("Managing windows needs the xrandr command and an X11 "
                           "session. Install it (x11-xserver-utils on Debian and "
                           "Ubuntu) and restart kai.") from None
    return pywinctl


def _pid(w) -> int | None:
    try:
        return w.getPID()
    except Exception:
        return None


def is_own(w) -> bool:
    """Whether a window belongs to kai: kai never types into or clicks its own windows."""
    pid = _pid(w)
    return pid == os.getpid() if pid is not None else (w.title or "") in OWN_TITLES


def _app(w) -> str:
    try:
        return (w.getAppName() or "").lower().removesuffix(".exe")
    except Exception:
        return ""


def _windows():
    pywinctl = _pywinctl()

    found = pywinctl.getAllWindows() or _client_list()
    return [w for w in found if _is_real(w) and not is_own(w)]


def _client_list() -> list:
    """Windows from _NET_CLIENT_LIST, for window managers that don't publish the stacking
    list pywinctl reads (seen with xfwm4)."""
    if not sys.platform.startswith("linux"):
        return []
    try:
        from pywinctl._pywinctl_linux import LinuxWindow, defaultEwmhRoot

        return [LinuxWindow(w) for w in defaultEwmhRoot.getClientList() or [] if w]
    except Exception:
        return []


MINIMIZED = " (minimized)"
_last_used: tuple[object, str] | None = None  # (handle, title) of the last window acted on


def _minimized(w) -> bool:
    try:
        return bool(w.isMinimized)
    except Exception:
        return False


def list_windows() -> list[str]:
    return [w.title + (MINIMIZED if _minimized(w) else "") for w in _windows()][:40]


def _handle(w):
    try:
        return w.getHandle()
    except Exception:
        return None


def _find_window(title: str):
    global _last_used
    title = title.removesuffix(MINIMIZED)
    found = _windows()
    windows = {}
    for w in found:
        windows.setdefault(w.title, w)  # same title twice: the one in front
    # Exactly as written first: "claude" (a terminal) and "Claude" (an app) can both be open.
    match = title if title in windows else match_app(title, {t: t for t in windows})
    if match is None:
        hint = ""
        if _last_used and _last_used[0] is not None:
            renamed = [w for w in found if _handle(w) == _last_used[0]]
            if renamed and renamed[0].title != _last_used[1]:
                hint = (f" The window you last used, '{_last_used[1]}', is still open and is "
                        f"now titled '{renamed[0].title}': windows rename themselves (a "
                        "terminal takes the name of the program it runs).")
        raise LookupError(f"No open window matches '{title}'.{hint} Open windows: "
                          + "; ".join(list(windows)[:15]))
    _last_used = (_handle(windows[match]), windows[match].title)
    return windows[match]


def focus_window(title: str) -> str:
    win = _find_window(title)
    if win.isMinimized:
        win.restore()
    try:
        active = win.isActive
    except Exception:
        active = False
    if not active:  # re-activating can move the keyboard focus out of the field in use
        win.activate(wait=True)
        time.sleep(FOCUS_DELAY)
    return f"Focused '{win.title}'"


def close_window(title: str) -> str:
    """Ask a window to close, like clicking its X: the app may ask to save first."""
    win = _find_window(title)
    name = win.title
    win.close()
    time.sleep(1.0)
    still_open = any(w.title == name for w in _windows())
    return (f"Asked '{name}' to close, but it is still open: it may be asking to save. "
            "Look at it." if still_open else f"Closed '{name}'")


def _ensure_target(window: str | None) -> str:
    """Focus the requested window, or check the active one isn't kai itself."""
    if window:
        return focus_window(window).removeprefix("Focused ")
    active = _pywinctl().getActiveWindow()
    if active is None or is_own(active):
        raise RuntimeError("kai's own window is focused. Pass the target window's title.")
    return f"'{active.title}'"


def is_terminal(window: str | None) -> bool:
    return bool(window and _TERMINAL.search(window))


def target(window: str | None):
    """The window keys would go to: the one named (as _find_window matches it), else
    the active one. None if there is none."""
    if window:
        return _find_window(window)
    return _pywinctl().getActiveWindow()


def target_title(window: str | None) -> str:
    """The real title of the window keys would go to, for the confirmation dialog."""
    try:
        w = target(window)
    except Exception:
        w = None
    return f"'{w.title}'" if w is not None else (window or "the active window")


def runs_commands(window: str | None) -> bool:
    """Whether text or keys sent to this window could run commands: a terminal, a code
    editor, a file manager, the Run dialog or the Start search. Judged on the window
    actually reached, not on the name the model gave, since names match loosely and
    terminals retitle themselves."""
    if is_terminal(window):
        return True
    try:
        w = target(window)
    except Exception:
        return False  # no such window: the tool fails before typing anything
    return _window_runs_commands(w)


def _window_runs_commands(w) -> bool:
    if w is None:
        return True  # can't tell where the input goes
    title = (w.title or "").strip()
    app = _app(w)
    if title.lower() in _LAUNCHER_TITLES or any(
            app in known for known in (_TERMINAL_APPS, _LAUNCHER_APPS, _FILE_MANAGERS,
                                       _CODE_APPS)):
        return True
    # The title only when the program is unknown: a browser tab named "PowerShell docs"
    # is not a terminal.
    return not app and is_terminal(title)


def window_at(px: int, py: int):
    """The window at a screen point, or None when there is none or it can't be told."""
    try:
        return _pywinctl().getTopWindowAt(px, py)
    except Exception:
        return None


def point_runs_commands(px: int, py: int) -> bool:
    """Whether a click at this screen point lands where clicks run things: a file manager
    or the desktop (a double click opens a program), a terminal (a right click pastes),
    a code editor, the taskbar and Start. Also when the window there can't be told."""
    w = window_at(px, py)
    if w is not None and is_own(w):
        return True  # kai's bar moves away before the click: what is under it is unknown
    return _window_runs_commands(w)


def uses_system_key(keys: str) -> bool:
    """Whether a shortcut reaches system places that run commands whatever window has the
    focus: the Windows/Super key and ctrl+esc (Start, Run), alt+f2 and alt+space (Linux
    run prompts)."""
    names = {_KEY_ALIASES.get(k, k) for k in re.split(r"\s*\+\s*", keys.strip().lower())}
    return bool(names & {"cmd", "cmd_l", "cmd_r"}) or (
        "alt" in names and bool(names & {"f2", "space"})) or (
        "esc" in names and bool(names & {"ctrl", "ctrl_l", "ctrl_r"}))


def own_window_at(px: int, py: int) -> str | None:
    """Title of a kai window (other than the bar, which moves away) at a screen point."""
    w = window_at(px, py)
    if w is not None and is_own(w) and (w.title or "") != "kai":
        return w.title or "kai"
    return None


def type_text(text: str, window: str | None = None) -> str:
    from pynput.keyboard import Controller

    target = _ensure_target(window)
    Controller().type(text)
    return (f"Typed {len(text)} characters into {target}. Check it arrived where you meant "
            "before telling the user.")


def _parse_keys(keys: str):
    from pynput.keyboard import Key, KeyCode

    parsed = []
    for raw in re.split(r"\s*\+\s*", keys.strip().lower()):
        name = _KEY_ALIASES.get(raw, raw)
        if hasattr(Key, name):
            parsed.append(getattr(Key, name))
        elif len(name) == 1:
            parsed.append(KeyCode.from_char(name))
        else:
            raise ValueError(f"Unknown key '{raw}'")
    return parsed


def press_keys(keys: str, window: str | None = None) -> str:
    """Press a shortcut like 'ctrl+t', 'alt+f4' or 'enter'."""
    from pynput.keyboard import Controller

    combo = _parse_keys(keys)
    target = _ensure_target(window)
    from kai import headset, stopkey
    headset.ignore_own_press()  # don't let kai's own media keys toggle the microphone
    stopkey.ignore_own_press()  # nor its own Esc count as the user's stop key
    kb = Controller()
    for k in combo:
        kb.press(k)
    for k in reversed(combo):
        kb.release(k)
    return f"Pressed {keys} in {target}. Check the result before telling the user it worked."

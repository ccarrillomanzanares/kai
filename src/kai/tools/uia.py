"""Read an app's window through the system accessibility tree, and click its parts.

Screen readers use the same information: every button, field, menu, link and
label with its name and position. That lets kai find "the Save button"
exactly, without a screenshot.

- Windows: UI Automation (the `uiautomation` package).
- Linux: AT-SPI, through PyGObject (`gi`). Needs the system packages
  python3-gi and gir1.2-atspi-2.0, visible to kai's Python.

A terminal that takes part in this hands over the text it shows, and read_window
passes on its last lines.

Some apps (games, custom-drawn UIs) expose little or nothing; then the model
falls back to look_at_screen.
"""

from __future__ import annotations

import os
import queue
import sys
import textwrap
import threading
import time
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field

from kai.tools import desktop
from kai.tools.apps import match_app

MAX_ELEMENTS = 150
MAX_DEPTH = 30
TIME_BUDGET = 4.0  # seconds; huge apps are cut short rather than hanging
# When a long page fills the list, a browser's tabs (walked after the page) are still
# looked for this deep, with this much more time, so "switch to the Gmail tab" works.
TAB_DEPTH = 12
TAB_BUDGET = 1.5
MAX_TABS = 40
NAME_CHARS = 80
# Of the text a terminal shows, the last lines and characters: that is where things happen.
TERMINAL_LINES = 50
TERMINAL_CHARS = 4000


@dataclass
class Element:
    role: str
    name: str
    rect: tuple[int, int, int, int]  # left, top, width, height in screen pixels
    value: str = ""
    enabled: bool = True
    # The live accessibility object, to press or fill it without the mouse.
    handle: object = field(default=None, repr=False, compare=False)
    text: str = ""  # of a terminal: what it shows, line by line

    def describe(self) -> str:
        text = self.role + (f' "{self.name}"' if self.name else "")
        if self.value and self.value != self.name:
            text += f" = {self.value!r}"
        return text + ("" if self.enabled else " [disabled]")


_last: dict[int, Element] = {}
_last_window = ""


def _clip(text: str | None) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= NAME_CHARS else text[:NAME_CHARS] + "…"


def _screen_text(text: str | None) -> str:
    """The text a terminal shows, its lines as they are on screen, cut to the last ones."""
    tidy = "\n".join(line.rstrip() for line in (text or "").splitlines())
    lines = tidy.strip("\n").split("\n")
    kept = lines[-TERMINAL_LINES:]
    while len(kept) > 1 and len("\n".join(kept)) > TERMINAL_CHARS:
        del kept[0]
    shown = "\n".join(kept)
    if len(kept) < len(lines) or len(shown) > TERMINAL_CHARS:
        shown = "(earlier text left out)\n" + shown[-TERMINAL_CHARS:]
    return shown


# ---- Windows: UI Automation ----

_WIN_ROLES = {
    "ButtonControl": "button", "SplitButtonControl": "button", "EditControl": "field",
    "HyperlinkControl": "link", "MenuItemControl": "menu item", "TabItemControl": "tab",
    "ListItemControl": "list item", "CheckBoxControl": "checkbox",
    "RadioButtonControl": "radio", "ComboBoxControl": "dropdown", "TreeItemControl": "tree item",
    "DataItemControl": "row", "TextControl": "text", "DocumentControl": "document",
    "MenuBarControl": None, "ToolBarControl": None,
}

READ_TIMEOUT = 10  # seconds to read a window
PRESS_WAIT = 2  # seconds; longer means the app opened a modal dialog and is waiting


class _Worker:
    """One daemon thread running calls in order. Unlike a ThreadPoolExecutor's, it is
    not joined at exit, so a call stuck behind a modal dialog can't keep kai from quitting."""

    def __init__(self):
        self._calls: queue.SimpleQueue = queue.SimpleQueue()
        self._closed = False
        threading.Thread(target=self._run, name="kai-uia", daemon=True).start()

    def submit(self, fn, *args) -> Future:
        future: Future = Future()
        self._calls.put((future, fn, args))
        return future

    def shutdown(self) -> None:
        """Cancel what is queued; the call under way finishes whenever it can."""
        self._closed = True
        self._calls.put(None)

    def _run(self) -> None:
        failed = None
        try:
            keep = _uia_init()  # noqa: F841 - COM stays initialized while this thread lives
        except Exception as e:  # e.g. no uiautomation: every call reports it
            failed = e
        while (item := self._calls.get()) is not None:
            future, fn, args = item
            if self._closed:
                future.cancel()
            elif future.set_running_or_notify_cancel():
                try:
                    if failed:
                        raise failed
                    future.set_result(fn(*args))
                except BaseException as e:
                    future.set_exception(e)


_uia_executor: _Worker | None = None


def _executor() -> _Worker:
    global _uia_executor
    if _uia_executor is None:
        _uia_executor = _Worker()
    return _uia_executor


def _abandon_thread() -> None:
    """The UIA thread is stuck (e.g. an Invoke waiting for a modal dialog to close).
    Leave it waiting and use a fresh one; its elements can't be used any more."""
    global _uia_executor
    if _uia_executor is not None:
        _uia_executor.shutdown()
    _uia_executor = None
    _last.clear()


def _uia_init():
    import uiautomation as auto

    # COM must be initialized in the thread and stay so: the caller keeps this alive.
    return auto.UIAutomationInitializerInThread()


def _is_windows_terminal(ctrl, root) -> bool:
    """Whether a text or document control is a terminal: one control holding all its text.

    Windows Terminal's says so in its class name (TermControl; WPFTermControl inside other
    apps). The classic console window has a single document, its text area.
    """
    return "TermControl" in (ctrl.ClassName or "") or (
        ctrl.ControlTypeName == "DocumentControl" and root.ClassName == "ConsoleWindowClass")


def _windows_terminal_text(ctrl) -> str:
    """What a terminal's control shows, through the text pattern screen readers use."""
    import uiautomation as auto

    try:
        # The visible ranges are the lines in view; the document also holds the scrollback.
        ranges = ctrl.GetPattern(auto.PatternId.TextPattern).GetVisibleRanges()
        return _screen_text("\n".join((r.GetText(-1) or "").rstrip("\r\n") for r in ranges))
    except Exception:  # no text pattern, or the control went away
        return ""


def _windows_elements(win) -> list[Element]:
    import uiautomation as auto

    root = auto.ControlFromHandle(win.getHandle())
    if root is None:
        raise LookupError(f"Can't read the window '{win.title}'.")
    found, started = [], time.monotonic()
    for ctrl, _depth in auto.WalkControl(root, includeTop=False, maxDepth=MAX_DEPTH):
        if len(found) >= MAX_ELEMENTS or time.monotonic() - started > TIME_BUDGET:
            break
        role = _WIN_ROLES.get(ctrl.ControlTypeName)
        if role is None:
            continue
        try:
            if ctrl.IsOffscreen:
                continue
            r = ctrl.BoundingRectangle
            if r.width() < 2 or r.height() < 2:
                continue
            name = _clip(ctrl.Name)
            value = text = ""
            if role in ("text", "document") and _is_windows_terminal(ctrl, root):
                role, text = "terminal", _windows_terminal_text(ctrl)
            if role in ("field", "dropdown", "document"):
                try:
                    value = _clip(ctrl.GetValuePattern().Value)
                except Exception:
                    pass
            if role in ("text", "document") and not (name or value):
                continue
            found.append(Element(role, name, (r.left, r.top, r.width(), r.height()), value,
                                 bool(ctrl.IsEnabled), ctrl, text))
        except Exception:  # elements can vanish while we walk
            continue
    if len(found) >= MAX_ELEMENTS:
        found += _windows_tabs(root, found)
    return found


def _windows_tabs(root, found: list[Element]) -> list[Element]:
    """Tabs of a window whose list was cut short: browser tabs come after the page."""
    import uiautomation as auto

    seen = {(e.name, e.rect) for e in found}
    tabs, started = [], time.monotonic()
    for ctrl, _depth in auto.WalkControl(root, includeTop=False, maxDepth=TAB_DEPTH):
        if len(tabs) >= MAX_TABS or time.monotonic() - started > TAB_BUDGET:
            break
        if ctrl.ControlTypeName != "TabItemControl":
            continue
        try:
            r = ctrl.BoundingRectangle
            rect = (r.left, r.top, r.width(), r.height())
            name = _clip(ctrl.Name)
            if ctrl.IsOffscreen or r.width() < 2 or (name, rect) in seen:
                continue
            tabs.append(Element("tab", name, rect, "", bool(ctrl.IsEnabled), ctrl))
        except Exception:
            continue
    return tabs


# ---- Linux: AT-SPI ----

_ATSPI_ROLES = {
    "push button": "button", "button": "button", "toggle button": "button", "text": "field", "entry": "field",
    "password text": "password field", "link": "link", "menu item": "menu item",
    "menu": "menu", "page tab": "tab", "list item": "list item", "check box": "checkbox",
    "radio button": "radio", "combo box": "dropdown", "tree item": "tree item",
    "table cell": "cell", "label": "text", "heading": "heading", "paragraph": "text",
    "spin button": "number field", "slider": "slider", "check menu item": "menu item",
    "radio menu item": "menu item", "icon": "icon", "terminal": "terminal",
}


def _atspi():
    import gi

    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi

    return Atspi


def _atspi_window(title: str):
    Atspi = _atspi()
    title = title.removesuffix(desktop.MINIMIZED)  # as list_windows hands a minimized one out
    desktop_ = Atspi.get_desktop(0)
    windows = {}
    for i in range(desktop_.get_child_count()):
        app = desktop_.get_child_at_index(i)
        if app is None:
            continue
        try:
            if app.get_process_id() == os.getpid():
                continue  # kai's own dialogs are the user's to answer
        except Exception:
            pass
        for j in range(app.get_child_count()):
            w = app.get_child_at_index(j)
            if w is not None and w.get_name():
                windows.setdefault(w.get_name(), w)
    # Exactly as written first, as desktop._find_window does: "claude" (a terminal) and
    # "Claude" (an app) can both be open.
    match = title if title in windows else match_app(title, {t: t for t in windows})
    if match is None:
        raise LookupError(f"No accessible window matches '{title}'. Accessible windows: "
                          + "; ".join(list(windows)[:15]))
    return windows[match]


def _linux_elements(title: str) -> tuple[str, list[Element]]:
    Atspi = _atspi()
    root = _atspi_window(title)
    found, started = [], time.monotonic()

    def walk(acc, depth: int) -> None:
        if (depth > MAX_DEPTH or len(found) >= MAX_ELEMENTS
                or time.monotonic() - started > TIME_BUDGET):
            return
        try:
            states = acc.get_state_set()
            if not states.contains(Atspi.StateType.SHOWING):
                return
            role = _ATSPI_ROLES.get(acc.get_role_name())
            if role:
                e = acc.get_extents(Atspi.CoordType.SCREEN)
                name = _clip(acc.get_name())
                value = text = ""
                if role.endswith("field"):
                    try:
                        count = Atspi.Text.get_character_count(acc)
                        value = _clip(Atspi.Text.get_text(acc, 0, min(count, 200)))
                    except Exception:
                        pass
                elif role == "terminal":
                    # Terminals built on VTE (GNOME Terminal, xfce4-terminal) give what
                    # they show as their text.
                    try:
                        count = Atspi.Text.get_character_count(acc)
                        text = _screen_text(Atspi.Text.get_text(
                            acc, max(0, count - 5 * TERMINAL_CHARS), count))
                    except Exception:
                        pass
                if e.width >= 2 and e.height >= 2 and (name or value or role != "text"):
                    found.append(Element(role, name, (e.x, e.y, e.width, e.height), value,
                                         states.contains(Atspi.StateType.SENSITIVE), acc, text))
            for i in range(acc.get_child_count()):
                child = acc.get_child_at_index(i)
                if child is not None:
                    walk(child, depth + 1)
        except Exception:  # elements can vanish while we walk
            return

    walk(root, 0)
    return root.get_name(), found


# ---- tools ----

def _collect(window: str) -> tuple[str, list[Element]]:
    if sys.platform == "win32":
        win = desktop._find_window(window)
        try:
            return win.title, _executor().submit(_windows_elements, win).result(READ_TIMEOUT)
        except FutureTimeout:
            _abandon_thread()
            raise RuntimeError("Reading the window took too long: the app may be busy or "
                               "showing a dialog. Try read_window again, or look_at_screen.")
    if sys.platform.startswith("linux"):
        try:
            _atspi()
        except (ImportError, ValueError) as e:
            raise RuntimeError("Reading windows needs AT-SPI: install python3-gi and "
                               "gir1.2-atspi-2.0. Use look_at_screen meanwhile.") from e
        return _linux_elements(window)
    raise RuntimeError("Reading windows is supported on Windows and Linux. "
                       "Use look_at_screen instead.")


def last_window() -> str:
    """Title of the window read_window last read, which its numbers refer to."""
    return _last_window


def read_window(window: str) -> str:
    global _last_window
    title, elements = _collect(window)
    _last.clear()
    _last.update(enumerate(elements, start=1))
    _last_window = title
    if not elements:
        return (f"'{title}' exposes no readable elements (some apps don't). "
                "Use look_at_screen and click instead.")
    lines = []
    for n, e in _last.items():
        lines.append(f"{n} {e.describe()}")
        if e.text:
            lines[-1] += ", showing:\n" + textwrap.indent(e.text, "    ")
    more = " (list cut short: the window has more)" if len(elements) >= MAX_ELEMENTS else ""
    return f"Elements of '{title}'{more}; use their numbers with click_element:\n" + "\n".join(lines)


def describe(number: int) -> str:
    element = _last.get(int(number))
    return f"{element.describe()} in '{_last_window}'" if element else f"element {number}"


def _get(number: int) -> Element:
    element = _last.get(int(number))
    if element is None:
        raise LookupError(f"No element {number}. Call read_window first.")
    if not element.enabled:
        raise ValueError(f"{element.describe()} is disabled, so clicking it does nothing. "
                         "It usually needs something first (e.g. text in a field). Read the "
                         "window again to check.")
    return element


def _on_uia_thread(fn, *args, timeout: float = 5):
    if sys.platform != "win32":
        return fn(*args)
    return _executor().submit(fn, *args).result(timeout)


def _press(element: Element) -> str | None:
    """Press a button or link through accessibility: immune to popups covering it.
    Returns 'pressed', 'waiting' (it opened a modal dialog) or None (use the mouse)."""
    if element.handle is None or element.role not in ("button", "link"):
        return None
    try:
        if sys.platform == "win32":
            def invoke():
                element.handle.GetInvokePattern().Invoke()
            _on_uia_thread(invoke, timeout=PRESS_WAIT)
        else:
            Atspi = _atspi()
            if not Atspi.Action.do_action(element.handle, 0):
                return None
        return "pressed"
    except FutureTimeout:
        # Windows' Invoke only returns once a modal dialog it opened is closed. The press
        # worked: don't click again, and read windows on a fresh thread meanwhile.
        _abandon_thread()
        return "waiting"
    except Exception:  # no such pattern/action: fall back to the mouse
        return None


def _read_value(element: Element) -> str | None:
    if element.handle is None:
        return None
    try:
        if sys.platform == "win32":
            return _on_uia_thread(lambda: element.handle.GetValuePattern().Value, timeout=2)
        Atspi = _atspi()
        count = Atspi.Text.get_character_count(element.handle)
        return Atspi.Text.get_text(element.handle, 0, count)
    except Exception:
        return None


def describe_point(px: int, py: int) -> str | None:
    """What's under a screen point (Windows), to tell the model what a click hit."""
    if sys.platform != "win32":
        return None

    def lookup():
        import uiautomation as auto

        ctrl = auto.ControlFromPoint(px, py)
        if ctrl is None:
            return None
        role = _WIN_ROLES.get(ctrl.ControlTypeName) or ctrl.ControlTypeName.replace("Control", "")
        top = ctrl.GetTopLevelControl()
        where = f" in '{_clip(top.Name)}'" if top is not None and top.Name else ""
        return f"{role} \"{_clip(ctrl.Name)}\"{where}" if ctrl.Name else f"{role}{where}"
    try:
        return _on_uia_thread(lookup, timeout=1.5)
    except FutureTimeout:
        _abandon_thread()
        return None
    except Exception:
        return None


def _set_value(element: Element, text: str) -> bool:
    if element.handle is None:
        return False
    try:
        if sys.platform == "win32":
            def set_value():
                element.handle.GetValuePattern().SetValue(text)
            _on_uia_thread(set_value)
            return True
        Atspi = _atspi()
        return bool(Atspi.EditableText.set_text_contents(element.handle, text))
    except Exception:  # read-only or custom field: type instead
        return False


def _focus_window() -> None:
    try:
        desktop.focus_window(_last_window)
    except LookupError:
        pass  # not listed by the window manager; the element is visible, act anyway


def _center(element: Element) -> tuple[int, int]:
    left, top, width, height = element.rect
    return left + width // 2, top + height // 2


CHECK_AFTER = ("This only says the input was sent: read the window again (numbers may "
               "change) or look at the screen before telling the user it worked.")


def click_element(number: int, double: bool = False, button: str = "left") -> str:
    from kai.tools import screen

    element = _get(number)
    _focus_window()
    pressed = _press(element) if not double and button == "left" else None
    if pressed == "waiting":
        return (f"Pressed {element.describe()} in '{_last_window}'. It opened something that "
                "is waiting for an answer, probably a dialog: list_windows and read it.")
    if pressed:
        return f"Pressed {element.describe()} in '{_last_window}'. {CHECK_AFTER}"
    screen.click_point(*_center(element), button, double)
    return f"Clicked {element.describe()} in '{_last_window}'. {CHECK_AFTER}"


def fill_field(number: int, text: str) -> str:
    from pynput.keyboard import Controller, Key

    from kai.tools import screen

    element = _get(number)
    if element.role == "document":
        # fill_field selects everything before typing: in a document that is the user's work.
        raise ValueError(f"{element.describe()} is a whole document: fill_field would replace "
                         "all its text. To add or change text in it, use click_element on it "
                         "(or click where the text goes) and then type_text.")
    if not element.role.endswith("field") and element.role != "dropdown":
        raise ValueError(f"{element.describe()} is not a text field. Read the window again: "
                         "numbers change when the app changes.")
    _focus_window()
    # Type like a person: apps (e.g. web-based ones) only notice text that arrives as
    # key presses. No window re-activation in between: it can move the focus away.
    screen.click_point(*_center(element))
    kb = Controller()
    with kb.pressed(Key.ctrl):
        kb.press("a")
        kb.release("a")
    kb.type(text)
    time.sleep(0.2)
    now = _read_value(element)
    if now is not None and text.strip() not in now and _set_value(element, text):
        now = _read_value(element)
    shown = f" It now contains: {_clip(now)!r}." if now is not None else ""
    return f"Typed into {element.describe()} in '{_last_window}'.{shown} {CHECK_AFTER}"

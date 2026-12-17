"""Local tools the model can call through Gemini function calling.

Each tool has a risk level, and the user picks a permission level that decides
which risks need their approval in a confirmation dialog (see needs_confirmation).
"""

from __future__ import annotations

import enum
import logging
import re
from dataclasses import dataclass
from typing import Any, Callable

from google.genai import types

from kai.tools import apps, browser, desktop, files, flow, overlay, screen, shell, system, uia

log = logging.getLogger(__name__)

# Asks the user to approve a sensitive action: (title, detail) -> approved.
# Called from a worker thread; blocks until the user answers.
Confirm = Callable[[str, str], bool]


class Risk(enum.Enum):
    READ = "read"  # only looks
    SAFE = "safe"  # opens things
    CONTROL = "control"  # types or presses keys in other apps
    SENSITIVE = "sensitive"  # runs commands or closes programs


class Permission(enum.Enum):
    STRICT = "strict"  # ask before anything that isn't read-only
    BALANCED = "balanced"  # ask before commands, closing programs and typing in terminals
    TRUSTED = "trusted"  # only ask before destructive commands


PERMISSION_LABELS = {
    Permission.STRICT: "Ask for everything",
    Permission.BALANCED: "Ask before risky actions",
    Permission.TRUSTED: "Only ask before destructive commands",
}

# Commands that delete, wipe, uninstall or power off, and ways to run code that can't be
# read beforehand: confirmed at every level. A safety net, not a guarantee.
_DESTRUCTIVE_PARTS = [
    r"\brm\b", r"\brmdir\b", r"\brd\b", r"\bdel\b", r"\berase\b", r"remove-item", r"\bri\b",
    r"clear-content", r"\bformat(\.com)?\s+[a-z]:", r"format-volume", r"mkfs", r"\bdd\b",
    r"diskpart", r"clear-disk", r"\bshred\b", r"\bwipe",
    r"shutdown", r"restart-computer", r"stop-computer", r"\breboot\b", r"\bpoweroff\b",
    r"\bhalt\b", r"reg(\.exe)?\s+delete", r"remove-itemproperty", r"uninstall",
    r"\bapt(-get)?\s+(remove|purge)", r"\bbrew\s+uninstall", r"\bwinget\s+uninstall",
    r"\bchmod\b", r"\bchown\b", r"takeown", r"icacls",
    r"\bmv\b", r"move-item", r"\bmove\b", r">\s*[^&|]",
    r"stop-process", r"\bspps\b", r"taskkill", r"\bpkill\b", r"\bkillall\b", r"\bkill\s+-9",
    # Other ways to delete or overwrite.
    r"[.:](delete|move|writeall(text|bytes|lines))\s*\(", r"rmtree", r"\bunlink\b",
    r"-delete\b", r"\bgit\s+(clean|reset\s+--hard)", r"set-content", r"out-file",
    r"\bsc\s+delete", r"\btruncate\b",
    # Running code that is downloaded or hidden.
    r"\biex\b", r"invoke-expression", r"frombase64string", r"-outfile\b",
    r"\b(powershell|pwsh)(\.exe)?\b[^|;\n]*\s-e\w*\s+[a-z0-9+/=]{16,}",
    r"\|\s*((ba|z|da)?sh|pwsh|powershell|cmd|python\d?(\.\d+)?|node|perl|ruby)\b",
    r"\$\(\s*(curl|wget|iwr|invoke-webrequest)\b",
]
# Parts that are also ordinary words or code ("el login del proyecto", "a -> b"): not
# used on text typed into a terminal, which is often prose or code for a program there.
_WORDY = {r"\brd\b", r"\bdel\b", r"\bri\b", r"\bhalt\b", r"\bmove\b", r">\s*[^&|]"}
_DESTRUCTIVE = re.compile("|".join(_DESTRUCTIVE_PARTS), re.IGNORECASE)
_DESTRUCTIVE_TYPED = re.compile("|".join(p for p in _DESTRUCTIVE_PARTS if p not in _WORDY),
                                re.IGNORECASE)


def is_destructive(command: str, typed: bool = False) -> bool:
    return bool((_DESTRUCTIVE_TYPED if typed else _DESTRUCTIVE).search(command))


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    func: Callable[..., Any]
    risk: Risk
    # UI tools only describe what happened; the app performs the action on the UI thread.
    ui_action: bool = False
    # For SENSITIVE tools: builds the (title, detail) shown in the confirmation dialog.
    confirm_text: Callable[..., tuple[str, str]] | None = None

    def declaration(self) -> types.FunctionDeclaration:
        return types.FunctionDeclaration(
            name=self.name, description=self.description, parameters=self.parameters
        )


def _params(required: list[str] | None = None, **props: tuple[str, str]) -> dict[str, Any]:
    """Build a JSON schema from name=(type, description) pairs."""
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {k: {"type": t, "description": d} for k, (t, d) in props.items()},
    }
    if required:
        schema["required"] = required
    return schema


OS_NAME = system.os_name()


def _open_title(url: str) -> str:
    return ("Open a page on this computer or your local network"
            if browser.is_local_address(url) else "Open a web page")

TOOLS: dict[str, Tool] = {
    t.name: t
    for t in [
        # ---- read ----
        Tool("get_datetime", "Get the current local date, time and timezone.",
             _params(), system.get_datetime, Risk.READ),
        Tool("get_system_info",
             "Get operating system, CPU, memory, disk and battery usage of this computer.",
             _params(), system.get_system_info, Risk.READ),
        Tool("list_processes",
             "List the running programs using the most memory or CPU.",
             _params(sort_by=("string", "'memory' (default) or 'cpu'."),
                     limit=("integer", "How many to return, default 15.")),
             shell.list_processes, Risk.READ),
        Tool("list_directory",
             "List the files and folders inside a folder. Accepts ~ for the home folder.",
             _params(path=("string", "Folder path, e.g. '~/Downloads'. Default: home.")),
             files.list_directory, Risk.READ),
        Tool("search_files",
             "Find files or folders by name under a folder (default: home). "
             "Plain text matches anywhere in the name; glob patterns like '*.pdf' also work.",
             _params(["pattern"], pattern=("string", "Name or glob pattern."),
                     folder=("string", "Where to search, default '~'.")),
             files.search_files, Risk.READ),
        # ---- safe ----
        Tool("open_url", "Open a web page in the user's default browser.",
             _params(["url"], url=("string", "Absolute http(s) URL.")),
             system.open_url, Risk.SAFE, confirm_text=lambda url: (_open_title(url), url)),
        Tool("open_app",
             "Launch an installed application by name, including Microsoft Store apps on "
             "Windows. App names are usually in the system's language (e.g. 'Calculadora').",
             _params(["name"], name=("string", "Application name, e.g. 'Spotify', 'WhatsApp'.")),
             apps.open_app, Risk.SAFE),
        Tool("open_path",
             "Open a file with its default application, or a folder in the file manager.",
             _params(["path"], path=("string", "File or folder path, ~ allowed.")),
             apps.open_path, Risk.SAFE,
             confirm_text=lambda path: (
                 ("Run a program or script" if apps.is_runnable(path)
                  else "Open a file downloaded from the Internet" if apps.is_download(path)
                  else "Open a file"),
                 path)),
        Tool("look_at_screen",
             "Take a screenshot so you can see the screen (or one window) as an image. Use it "
             "before acting in apps, when unsure what's on screen, and to check the result. "
             "kai's own bar may appear at the bottom.",
             _params(window=("string", "Optional window title to capture just that window.")),
             screen.look_at_screen, Risk.SAFE,
             confirm_text=lambda window=None: (
                 "Look at the screen", f"Send a screenshot of {window or 'the screen'} to Gemini")),
        Tool("read_window",
             "List the buttons, fields, menus, links and texts of an app window through the "
             "system accessibility tree, numbered for click_element; of a terminal, also "
             "the text it shows. More exact than a screenshot; if it finds little, use "
             "look_at_screen.",
             _params(["window"], window=("string", "Window title or part of it.")),
             uia.read_window, Risk.READ),
        Tool("list_windows",
             "List the titles of the open windows on the desktop.",
             _params(), desktop.list_windows, Risk.READ),
        Tool("focus_window",
             "Bring an open window to the front, matching its title (partial names work).",
             _params(["title"], title=("string", "Window title or part of it.")),
             desktop.focus_window, Risk.SAFE),
        Tool("type_text",
             "Type text into an app as if using the keyboard, e.g. to write in Notepad or "
             "fill a field. Always pass the target window's title: kai's own window may have "
             "the focus. Newlines press Enter.",
             _params(["text", "window"], text=("string", "Text to type."),
                     window=("string", "Title (or part) of the window to type into.")),
             desktop.type_text, Risk.CONTROL,
             confirm_text=lambda text, window=None: (
                 f"Type into {desktop.target_title(window)}", text)),
        Tool("press_keys",
             "Press a key or shortcut in an app, e.g. 'ctrl+t' (new tab), 'ctrl+s', 'enter', "
             "'alt+tab', 'ctrl+shift+esc'. Always pass "
             "the target window's title.",
             _params(["keys", "window"], keys=("string", "Keys joined with '+'."),
                     window=("string", "Title (or part) of the window.")),
             desktop.press_keys, Risk.CONTROL,
             confirm_text=lambda keys, window=None: (
                 f"Press keys in {desktop.target_title(window)}", keys)),
        Tool("click",
             "Click at a point of the last look_at_screen image, with x and y from 0 to 1000 "
             "(0,0 = top-left of that image). Use it when read_window can't see the element.",
             _params(["x", "y"], x=("number", "0-1000 from the left edge of the screenshot."),
                     y=("number", "0-1000 from the top edge of the screenshot."),
                     button=("string", "'left' (default) or 'right'."),
                     double=("boolean", "True for a double-click.")),
             screen.click, Risk.CONTROL,
             confirm_text=lambda x, y, button="left", double=False: (
                 "Click on the screen", screen.describe_click(x, y, button, double))),
        Tool("scroll",
             "Scroll the mouse wheel, optionally over a point of the last screenshot (0-1000).",
             _params(["direction"], direction=("string", "'down' or 'up'."),
                     amount=("integer", "Wheel steps, default 5."),
                     x=("number", "Optional point to scroll over, 0-1000."),
                     y=("number", "Optional point to scroll over, 0-1000.")),
             screen.scroll, Risk.CONTROL),
        Tool("fill_field",
             "Put text into a field listed by read_window (replacing its content), by its "
             "number. Prefer it to click_element + type_text.",
             _params(["number", "text"], number=("integer", "Field number from read_window."),
                     text=("string", "Text to put in the field.")),
             uia.fill_field, Risk.CONTROL,
             confirm_text=lambda number, text: (f"Type into {uia.describe(number)}", text)),
        Tool("click_element",
             "Click an element listed by read_window, by its number. Buttons and links are "
             "pressed directly, so popups covering them don't matter.",
             _params(["number"], number=("integer", "Element number from read_window."),
                     double=("boolean", "True for a double-click."),
                     button=("string", "'left' (default) or 'right'.")),
             uia.click_element, Risk.CONTROL,
             confirm_text=lambda number, double=False, button="left": (
                 "Click in an app", uia.describe(number))),
        # ---- kai's browser ----
        Tool("browser_open",
             "Open a web page in kai's own browser window, which kai can read and control. "
             "Use it for any web task (searching, reading, filling forms). Returns the page "
             "title, URL, the numbered links/buttons/fields in view and the page text.",
             _params(["url"], url=("string", "URL; for searches use e.g. "
                                    "'https://duckduckgo.com/?q=…' or 'https://www.google.com/search?q=…'.")),
             browser.browser_open, Risk.SAFE,
             confirm_text=lambda url: (_open_title(url), url)),
        Tool("browser_read",
             "Read kai's browser page again: numbered elements in view and the page text. "
             "Long pages come in parts; pass part=2, 3… to read on.",
             _params(part=("integer", "Text part to read, default 1.")),
             browser.browser_read, Risk.READ),
        Tool("browser_click", "Click a link, button or other element of kai's browser page "
             "by its number. Returns the updated page.",
             _params(["element"], element=("integer", "Element number from the last read.")),
             browser.browser_click, Risk.CONTROL,
             confirm_text=lambda element: (
                 f"Click in kai's browser, {browser.where()}", browser.describe(element))),
        Tool("browser_type",
             "Type into a field of kai's browser page by its number (replaces its content). "
             "submit=true presses Enter afterwards, e.g. to search.",
             _params(["element", "text"], element=("integer", "Field number from the last read."),
                     text=("string", "Text to type."),
                     submit=("boolean", "Press Enter after typing.")),
             browser.browser_type, Risk.CONTROL,
             confirm_text=lambda element, text, submit=False: (
                 f"Type in kai's browser, {browser.where()} ({browser.describe(element)})",
                 text)),
        Tool("browser_scroll", "Scroll kai's browser page down or up and read what comes into view.",
             _params(["direction"], direction=("string", "'down' or 'up'.")),
             browser.browser_scroll, Risk.READ),
        Tool("browser_back", "Go back to the previous page in kai's browser.",
             _params(), browser.browser_back, Risk.SAFE),
        Tool("browser_screenshot",
             "See kai's browser page as an image, for images, charts or layouts the text "
             "doesn't capture.",
             _params(), browser.browser_screenshot, Risk.READ),
        Tool("open_diagnostics",
             "Open kai's 'Send diagnostics' window so the user can review and send a report "
             "with kai's logs, system info and, while its box stays ticked, this conversation "
             "(never the API key). Use it when the "
             "user reports a problem with kai or asks to send diagnostics. Nothing is sent "
             "until the user clicks Send.",
             _params(),
             lambda: "The diagnostics window is open. The user must click Send to upload it.",
             Risk.SAFE, ui_action=True),
        # ---- sensitive: the user confirms each call ----
        Tool("run_command",
             f"Run a {shell.SHELL_NAME} command on this computer ({OS_NAME}) and get its output. "
             "Use it for anything the other tools can't do: settings, files, network, installed "
             "software, etc. The user sees the exact command and must approve it, so prefer "
             "one clear, safe command. Runs in the user's home folder, non-interactively (no sudo or "
             "password prompts). It waits up to 60 s; a command still running then is left running. "
             "To start something that keeps running (a game, an app, a server), set background "
             "to true: you get its first seconds of output and the conversation goes on.",
             _params(["command", "reason"],
                     command=("string", f"The {shell.SHELL_NAME} command to run."),
                     reason=("string", "Short explanation for the user, in their language."),
                     background=("boolean", "Start it and return after a few seconds.")),
             shell.run_command, Risk.SENSITIVE,
             confirm_text=lambda command, reason="", background=False: (reason or "Run a command", command)),
        Tool("close_window",
             "Close an app window the normal way, like clicking its X (the app may ask to "
             "save). Use this to close programs; kill_process only if this fails.",
             _params(["title"], title=("string", "Window title or part of it.")),
             desktop.close_window, Risk.SENSITIVE,
             confirm_text=lambda title: ("Close a window", desktop.target_title(title))),
        Tool("kill_process", "Force a program to quit by its process id (see list_processes). "
             "Unsaved work is lost: only when close_window fails or the app hangs.",
             _params(["pid"], pid=("integer", "Process id.")),
             shell.kill_process, Risk.SENSITIVE,
             confirm_text=lambda pid: ("Close a program", shell.describe_kill(pid))),
    ]
}


# Tools that work on other apps' windows: kai folds its conversation panel first so it
# doesn't cover them.
ON_THE_DESKTOP = {"look_at_screen", "click", "scroll", "read_window", "click_element",
                  "fill_field", "press_keys", "type_text", "focus_window", "open_app"}

DECLINED = "The user declined this action."

# Key of the JPEG in a tool result; live.py sends it as an image part, not as JSON.
IMAGE_KEY = "_image"


def declarations() -> list[types.Tool]:
    return [types.Tool(function_declarations=[t.declaration() for t in TOOLS.values()])]


def is_ui_action(name: str) -> bool:
    tool = TOOLS.get(name)
    return tool is not None and tool.ui_action


# What these return is the user's own: kai asks before sending it to a website (see flow).
_PRIVATE_READS = {"read_window": "a window", "run_command": "a command's output",
                  "list_directory": "a list of your files", "search_files": "a list of your files"}


def leak(tool: Tool, args: dict[str, Any]) -> tuple[str, str, str] | None:
    """Whether this call would send a website a text kai read in a private place: a site
    where the user is signed in, a window, a command's output. Returns (the site it
    would go to, the place it was read in, the text) or None."""
    try:
        if tool.name in ("browser_open", "open_url"):
            url = browser.web_url(str(args.get("url", "")))
            to, text = browser.site(url), flow.url_payload(url)
        elif tool.name == "browser_type":
            to, text = browser.page_site(), str(args.get("text", ""))
        else:
            return None
    except ValueError:
        return None  # not a web address: the tool refuses it
    found = flow.carried(text, to)
    return (to or "a website", *found) if found else None


def needs_confirmation(tool: Tool, args: dict[str, Any], level: Permission) -> bool:
    if tool.risk is Risk.READ or tool.ui_action:
        return False
    # Asked at every level: destructive commands, opening a program or script (that is
    # running it) or a file downloaded from the Internet, and destructive text typed
    # where it would run as a command.
    if tool.name == "run_command" and is_destructive(args.get("command", "")):
        return True
    if tool.name == "open_path" and (apps.is_runnable(args.get("path", ""))
                                     or apps.is_download(args.get("path", ""))):
        return True
    if tool.name == "type_text" and is_destructive(args.get("text", ""), typed=True) \
            and desktop.runs_commands(args.get("window")):
        return True
    if level is Permission.STRICT:
        return True
    if level is Permission.BALANCED:
        if tool.risk is Risk.SENSITIVE:
            return True
        if tool.name == "press_keys" and desktop.uses_system_key(args.get("keys", "")):
            return True  # win+r and the like open places that run commands
        if tool.name in ("type_text", "press_keys"):
            return desktop.runs_commands(args.get("window"))
        if tool.name in ("fill_field", "click_element"):
            # The window read_window last read: a field and OK in the Run dialog, or
            # Explorer's address bar, run commands as well as typing does.
            return desktop.runs_commands(uia.last_window() or None)
        if leak(tool, args):
            return True
        if tool.name in ("browser_open", "open_url"):
            # A page must not send kai to the router or to a program on this computer.
            return browser.is_local_address(args.get("url", ""))
        if tool.name in ("browser_type", "browser_click"):
            # On a site where the user has an account, typing and buttons can send,
            # buy or delete in their name.
            return browser.account_page(args.get("element"), typing=tool.name == "browser_type")
        if tool.name == "click":
            # Judged by the window under the point: a double click on a file in a file
            # manager or on the desktop runs it, as open_path would.
            return screen.lands_where_commands_run(args.get("x"), args.get("y"))
    return False


def call(name: str, args: dict[str, Any] | None, confirm: Confirm | None = None,
         level: Permission = Permission.BALANCED) -> dict[str, Any]:
    """Run a tool and wrap its outcome in a function-response payload."""
    tool = TOOLS.get(name)
    if tool is None:
        return {"error": f"Unknown tool: {name}"}
    args = args or {}
    try:
        if needs_confirmation(tool, args, level):
            if tool.confirm_text:
                title, detail = tool.confirm_text(**args)
            else:
                title, detail = name.replace("_", " ").capitalize(), ", ".join(map(str, args.values()))
            if found := leak(tool, args):
                to, place, text = found
                title = f"Send {to} something kai read in {place}"
                detail += f"\n\nIt carries this, which kai read in {place}:\n{text}"
            if confirm is None or not confirm(title, detail):
                log.info("Tool %s: declined by the user", name)
                return {"error": DECLINED}
        if name in ON_THE_DESKTOP:
            overlay.step_aside()
        result = tool.func(**args)
        if name in _PRIVATE_READS:
            flow.remember(_PRIVATE_READS[name], result)
        if isinstance(result, screen.Image):
            return {"result": result.text, IMAGE_KEY: result.jpeg}
        if isinstance(result, bytes):  # a bare JPEG
            return {"result": "Image attached.", IMAGE_KEY: result}
        return {"result": result}
    except Exception as e:
        # Only the exception type: messages can echo the user's arguments.
        log.warning("Tool %s raised %s", name, type(e).__name__)
        return {"error": str(e)}

"""Screenshots for the model, and mouse control in screenshot coordinates.

Coordinates are normalized to 0-1000 over the last screenshot (what Gemini is
best at), and mapped back to real screen pixels when clicking. Works on
Windows and Linux on X11; Wayland blocks both capture and synthetic input.
"""

from __future__ import annotations

import io
import time
from dataclasses import dataclass

from kai.tools import desktop, overlay

MAX_SIDE = 1280  # pixels: enough to read text, light on tokens
JPEG_QUALITY = 70

# Screen region (left, top, width, height) of the last screenshot, in pixels.
_last_region: tuple[int, int, int, int] | None = None
_last_jpeg: bytes = b""  # the last screenshot, for the opt-in debug recording
_last_click: tuple[float, float, str] | None = None  # x, y and what it landed on


def last_jpeg() -> bytes:
    return _last_jpeg


@dataclass
class Image:
    """A tool result that carries a picture for the model."""
    jpeg: bytes
    text: str


def to_jpeg(img) -> bytes:
    img = img.convert("RGB")
    img.thumbnail((MAX_SIDE, MAX_SIDE))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=JPEG_QUALITY)
    return buf.getvalue()


def look_at_screen(window: str | None = None) -> Image:
    import mss
    from PIL import Image as PILImage

    global _last_region, _last_jpeg
    overlay.step_aside()
    try:
        sct = mss.mss()
    except Exception as e:
        raise RuntimeError(f"Can't capture the screen: {e}") from e
    with sct:
        if window:
            win = desktop._find_window(window)
            desktop.focus_window(win.title)
            left, top, width, height = win.left, win.top, win.width, win.height
            # Keep the region on the screens (maximized windows overhang a few pixels).
            bounds = sct.monitors[0]
            right = min(left + width, bounds["left"] + bounds["width"])
            bottom = min(top + height, bounds["top"] + bounds["height"])
            left, top = max(left, bounds["left"]), max(top, bounds["top"])
            region = {"left": left, "top": top, "width": right - left, "height": bottom - top}
            what = f"the window '{win.title}'"
        else:
            region = dict(sct.monitors[1])  # the primary screen
            what = "the screen"
        try:
            with overlay.hidden():
                shot = sct.grab(region)
        except mss.exception.ScreenShotError as e:
            raise RuntimeError(
                "The screen can't be captured right now. On Windows this happens while a "
                "security prompt (User Account Control) or the lock screen is showing: "
                "ask the user to answer it themselves.") from e
    img = PILImage.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    _last_region = (region["left"], region["top"], shot.size[0], shot.size[1])
    _last_jpeg = to_jpeg(img)
    return Image(_last_jpeg,
                 f"Screenshot of {what} attached. To click something in it, call click with "
                 "x and y from 0 to 1000 relative to this image (0,0 is its top-left corner).")


def _to_screen(x: float, y: float) -> tuple[int, int]:
    if _last_region is None:
        raise RuntimeError("Take a screenshot with look_at_screen first.")
    if not (0 <= x <= 1000 and 0 <= y <= 1000):
        raise ValueError("x and y go from 0 to 1000.")
    left, top, width, height = _last_region
    return round(left + x / 1000 * (width - 1)), round(top + y / 1000 * (height - 1))


def lands_where_commands_run(x, y) -> bool:
    """Whether a click at this point of the last screenshot needs the user's yes: see
    desktop.point_runs_commands."""
    try:
        px, py = _to_screen(float(x), float(y))
    except (RuntimeError, ValueError, TypeError):
        return False  # no screenshot or a point outside it: the tool fails before clicking
    return desktop.point_runs_commands(px, py)


def describe_click(x, y, button: str = "left", double: bool = False) -> str:
    """What a click would do, for the confirmation dialog: the point and what is there."""
    from kai.tools import uia

    kind = "Double-click" if double else f"{button} click".capitalize()
    text = f"{kind} at {x:g}, {y:g} of the last screenshot"
    try:
        px, py = _to_screen(float(x), float(y))
    except (RuntimeError, ValueError, TypeError):
        return text
    if hit := uia.describe_point(px, py):
        return f"{text}, on {hit}"
    w = desktop.window_at(px, py)
    return f"{text}, in '{w.title}'" if w is not None and w.title else text


def click_point(px: int, py: int, button: str = "left", double: bool = False) -> None:
    from pynput.mouse import Button, Controller

    if own := desktop.own_window_at(px, py):
        # kai's own dialogs (permission, diagnostics, settings) are the user's to answer.
        raise PermissionError(f"Not clicked: that point is on kai's own '{own}' window, "
                              "which only the user may use.")
    overlay.step_aside((px, py))
    mouse = Controller()
    mouse.position = (px, py)
    time.sleep(0.05)
    mouse.click(Button.right if button == "right" else Button.left, 2 if double else 1)
    time.sleep(0.3)


def click(x: float, y: float, button: str = "left", double: bool = False) -> str:
    from kai.tools import uia

    global _last_click
    px, py = _to_screen(x, y)
    hit = uia.describe_point(px, py)  # before clicking: the click may change the screen
    previous, _last_click = _last_click, (x, y, hit)
    if previous and abs(previous[0] - x) <= 15 and abs(previous[1] - y) <= 15 \
            and previous[2] == hit:
        _last_click = None  # a deliberate second try after this warning goes through
        raise RuntimeError(
            f"Not clicked: you just clicked about here ({previous[0]:g}, {previous[1]:g})"
            + (f" and it landed on {hit}" if hit else "") + ". Repeating it won't help. "
            "Look at the screenshot again and aim at the center of what you want, or try "
            "another way (read_window, a keyboard shortcut), or ask the user.")
    click_point(px, py, button, double)
    kind = ("Double-clicked" if double else "Right-clicked" if button == "right" else "Clicked")
    landed = (f" It landed on: {hit}. If that's not what you meant, aim again." if hit else "")
    return (f"{kind} at ({x:g}, {y:g}).{landed} This only says the click was sent: take a "
            "new screenshot and check before telling the user it worked.")


def scroll(direction: str = "down", amount: int = 5, x: float | None = None,
           y: float | None = None) -> str:
    from pynput.mouse import Controller

    mouse = Controller()
    if x is not None and y is not None:
        mouse.position = _to_screen(x, y)
        time.sleep(0.05)
    steps = max(1, min(int(amount), 30))
    mouse.scroll(0, steps if direction.lower().startswith("u") else -steps)
    return f"Scrolled {direction} {steps} steps."

"""kai's own browser window, driven through Playwright.

kai reads pages as text plus a numbered list of the links, buttons and fields
in view, and acts on those numbers, which is far more reliable than guessing
keystrokes. It uses a separate profile (logins made there are kept), launched
with Edge or Chrome when installed, else Playwright's own Chromium, which is
downloaded on first use.

Playwright's sync API is bound to the thread that started it, so every call
runs on one dedicated worker thread.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path

from kai import config

log = logging.getLogger(__name__)

TEXT_CHUNK = 3000  # characters of page text per read
MAX_ELEMENTS = 80
TIMEOUT_MS = 15_000  # page loads
ACTION_MS = 5_000  # clicking or filling an element

_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="kai-browser")
_pw = None
_ctx = None
_page = None
_described: dict[int, str] = {}  # element number -> description from the last read
_download_news: list[str] = []  # download events not yet reported to the model
_saving: set[str] = set()  # downloads still running (they hold the browser thread)

# Marks the visible interactive elements with data-kai="n" and describes them.
_SNAPSHOT_JS = r"""
(max) => {
  const sel = 'a[href],button,input:not([type=hidden]),select,textarea,summary,' +
    '[role=button],[role=link],[role=tab],[role=menuitem],[role=checkbox],[role=radio],' +
    '[role=option],[role=switch],[role=combobox],[role=searchbox],[role=textbox],' +
    '[contenteditable=""],[contenteditable=true],[onclick]';
  document.querySelectorAll('[data-kai]').forEach(e => e.removeAttribute('data-kai'));
  const out = [];
  let n = 0;
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) continue;
    if (r.bottom < 0 || r.top > innerHeight || r.right < 0 || r.left > innerWidth) continue;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none' || st.opacity === '0') continue;
    const tag = el.tagName.toLowerCase();
    let role = el.getAttribute('role') || tag;
    if (tag === 'input') role = 'input:' + (el.type || 'text');
    if (tag === 'a') role = 'link';
    let label = el.getAttribute('aria-label') || el.innerText || el.value ||
                el.placeholder || el.title || el.getAttribute('alt') || '';
    if (!label.trim()) {
      const img = el.querySelector('img[alt],svg[aria-label]');
      if (img) label = img.getAttribute('alt') || img.getAttribute('aria-label') || '';
    }
    label = label.trim().replace(/\s+/g, ' ').slice(0, 80);
    if (!label && tag === 'a') label = (el.getAttribute('href') || '').slice(0, 60);
    n++;
    el.setAttribute('data-kai', n);
    let extra = '';
    if (el.checked) extra = ' [checked]';
    if (el.disabled) extra += ' [disabled]';
    out.push(n + ' ' + role + (label ? ' "' + label + '"' : '') + extra);
    if (n >= max) break;
  }
  return {elements: out, scrollY: Math.round(scrollY),
          height: document.documentElement.scrollHeight, view: innerHeight};
}
"""


def _channels() -> list[str | None]:
    if sys.platform == "win32":
        return ["msedge", "chrome", None]
    return ["chrome", "msedge", None]  # None = Playwright's bundled Chromium


def _use_own_browser_dir() -> None:
    """In the packaged app keep Playwright's Chromium in a per-user cache folder.

    Frozen, Playwright would otherwise put it inside the install folder, which may
    not be writable and is wiped by updates.
    """
    if not getattr(sys, "frozen", False) or "PLAYWRIGHT_BROWSERS_PATH" in os.environ:
        return
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(base / "kai" / "browsers")


def _install_chromium() -> None:
    """Download Playwright's Chromium with its bundled driver (no Python needed)."""
    from playwright._impl._driver import compute_driver_executable, get_driver_env

    log.info("Downloading Chromium for kai's browser")
    node, cli = compute_driver_executable()
    kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    subprocess.run([node, cli, "install", "chromium"], env=get_driver_env(),
                   check=True, capture_output=True, timeout=600, **kwargs)


def _launch():
    global _pw, _ctx, _page
    from playwright.sync_api import Error, sync_playwright

    if _pw is None:
        _use_own_browser_dir()
        _pw = sync_playwright().start()
    profile = config.config_dir() / "browser"
    errors = []
    for attempt in range(2):
        for channel in _channels():
            try:
                _ctx = _pw.chromium.launch_persistent_context(
                    str(profile), channel=channel, headless=False, no_viewport=True,
                    args=["--start-maximized"])
                log.info("Browser started (%s)", channel or "bundled chromium")
                break
            except Error as e:
                errors.append(f"{channel}: {str(e).splitlines()[0]}")
        if _ctx is not None or attempt:
            break
        _install_chromium()
    if _ctx is None:
        raise RuntimeError("Could not start a browser. " + " | ".join(errors[-3:]))
    _ctx.set_default_timeout(TIMEOUT_MS)
    _ctx.on("page", _on_new_page)
    for page in _ctx.pages:
        page.on("download", _on_download)
    _ctx.on("close", _on_closed)
    _page = _ctx.pages[0] if _ctx.pages else _ctx.new_page()


def _on_new_page(page) -> None:
    global _page
    _page = page  # links that open a new tab: follow them
    page.on("download", _on_download)


def downloads_dir() -> Path:
    folder = Path.home() / "Downloads"
    return folder if folder.is_dir() else Path.home()


def _free_name(folder: Path, name: str) -> Path:
    target = folder / name
    stem, suffix, n = target.stem, target.suffix, 1
    while target.exists():
        n += 1
        target = folder / f"{stem} ({n}){suffix}"
    return target


def _on_download(download) -> None:
    """Playwright keeps downloads in a temporary folder: save them to Downloads."""
    target = _free_name(downloads_dir(), download.suggested_filename or "download")
    _download_news.append(f"Downloading {target.name} to {target.parent} (in progress).")
    log.info("Download started: %s", target.name)
    _saving.add(target.name)
    _executor.submit(_save_download, download, target)  # runs after the current call


def _save_download(download, target: Path) -> None:
    try:
        download.save_as(target)  # waits until the download has finished
        size = target.stat().st_size / 1e6
        _download_news.append(f"Download finished: {target} ({size:.1f} MB).")
        log.info("Download saved: %s (%.1f MB)", target, size)
    except Exception as e:
        _download_news.append(f"Download of {target.name} failed: {e}")
        log.warning("Download of %s failed: %s", target.name, e)
    finally:
        _saving.discard(target.name)


def _on_closed(_ctx_) -> None:
    global _ctx, _page
    _ctx = _page = None


def _current():
    global _page
    if _ctx is None:
        _launch()
    if _page is None or _page.is_closed():
        open_pages = [p for p in _ctx.pages if not p.is_closed()]
        _page = open_pages[-1] if open_pages else _ctx.new_page()
    return _page


def _settle(page) -> None:
    try:
        page.wait_for_load_state("domcontentloaded", timeout=TIMEOUT_MS)
        page.wait_for_load_state("networkidle", timeout=2500)
    except Exception:
        pass  # busy pages never go idle; what has loaded is enough


def _text(page) -> str:
    text = page.evaluate("() => document.body ? document.body.innerText : ''")
    return re.sub(r"\n\s*\n+", "\n", text).strip()


def _mark(page) -> dict:
    info = page.evaluate(_SNAPSHOT_JS, MAX_ELEMENTS)
    _described.clear()
    for line in info["elements"]:
        number, _, desc = line.partition(" ")
        _described[int(number)] = desc
    return info


def _snapshot(page, part: int = 1) -> str:
    from playwright.sync_api import Error

    page.wait_for_timeout(400)  # let a click or Enter start its navigation
    for attempt in range(3):
        _settle(page)
        try:
            info = _mark(page)
            break
        except Error as e:  # the page navigated while being read
            if "context was destroyed" not in str(e) or attempt == 2:
                raise
    text = _text(page)
    parts = max(1, -(-len(text) // TEXT_CHUNK))
    part = min(max(1, part), parts)
    chunk = text[(part - 1) * TEXT_CHUNK: part * TEXT_CHUNK]
    room = info["height"] - info["view"]
    if room <= 5:
        position = "whole page in view"
    elif info["scrollY"] <= 5:
        position = "top of the page, more below"
    elif info["scrollY"] >= room - 5:
        position = "bottom of the page"
    else:
        position = f"scrolled {round(100 * info['scrollY'] / room)}% down"
    page.wait_for_timeout(300)  # a click that downloads reports it a moment later
    lines = [*_take_download_news(), f"Title: {page.title()}", f"URL: {page.url}",
             f"Elements in view ({position}; use their numbers):",
             *(info["elements"] or ["(none)"]),
             f"Page text, part {part} of {parts}:", chunk or "(no text)"]
    return "\n".join(lines)


def _take_download_news() -> list[str]:
    news = _download_news[:]
    del _download_news[: len(news)]
    return news


def _await_navigation(page, before: str) -> None:
    """After a click or Enter, give a navigation a moment to start."""
    try:
        page.wait_for_url(lambda u: u != before, timeout=1500, wait_until="commit")
    except Exception:
        pass  # nothing navigated: the action changed the page in place


def _call(fn, *args):
    """Run on the browser thread; if the user closed the window, reopen it and retry."""
    global _ctx, _page
    from playwright.sync_api import Error

    try:
        return fn(*args)
    except Error as e:
        # Only the browser itself having closed: page errors like
        # net::ERR_CONNECTION_CLOSED must not restart it and lose every tab.
        if type(e).__name__ != "TargetClosedError" and \
                "has been closed" not in str(e).lower():
            raise
        log.info("Browser window was closed; reopening it")
        try:
            if _ctx is not None:
                _ctx.close()
        except Exception:
            pass
        _ctx = _page = None
        return fn(*args)


def _run(fn, *args):
    if _saving:
        raise RuntimeError(
            f"kai's browser is busy downloading {', '.join(sorted(_saving))} to "
            f"{downloads_dir()}. It can't do anything else until that finishes: tell the "
            "user, and check the folder with list_directory later.")
    try:
        return _executor.submit(_call, fn, *args).result(timeout=120)
    except FutureTimeout:
        raise RuntimeError("kai's browser is not responding. Try again.") from None


def _element(page, number: int):
    number = int(number)
    loc = page.locator(f'[data-kai="{number}"]')
    if loc.count():
        return loc.first
    # Pages often re-render after loading, dropping the marks: find it again by description.
    wanted = _described.get(number)
    _mark(page)
    same = [n for n, desc in _described.items() if wanted and desc == wanted]
    if len(same) == 1:  # with several alike (e.g. "Reply" buttons) it could be any
        return page.locator(f'[data-kai="{same[0]}"]').first
    raise LookupError(f"Element {number} is not on the page any more. Read the page again.")


def describe(number: int) -> str:
    return _described.get(int(number), f"element {number}")


# ---- tools ----

def web_url(url: str) -> str:
    """The http(s) URL to open. Other schemes are refused: file: would let a page's
    instructions read local files through kai, javascript: and others run code."""
    url = url.strip()
    if re.match(r"^[a-z][a-z0-9+.-]*://", url, re.IGNORECASE):
        if not re.match(r"^https?://", url, re.IGNORECASE):
            raise ValueError("kai's browser only opens http and https pages.")
        return url
    if re.match(r"^[a-z][a-z0-9+.-]*:(?!\d)", url, re.IGNORECASE):  # mailto:, file:, …
        raise ValueError("kai's browser only opens http and https pages.")
    local = re.match(r"^(localhost|127\.0\.0\.1)(:\d+)?(/|$)", url)
    return ("http://" if local else "https://") + url


def browser_open(url: str) -> str:
    target = web_url(url)

    def go():
        page = _current()
        page.goto(target, wait_until="domcontentloaded")
        page.bring_to_front()
        return _snapshot(page)
    return _run(go)


def browser_read(part: int = 1) -> str:
    def read():
        if _ctx is None:
            raise RuntimeError("kai's browser is not open. Use browser_open first.")
        return _snapshot(_current(), part)
    return _run(read)


def browser_click(element: int) -> str:
    def click():
        page = _current()
        before = page.url
        target = _element(page, element)
        try:
            target.click(timeout=ACTION_MS)
        except Exception as e:
            if "Timeout" not in type(e).__name__:
                raise
            target.click(force=True, timeout=ACTION_MS)  # something overlays it: click anyway
        _await_navigation(page, before)
        return _snapshot(_current())  # the click may have opened a new tab
    return _run(click)


def browser_type(element: int, text: str, submit: bool = False) -> str:
    def type_():
        page = _current()
        target = _element(page, element)
        editable = target.evaluate(
            "e => e.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(e.tagName) "
            "|| ['textbox', 'searchbox', 'combobox'].includes(e.getAttribute('role'))")
        if not editable:
            raise ValueError(f"Element {element} is not a text field. Read the page and pick "
                             "an input, or click it first if it opens one.")
        try:
            target.fill(text, timeout=ACTION_MS)
        except Exception:  # not a plain field (e.g. rich editors): type into it
            target.click(timeout=ACTION_MS)
            page.keyboard.type(text)
        if submit:
            before = page.url
            page.keyboard.press("Enter")  # the field keeps the focus; sites may swap the node
            _await_navigation(page, before)
        return _snapshot(_current())
    return _run(type_)


def browser_scroll(direction: str = "down") -> str:
    def scroll():
        page = _current()
        sign = -1 if direction.lower().startswith("u") else 1
        page.evaluate("(s) => window.scrollBy(0, s * innerHeight * 0.8)", sign)
        page.wait_for_timeout(300)
        return _snapshot(page)
    return _run(scroll)


def browser_back() -> str:
    def back():
        page = _current()
        page.go_back(wait_until="domcontentloaded")
        return _snapshot(page)
    return _run(back)


def browser_screenshot() -> bytes:
    """JPEG of the visible part of the page, for when the text isn't enough."""
    def shot():
        if _ctx is None:
            raise RuntimeError("kai's browser is not open. Use browser_open first.")
        return _current().screenshot(type="jpeg", quality=70)
    return _run(shot)


def shutdown() -> None:
    """Close kai's browser window. The next browser tool opens it again, on a blank page."""
    def close():
        global _pw, _ctx, _page
        try:
            if _ctx is not None:
                _ctx.close()
            if _pw is not None:
                _pw.stop()
        except Exception:
            pass
        _pw = _ctx = _page = None
        _described.clear()  # the numbers of its last page name nothing now
        _download_news.clear()
    try:
        _executor.submit(close).result(timeout=10)
    except Exception:
        pass

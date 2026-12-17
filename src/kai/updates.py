"""Tells the user when a newer kai has been released.

Once at start kai asks GitHub for the number of the latest release (the request
carries kai's version and nothing else). A newer one adds "Get kai X.Y.Z…" to the
menu, which opens the releases page in the user's browser: kai never downloads or
installs anything by itself. Can be turned off in Settings.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import urllib.request

from PySide6.QtCore import QObject, Signal

from kai import __version__

log = logging.getLogger(__name__)

LATEST_API = "https://api.github.com/repos/ccarrillomanzanares/kai/releases/latest"
RELEASES_PAGE = "https://github.com/ccarrillomanzanares/kai/releases/latest"
_VERSION = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")


def _numbers(version: str) -> tuple[int, ...] | None:
    m = _VERSION.fullmatch(version.strip())
    return tuple(int(n) for n in m.groups()) if m else None


def is_newer(latest: str, current: str = __version__) -> bool:
    """Whether latest is a later version than current. False for anything that is not
    a plain X.Y.Z number: the answer comes from the network."""
    a, b = _numbers(latest), _numbers(current)
    return a is not None and b is not None and a > b


def latest_version(timeout: float = 10) -> str | None:
    """The latest released version as "X.Y.Z", or None if GitHub can't be asked."""
    req = urllib.request.Request(LATEST_API, headers={
        "Accept": "application/vnd.github+json", "User-Agent": f"kai/{__version__}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            tag = json.loads(r.read(200_000)).get("tag_name", "")
    except Exception as e:  # offline, rate limited, an answer that isn't JSON
        log.info("Could not check for a new version: %s", type(e).__name__)
        return None
    numbers = _numbers(tag) if isinstance(tag, str) else None
    return ".".join(map(str, numbers)) if numbers else None


class UpdateCheck(QObject):
    found = Signal(str)  # a newer version; emitted from a worker thread, Qt queues it

    def start(self) -> None:
        threading.Thread(target=self._run, name="kai-updates", daemon=True).start()

    def _run(self) -> None:
        latest = latest_version()
        if latest and is_newer(latest):
            log.info("kai %s is available (this is %s)", latest, __version__)
            self.found.emit(latest)

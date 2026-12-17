"""The stop key: pressing Esc twice quickly stops what kai is doing on the computer.

kai listens for the key system-wide only while it is acting (from a tool call until a
while after the last one), so no keyboard listener runs the rest of the time. The key
still reaches the app in front. Esc presses kai itself sends are ignored.
"""

from __future__ import annotations

import logging
import time

from PySide6.QtCore import QObject, QTimer, Signal

log = logging.getLogger(__name__)

DOUBLE_PRESS_S = 0.6  # two presses this close together count as the stop key
ARMED_MS = 30_000  # keep listening this long after kai's last action
_ignore_until = 0.0


def ignore_own_press(seconds: float = 0.7) -> None:
    """Call before kai presses keys itself."""
    global _ignore_until
    _ignore_until = time.monotonic() + seconds


class StopKey(QObject):
    triggered = Signal()  # emitted from the listener thread; Qt queues it to the UI

    def __init__(self) -> None:
        super().__init__()
        self._listener = None
        self._last = 0.0
        self._disarm = QTimer(self, singleShot=True, interval=ARMED_MS)
        self._disarm.timeout.connect(self.stop)

    def arm(self, *_tool) -> None:
        """kai is acting: listen for the key from now until a while after. A slot for the
        agent's tool_used signal, which Qt delivers on the UI thread."""
        self._disarm.start()
        if self._listener is not None:
            return
        try:
            from pynput import keyboard

            self._listener = keyboard.Listener(on_press=self._on_press)
            self._listener.daemon = True
            self._listener.start()
        except Exception as e:  # e.g. Wayland without X access
            self._listener = None
            log.warning("Stop key unavailable: %s", e)

    def _on_press(self, key) -> None:
        from pynput import keyboard

        if key != keyboard.Key.esc:
            self._last = 0.0
            return
        now = time.monotonic()
        if now < _ignore_until:
            return
        if now - self._last <= DOUBLE_PRESS_S:
            self._last = 0.0
            log.info("Stop key pressed")
            self.triggered.emit()
        else:
            self._last = now

    def stop(self) -> None:
        self._disarm.stop()
        if self._listener is not None:
            try:
                self._listener.stop()
            except Exception:  # it never got going (e.g. no X display)
                pass
            self._listener = None

"""Asks the user to approve a sensitive action, showing exactly what will run."""

from __future__ import annotations

import re

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout

from kai.ui.theme import MUTED


class ConfirmDialog(QDialog):
    def __init__(self, title: str, detail: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("kai needs your permission")
        self.setMinimumWidth(440)
        self.setWindowFlag(Qt.WindowStaysOnTopHint)

        heading = QLabel("kai wants to do this", objectName="title")
        # The model writes this text: never let it render as rich text (fake buttons, links).
        reason = QLabel(title, wordWrap=True)
        reason.setTextFormat(Qt.PlainText)

        command = QPlainTextEdit(detail, readOnly=True)
        command.setStyleSheet('font-family: "JetBrains Mono", "Cascadia Mono", Consolas, monospace;')
        lines = detail.count("\n") + 1
        shown = _shown_lines(detail)
        command.setFixedHeight(min(220, 28 + 20 * shown))

        warning = _hidden_part_warning(detail, lines)
        hint = QLabel("Only allow it if you understand and trust it.", objectName="muted")
        hint.setStyleSheet(f"color: {MUTED}; font-size: 12px;")

        deny = QPushButton("Deny")
        deny.clicked.connect(self.reject)
        allow = QPushButton("Allow", objectName="primary")
        allow.clicked.connect(self.accept)
        deny.setDefault(True)  # Enter never approves by accident

        buttons = QHBoxLayout()
        buttons.addWidget(hint)
        buttons.addStretch()
        buttons.addWidget(deny)
        buttons.addWidget(allow)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(14)
        layout.addWidget(heading)
        layout.addWidget(reason)
        layout.addWidget(command)
        if warning:
            note = QLabel(warning, wordWrap=True)
            note.setTextFormat(Qt.PlainText)
            note.setStyleSheet("color: #e8a33d; font-size: 12px;")
            layout.addWidget(note)
        layout.addLayout(buttons)


WRAP = 50  # characters a line of the box holds before it wraps (about)


def _shown_lines(detail: str) -> int:
    """Lines the box shows once long ones wrap."""
    return sum(max(1, -(-len(line) // WRAP)) for line in detail.split("\n"))


def _hidden_part_warning(detail: str, lines: int) -> str | None:
    """A note when part of the text may not be in view: more than the box shows, or long
    runs of blank space that can push a second command out of sight."""
    if _shown_lines(detail) > 9 or re.search(r"\n\s*\n\s*\n|[ \t]{40,}", detail):
        return (f"This is {lines} lines and {len(detail)} characters long, with parts that "
                "may be out of view: scroll through all of it before allowing.")
    return None

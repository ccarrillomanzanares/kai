"""Notices when kai is about to send somewhere else a text it read in a private place.

A page that fools the model could make it read a site where the user is signed in (or
a window, or a command's output) and then open a web address, or fill a form on
another site, carrying what it read. kai remembers what those places returned during
this run, in memory only, and asks before a web address or a text typed into another
site that repeats a stretch of it.

A safety net, not a guarantee: a text that is encoded or reworded first is not seen,
nor one read from a screenshot, and short texts (a six-digit code) pass.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from urllib.parse import unquote_plus, urlsplit

MIN_SHARED = 20  # characters in a row, once spaces and case are evened out
SEED = 10  # the index holds one piece this long every SEED characters of what was read
MAX_CHARS = 400_000  # what is remembered; the oldest goes first
SNIPPET = 80
# A single word counts when it looks like a key or a password: long, letters and digits.
_WORD = re.compile(r"[a-z0-9_\-]{10,}")

_lock = threading.Lock()


@dataclass
class _Read:
    place: str  # for the user: "mail.example.com", "a window", "a command's output"
    site: str  # the website it came from, "" for anything on this computer
    text: str
    words: set[str] = field(default_factory=set)


_reads: list[_Read] = []
_index: dict[str, list[tuple[_Read, int]]] | None = None  # built when first needed


def _even(text: str) -> str:
    return " ".join(text.lower().split())


def _keylike(text: str) -> set[str]:
    return {w for w in _WORD.findall(text)
            if sum(c.isdigit() for c in w) >= 2 and sum(c.isalpha() for c in w) >= 2}


def _plain(result) -> str:
    """A tool result as the text in it: the strings of its lists and dictionaries."""
    if isinstance(result, str):
        return result
    if isinstance(result, dict):
        return "\n".join(_plain(v) for v in result.values())
    if isinstance(result, (list, tuple)):
        return "\n".join(_plain(v) for v in result)
    return "" if result is None or isinstance(result, bool) else str(result)


def remember(place: str, text, site: str = "") -> None:
    """Keep what a private place returned, to recognise it if kai sends it elsewhere."""
    global _index
    text = _even(_plain(text))
    if len(text) < SEED:
        return
    text = text[-MAX_CHARS:]
    with _lock:
        _reads.append(_Read(place, site, text, _keylike(text)))
        total = sum(len(r.text) for r in _reads)
        while total > MAX_CHARS and len(_reads) > 1:
            total -= len(_reads.pop(0).text)
        _index = None


def forget() -> None:
    global _index
    with _lock:
        _reads.clear()
        _index = None


def _seeds() -> dict[str, list[tuple[_Read, int]]]:
    global _index
    if _index is None:
        _index = {}
        for read in _reads:
            for at in range(0, len(read.text) - SEED + 1, SEED):
                _index.setdefault(read.text[at:at + SEED], []).append((read, at))
    return _index


def carried(text: str, to_site: str = "") -> tuple[str, str] | None:
    """Whether text repeats something read in a private place other than to_site.
    Returns (the place, the stretch that repeats) or None."""
    text = _even(text)
    with _lock:
        seeds = _seeds()
        for i in range(len(text) - SEED + 1):
            for read, at in seeds.get(text[i:i + SEED], ()):
                if read.site and read.site == to_site:
                    continue  # back to where it came from
                # Grow the piece both ways to the whole stretch the two share.
                a, b = i, at
                while a > 0 and b > 0 and text[a - 1] == read.text[b - 1]:
                    a, b = a - 1, b - 1
                end, stop = i + SEED, at + SEED
                while end < len(text) and stop < len(read.text) and text[end] == read.text[stop]:
                    end, stop = end + 1, stop + 1
                if end - a >= MIN_SHARED:
                    return read.place, text[a:end][:SNIPPET]
        for word in _keylike(text):
            for read in _reads:
                if word in read.words and not (read.site and read.site == to_site):
                    return read.place, word[:SNIPPET]
    return None


def url_payload(url: str) -> str:
    """A web address as the text it carries: the server's name can hold one too."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    return unquote_plus(" ".join(
        p for p in (parts.netloc, parts.path, parts.query, parts.fragment) if p))

"""Open applications, files and folders with the platform's own launcher."""

from __future__ import annotations

import difflib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

START_APPS_TTL = 300  # seconds to cache the Windows Start menu app list
_start_apps: tuple[float, dict[str, str]] = (0.0, {})


def _detached(cmd: list[str]) -> None:
    kwargs = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(cmd, **kwargs)


# File types that run code when opened: opening one is running a program, so it is
# confirmed like a command (see tools.needs_confirmation).
_RUNNABLE = {
    ".exe", ".com", ".bat", ".cmd", ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse", ".wsf",
    ".wsh", ".hta", ".msi", ".msp", ".msc", ".cpl", ".scr", ".pif", ".lnk", ".url", ".jar",
    ".reg", ".appref-ms", ".application", ".library-ms", ".settingcontent-ms", ".appx",
    ".msix", ".appinstaller", ".sh", ".bash", ".zsh", ".run", ".bin", ".desktop",
    ".appimage", ".py", ".pyw", ".pl", ".rb", ".command", ".app", ".deb", ".rpm",
    ".chm", ".jnlp", ".xll", ".diagcab", ".iso", ".img", ".vhd", ".vhdx",
    ".wsc", ".sct", ".inf", ".msu", ".vsix", ".xbap", ".gadget", ".ps1xml", ".psd1", ".psc1",
    ".wsb", ".dmg", ".pkg", ".snap", ".flatpakref",
    # These make Windows reach a network location, like a UNC path.
    ".search-ms", ".searchconnector-ms", ".scf", ".rdp", ".website", ".theme", ".themepack",
    ".deskthemepack",
}
# Downloaded files of these types open without asking: pictures, sound, video and plain
# text, which the programs that open them only show or play.
_PLAIN = {
    ".txt", ".md", ".log", ".pdf", ".epub", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp",
    ".tif", ".tiff", ".heic", ".avif", ".mp3", ".wav", ".flac", ".ogg", ".opus", ".m4a",
    ".mp4", ".m4v", ".mkv", ".mov", ".avi", ".webm",
}
ORIGIN_XATTR = "user.xdg.origin.url"  # what browsers on Linux set on a download
_downloaded: set[Path] = set()  # files kai's browser saved in this run


def is_network_path(path: str) -> bool:
    """Network (UNC) paths, like //server/share: opening one makes Windows sign in to that
    server with the user's credentials, which leaks a password hash to whoever runs it."""
    p = os.path.expandvars(os.path.expanduser(path or "")).strip()
    return p.startswith(("\\\\", "//"))


def resolve(path: str | None) -> Path:
    """A local path, with ~ and environment variables expanded."""
    if is_network_path(path or ""):
        raise PermissionError("kai doesn't open network paths (//server/share).")
    return Path(os.path.expandvars(os.path.expanduser(path or "~"))).resolve()


def is_runnable(path: str) -> bool:
    """Whether opening this path would run a program or script."""
    try:
        target = resolve(path)
    except (PermissionError, OSError, ValueError):
        return True
    if target.is_dir():
        return target.suffix.lower() == ".app"  # macOS app bundles are folders
    suffixes = {s.lower() for s in target.suffixes[-1:]}
    if sys.platform == "win32":
        pathext = os.environ.get("PATHEXT", "").lower().split(";")
        if suffixes & {e for e in pathext if e}:
            return True
    elif target.is_file() and os.access(target, os.X_OK) and _is_program(target):
        return True  # not just the execute bit: exFAT and NTFS drives set it on everything
    return bool(suffixes & _RUNNABLE)


def _is_program(path: Path) -> bool:
    """A binary or a script with a #! line."""
    try:
        with open(path, "rb") as f:
            head = f.read(4)
    except OSError:
        return True
    return head.startswith((b"\x7fELF", b"#!"))


def mark_downloaded(path: Path, url: str = "") -> None:
    """Mark a file kai's browser saved as come from the Internet, the way browsers do:
    Windows then warns before running it, and kai asks before opening it."""
    try:
        _downloaded.add(path.resolve())
    except OSError:
        pass
    url = url if url.lower().startswith(("http://", "https://")) else ""
    url = "".join(c for c in url if c.isprintable())[:2000]
    try:
        if sys.platform == "win32":
            # The "Zone.Identifier" stream of the file; zone 3 is the Internet.
            with open(f"{path}:Zone.Identifier", "w", encoding="utf-8", newline="\r\n") as f:
                f.write("[ZoneTransfer]\nZoneId=3\n" + (f"HostUrl={url}\n" if url else ""))
        elif hasattr(os, "setxattr"):
            os.setxattr(path, ORIGIN_XATTR, (url or "about:internet").encode())
    except OSError:
        pass  # a drive that can't hold the mark (FAT, some network drives)


def _has_internet_mark(target: Path) -> bool:
    try:
        if sys.platform == "win32":
            with open(f"{target}:Zone.Identifier", encoding="utf-8", errors="replace") as f:
                zone = [line.partition("=")[2].strip() for line in f.read(4000).splitlines()
                        if line.lower().startswith("zoneid=")]
            return bool(zone) and zone[0] in ("3", "4")
        if hasattr(os, "getxattr"):
            return bool(os.getxattr(target, ORIGIN_XATTR))
    except OSError:
        pass  # no mark
    return False


def is_download(path: str) -> bool:
    """Whether opening this file means opening something from the Internet that could do
    more than show itself: a file kai's browser saved in this run or any browser marked
    as downloaded, unless it is a picture, sound, video or plain text."""
    try:
        target = resolve(path)
    except (PermissionError, OSError, ValueError):
        return False  # open_path refuses it
    if not target.is_file() or target.suffix.lower() in _PLAIN:
        return False
    return target in _downloaded or _has_internet_mark(target)


def open_path(path: str) -> str:
    target = resolve(path)
    if not target.exists():
        raise FileNotFoundError(f"Not found: {target}")
    if sys.platform == "win32":
        os.startfile(target)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        _detached(["open", str(target)])
    else:
        _detached(["xdg-open", str(target)])
    return f"Opened {target}"


def _linux_desktop_entry(name: str) -> str | None:
    """Find a .desktop file whose file name or Name= matches."""
    dirs = [Path.home() / ".local/share/applications", Path("/usr/share/applications"),
            Path("/var/lib/flatpak/exports/share/applications"),
            Path.home() / ".local/share/flatpak/exports/share/applications"]
    wanted = name.lower()
    for d in dirs:
        for f in d.glob("*.desktop") if d.is_dir() else []:
            if wanted in f.stem.lower():
                return f.stem
            try:
                for line in f.read_text(errors="ignore").splitlines():
                    if line.startswith("Name=") and wanted in line[5:].lower():
                        return f.stem
            except OSError:
                continue
    return None


def match_app(name: str, apps: dict[str, str], fuzzy: bool = True) -> str | None:
    """Pick the best app for a spoken name: exact, then prefix, then substring, then fuzzy."""
    wanted = name.lower().strip()
    names = {n.lower(): n for n in apps}
    if wanted in names:
        return names[wanted]
    for test in (str.startswith, lambda n, w: w in n):
        hits = sorted((n for n in names if test(n, wanted)), key=len)
        if hits:
            return names[hits[0]]
    if not fuzzy:
        return None
    close = difflib.get_close_matches(wanted, names, n=1, cutoff=0.75)
    return names[close[0]] if close else None


def _windows_start_apps() -> dict[str, str]:
    """Name -> AppID of every app in the Start menu, desktop and Microsoft Store alike."""
    global _start_apps
    fetched, apps = _start_apps
    if apps and time.monotonic() - fetched < START_APPS_TTL:
        return apps
    script = ("[Console]::OutputEncoding = [Text.Encoding]::UTF8; "
              "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress")
    out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                         capture_output=True, text=True, encoding="utf-8", errors="replace",
                         timeout=20, creationflags=subprocess.CREATE_NO_WINDOW).stdout
    items = json.loads(out or "[]")
    if isinstance(items, dict):  # a single app is not wrapped in a list
        items = [items]
    apps = {i["Name"]: i["AppID"] for i in items if i.get("Name") and i.get("AppID")}
    _start_apps = (time.monotonic(), apps)
    return apps


def _open_windows_app(name: str) -> str:
    try:
        apps = _windows_start_apps()
    except (OSError, ValueError, subprocess.SubprocessError):
        apps = {}
    # Only a name that contains what was said: a near spelling ("OpenCloud") would
    # launch a different program ("OpenCode"). Those come back as suggestions.
    if match := match_app(name, apps, fuzzy=False):
        # shell:AppsFolder launches both classic and Microsoft Store apps by AppID.
        _detached(["explorer.exe", f"shell:AppsFolder\\{apps[match]}"])
        return f"Launched {match}"
    if shutil.which(name) and not any(c in name for c in "\\/:"):
        # Not in the Start menu but on PATH (notepad, calc, …). Never a path: that
        # would run any file, unconfirmed (open_path asks first for programs).
        subprocess.run(["cmd", "/c", "start", "", name], check=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)
        return f"Launched {name}"
    similar = difflib.get_close_matches(name, list(apps), n=5, cutoff=0.4)
    hint = (f" Similar apps: {', '.join(similar)}. If one is what the user said (another "
            "spelling or language), open it by that exact name; if unsure, ask the user."
            if similar else "")
    raise FileNotFoundError(f"No application found for '{name}'.{hint}")


def open_app(name: str) -> str:
    if sys.platform == "win32":
        return _open_windows_app(name)
    elif sys.platform == "darwin":
        subprocess.run(["open", "-a", name], check=True, capture_output=True)
    else:
        if entry := _linux_desktop_entry(name):
            _detached(["gtk-launch", entry])
        elif "/" not in name and (exe := shutil.which(name.lower())):
            _detached([exe])
        else:
            raise FileNotFoundError(f"No application found for '{name}'")
    return f"Launched {name}"

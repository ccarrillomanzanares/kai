import pytest

from kai import config, tools
from kai.tools import system


def test_declarations_cover_all_tools():
    names = {d.name for d in tools.declarations()[0].function_declarations}
    assert names == set(tools.TOOLS)


def test_call_unknown_tool():
    assert "error" in tools.call("nope", {})


def test_call_wraps_errors():
    assert "error" in tools.call("open_url", {"url": "file:///etc/passwd"})


def test_get_datetime():
    assert "iso" in tools.call("get_datetime", None)["result"]


def test_get_system_info():
    info = system.get_system_info()
    assert info["cpu_count"] >= 1
    assert 0 <= info["memory_percent"] <= 100


@pytest.mark.parametrize(
    "key, ok",
    [("", False), ("short", False), ("A" * 39, True), ("has a space " + "A" * 30, False)],
)
def test_looks_like_api_key(key, ok):
    assert config.looks_like_api_key(key) is ok


def test_open_diagnostics_is_a_ui_action():
    assert tools.is_ui_action("open_diagnostics")
    assert not tools.is_ui_action("open_url")
    assert "Send" in tools.call("open_diagnostics", {})["result"]


def test_list_directory_and_search(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "Report-2026.pdf").write_text("x")
    listing = tools.call("list_directory", {"path": str(tmp_path)})["result"]
    assert [e["name"] for e in listing["entries"]] == ["sub", "Report-2026.pdf"]
    found = tools.call("search_files", {"pattern": "report", "folder": str(tmp_path)})["result"]
    assert found["complete"] and found["matches"][0].endswith("Report-2026.pdf")
    found = tools.call("search_files", {"pattern": "*.pdf", "folder": str(tmp_path)})["result"]
    assert len(found["matches"]) == 1


def test_sensitive_tools_need_confirmation():
    asked = []
    approve = lambda title, detail: asked.append((title, detail)) or True  # noqa: E731
    out = tools.call("run_command", {"command": "echo kai", "reason": "Test"}, approve)
    assert asked == [("Test", "echo kai")]
    assert out["result"]["exit_code"] == 0 and "kai" in out["result"]["stdout"]

    assert tools.call("run_command", {"command": "echo kai", "reason": "x"}, lambda *_: False) == {
        "error": "The user declined this action."
    }
    assert "error" in tools.call("run_command", {"command": "echo kai", "reason": "x"})


def test_list_processes():
    procs = tools.call("list_processes", {"sort_by": "cpu", "limit": 3})["result"]
    assert 1 <= len(procs) <= 3 and {"pid", "name", "memory_mb", "cpu_percent"} <= procs[0].keys()


@pytest.mark.parametrize(
    "spoken, expected",
    [
        ("spotify", "Spotify"),  # exact, case-insensitive
        ("whats", "WhatsApp"),  # prefix
        ("word", "Microsoft Word"),  # substring
        ("calculator", "Calculadora"),  # fuzzy, localized name
        ("photoshop", None),
    ],
)
def test_match_app(spoken, expected):
    from kai.tools.apps import match_app

    start_menu = {n: f"id.{n}" for n in
                  ["Spotify", "WhatsApp", "Microsoft Word", "Calculadora", "Bloc de notas"]}
    assert match_app(spoken, start_menu) == expected


def test_open_app_does_not_launch_a_near_spelling(monkeypatch):
    from kai.tools import apps

    launched = []
    monkeypatch.setattr(apps, "_start_apps", (1e18, {"OpenCode": "id.opencode"}))
    monkeypatch.setattr(apps, "_detached", launched.append)
    monkeypatch.setattr(apps.shutil, "which", lambda name: None)
    with pytest.raises(FileNotFoundError, match="OpenCode"):
        apps._open_windows_app("OpenCloud")
    assert launched == []


def test_open_windows_app_uses_start_menu_app_id(monkeypatch):
    import json
    import subprocess

    from kai.tools import apps

    start_apps = [{"Name": "WhatsApp", "AppID": "5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App"},
                  {"Name": "Calculadora", "AppID": "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"}]
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(
        a, 0, stdout=json.dumps(start_apps)))
    launched = []
    monkeypatch.setattr(apps, "_detached", launched.append)
    monkeypatch.setattr(apps, "_start_apps", (0.0, {}))

    assert apps._open_windows_app("whatsapp") == "Launched WhatsApp"
    assert launched == [["explorer.exe", "shell:AppsFolder\\5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App"]]
    with pytest.raises(FileNotFoundError, match="Similar apps: Calculadora"):
        apps._open_windows_app("calculadoro pro max")


@pytest.mark.parametrize(
    "command, destructive",
    [
        ("Get-Process | Sort-Object CPU -Descending | Format-Table", False),
        ("python3 --version", False),
        ("dir 2>&1", False),
        ("rm -rf kai-diag", True),
        ("Remove-Item -Recurse C:\\temp", True),
        ("format D: /q", True),
        ("shutdown /s /t 0", True),
        ("echo hi > notes.txt", True),
        ("winget uninstall Spotify", True),
        ('Stop-Process -Name "msedge" -Force', True),
        ("taskkill /IM soffice.exe /F", True),
        ("Get-Process msedge", False),
    ],
)
def test_is_destructive(command, destructive):
    assert tools.is_destructive(command) is destructive


def test_permission_levels():
    P, T = tools.Permission, tools.TOOLS
    need = tools.needs_confirmation
    cmd = {"command": "python3 --version"}
    rm = {"command": "rm -rf ~/x"}
    note = {"text": "hola", "window": "Bloc de notas"}
    term = {"text": "ls", "window": "Windows PowerShell"}

    assert not any(need(T["get_system_info"], {}, lvl) for lvl in P)
    # strict: everything that isn't read-only
    assert need(T["open_app"], {"name": "x"}, P.STRICT) and need(T["type_text"], note, P.STRICT)
    # balanced: commands and terminals, not typing in normal apps
    assert need(T["run_command"], cmd, P.BALANCED)
    assert not need(T["type_text"], note, P.BALANCED) and need(T["type_text"], term, P.BALANCED)
    assert not need(T["open_app"], {"name": "x"}, P.BALANCED)
    # trusted: only destructive commands
    assert not need(T["run_command"], cmd, P.TRUSTED) and need(T["run_command"], rm, P.TRUSTED)
    assert not need(T["kill_process"], {"pid": 1}, P.TRUSTED)


def test_os_name_tells_windows_11_from_10(monkeypatch):
    monkeypatch.setattr(system.platform, "system", lambda: "Windows")
    monkeypatch.setattr(system.platform, "release", lambda: "10")
    monkeypatch.setattr(system.platform, "version", lambda: "10.0.26300")
    assert system.os_name() == "Windows 11"
    monkeypatch.setattr(system.platform, "version", lambda: "10.0.19045")
    assert system.os_name() == "Windows 10"


class _Win:
    def __init__(self, title, handle, minimized=False, size=(800, 600)):
        self.title, self._handle, self.isMinimized = title, handle, minimized
        self.isVisible, (self.width, self.height) = True, size

    def getHandle(self):
        return self._handle


def _fake_windows(monkeypatch, wins):
    from kai.tools import desktop

    monkeypatch.setattr(desktop, "_windows", lambda: [w for w in wins if desktop._is_real(w)])
    monkeypatch.setattr(desktop, "_last_used", None)
    return desktop


def test_minimized_windows_are_listed(monkeypatch):
    wins = [_Win("Notes", 1), _Win("Claude Code", 2, minimized=True, size=(160, 28)),
            _Win("helper", 3, size=(10, 10))]
    desktop = _fake_windows(monkeypatch, wins)
    assert desktop.list_windows() == ["Notes", "Claude Code (minimized)"]
    assert desktop._find_window("Claude Code (minimized)") is wins[1]


def test_a_window_that_has_no_title_yet_is_left_out(monkeypatch):
    from types import SimpleNamespace as NS

    from kai.tools import desktop

    wins = [_Win(None, 1), _Win("Notes", 2)]  # X11 hands out None until the title is set
    monkeypatch.setattr(desktop, "_pywinctl", lambda: NS(getAllWindows=lambda: wins))
    monkeypatch.setattr(desktop, "_last_used", None)
    assert desktop.list_windows() == ["Notes"]
    assert desktop._find_window("Notes") is wins[1]
    wins[0].title = "claude"  # a moment later it has one
    assert desktop.list_windows() == ["claude", "Notes"]


def test_window_titles_match_exactly_before_ignoring_case(monkeypatch):
    wins = [_Win("Claude", 1), _Win("claude", 2)]
    desktop = _fake_windows(monkeypatch, wins)
    assert desktop._find_window("claude") is wins[1]
    assert desktop._find_window("Claude") is wins[0]
    assert desktop._find_window("CLAUDE") in wins


def test_renamed_window_is_pointed_out(monkeypatch):
    import pytest

    wins = [_Win("claude", 7), _Win("Notes", 1)]
    desktop = _fake_windows(monkeypatch, wins)
    desktop._find_window("claude")
    wins[0].title = "Windows PowerShell"
    with pytest.raises(LookupError, match="now titled 'Windows PowerShell'"):
        desktop._find_window("claude")


def test_only_a_later_plain_version_counts_as_an_update():
    from kai import updates

    assert updates.is_newer("v0.5.1", "0.5.0") and updates.is_newer("0.10.0", "0.9.9")
    assert not updates.is_newer("0.5.0", "0.5.0") and not updates.is_newer("0.4.9", "0.5.0")
    # The answer comes from the network: anything else is not a version.
    for odd in ("", "latest", "9.9.9; rm -rf ~", "1.2", "v1.2.3-beta", "<b>9.9.9</b>"):
        assert not updates.is_newer(odd, "0.5.0")


def test_the_update_offer_adds_one_menu_entry():
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from kai.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])  # noqa: F841
    window = MainWindow()
    before = len(window._menu.actions())
    window.offer_update("9.9.9")
    window.offer_update("9.9.9")
    texts = [a.text() for a in window._menu.actions()]
    assert texts[0] == "Get kai 9.9.9…" and len(texts) == before + 2  # the entry and a line
    assert "Stop what kai is doing" in texts


def test_esc_twice_quickly_is_the_stop_key(monkeypatch):
    from pynput import keyboard

    from kai import stopkey

    key = stopkey.StopKey()
    fired = []
    key.triggered.connect(lambda: fired.append(1))
    clock = [100.0]
    monkeypatch.setattr(stopkey.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(stopkey, "_ignore_until", 0.0)

    def press(k, after):
        clock[0] += after
        key._on_press(k)

    press(keyboard.Key.esc, 1)
    press(keyboard.Key.esc, 2)  # too far apart: an ordinary Esc, twice
    assert not fired
    press(keyboard.Key.esc, 0.3)
    assert fired == [1]
    press(keyboard.Key.esc, 5)
    press(keyboard.KeyCode.from_char("a"), 0.1)  # another key in between
    press(keyboard.Key.esc, 0.1)
    assert fired == [1]
    stopkey.ignore_own_press()  # kai itself pressing Esc in an app
    press(keyboard.Key.esc, 0.1)
    press(keyboard.Key.esc, 0.1)
    assert fired == [1]


def test_the_app_wires_the_stop_to_the_agent(monkeypatch):
    import os

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from kai import app as kai_app
    from kai.ui.main_window import MainWindow

    qt = QApplication.instance() or QApplication([])  # noqa: F841
    monkeypatch.setattr(kai_app.HeadsetButton, "set_enabled", lambda self, on: None)
    controller = kai_app.Controller(MainWindow())
    halted = []

    class Agent:
        def halt(self):
            halted.append(1)

    controller.agent = Agent()
    controller.window.stop_requested.emit()  # the menu entry
    controller.stopkey.triggered.emit()  # the key
    assert halted == [1, 1]
    controller.stopkey.stop()

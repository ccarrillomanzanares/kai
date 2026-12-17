"""Entry point: wires the window, the onboarding dialog and the live agent."""

from __future__ import annotations

import argparse
import logging
import signal
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QDialog, QSystemTrayIcon

from kai import __version__, config, diag, logs, transcript, updates, voices
from kai.headset import HeadsetButton
from kai.stopkey import StopKey
from kai.tools import browser
from kai.tools import Permission
from kai.ui.aside import Aside
from kai.ui.confirm_dialog import ConfirmDialog
from kai.ui.diag_dialog import DiagDialog
from kai.ui.main_window import MainWindow
from kai.ui.onboarding import OnboardingDialog
from kai.ui.theme import STYLESHEET
from kai.ui.tray import Tray, app_icon
from kai.ui.settings_dialog import SettingsDialog


class Controller:
    def __init__(self, window: MainWindow, record_run: bool = False):
        self.window = window
        self.agent = None
        self._confirm_dialogs: dict[int, ConfirmDialog] = {}  # open ones, by request id
        self.record_run = record_run  # --record: keep recording whatever Settings say
        window.text_submitted.connect(self._send_text)
        window.mic_toggled.connect(self._toggle_mic)
        window.change_key_requested.connect(self.change_key)
        window.diagnostics_requested.connect(self.open_diagnostics)
        window.settings_requested.connect(self.open_settings)
        self.aside = Aside(window)
        self.headset = HeadsetButton()
        self.headset.pressed.connect(lambda: window.mic_btn.toggle())
        self.headset.set_enabled(config.load_settings()["headset_button"])
        self.stopkey = StopKey()
        self.stopkey.triggered.connect(self.stop_actions)
        window.stop_requested.connect(self.stop_actions)

    def start_agent(self) -> None:
        from kai.live import LiveAgent

        key = config.get_api_key()
        if not key:
            return
        self.stop_agent()
        settings = config.load_settings()
        self.agent = a = LiveAgent(
            key,
            microphone=settings["microphone"],
            voice=settings["voice"],
            accent_instruction=voices.accent_instruction(settings["accent"],
                                                         settings["custom_accent"]),
        )
        a.state_changed.connect(self.window.set_state)
        a.state_changed.connect(self.aside.on_state)
        a.level.connect(self.window.set_level)
        a.user_said.connect(lambda t: self.window.append("you", t))
        a.kai_said.connect(lambda t: self.window.append("kai", t))
        a.error.connect(self.window.show_notice)
        a.fatal_error.connect(self._on_fatal)
        a.ui_action.connect(self._on_ui_action)
        a.tool_used.connect(self.stopkey.arm)  # Esc twice stops kai meanwhile
        a.confirm_requested.connect(lambda rid, title, detail: self._on_confirm_requested(a, rid, title, detail))
        a.confirm_closed.connect(self._close_confirmation)
        a.set_mic_enabled(self.window.mic_btn.isChecked())
        a.set_permission_level(Permission(settings["permissions"]))
        a.start()

    def stop_agent(self) -> None:
        agent, self.agent = self.agent, None
        if agent:
            agent.blockSignals(True)
            try:
                agent.stop()
            finally:
                # Its confirmations are cancelled: an Allow there would do nothing.
                for request_id in list(self._confirm_dialogs):
                    self._close_confirmation(request_id)

    def stop_actions(self) -> None:
        """The stop key or menu: kai stops acting until the user speaks or types again."""
        if self.agent:
            self.agent.halt()
            self.window.show_notice("Stopped. Tell kai what to do next.")

    def change_key(self) -> bool:
        dialog = OnboardingDialog(self.window)
        accepted = dialog.exec() == QDialog.Accepted
        dialog.deleteLater()
        if accepted:
            self.start_agent()
        return accepted

    def open_settings(self) -> None:
        before = config.load_settings()
        dialog = SettingsDialog(self.window)
        accepted = dialog.exec() == QDialog.Accepted
        voice_changed = accepted and dialog.voice_changed(before)
        dialog.deleteLater()
        if not accepted:
            return
        after = config.load_settings()
        transcript.set_enabled(after["record_conversation"] or self.record_run)
        self.headset.set_enabled(after["headset_button"])
        logs.set_detailed(after["detailed_logs"])
        if before["record_conversation"] and not after["record_conversation"]:
            transcript.delete()
        changed = sorted(k for k in after if after[k] != before.get(k))
        logging.getLogger("kai").info("Settings changed: %s", ", ".join(changed) or "nothing")
        if not self.agent:
            return
        if voice_changed:
            self.start_agent()  # voice, accent and microphone are fixed per session
        else:
            self.agent.set_permission_level(Permission(after["permissions"]))

    def open_diagnostics(self) -> None:
        dialog = DiagDialog(self.window)
        dialog.exec()
        dialog.deleteLater()  # it holds the report, screenshots included

    def _on_confirm_requested(self, agent, request_id: int, title: str, detail: str) -> None:
        dialog = ConfirmDialog(title, detail, self.window)
        self._confirm_dialogs[request_id] = dialog
        try:
            approved = dialog.exec() == QDialog.Accepted
        finally:
            self._confirm_dialogs.pop(request_id, None)
            dialog.deleteLater()
        agent.resolve_confirmation(request_id, approved)

    def _close_confirmation(self, request_id: int) -> None:
        """The request timed out or was cancelled: close its dialog as declined."""
        if dialog := self._confirm_dialogs.pop(request_id, None):
            dialog.reject()

    def _on_ui_action(self, name: str) -> None:
        if name == "open_diagnostics":
            # Defer so the tool response goes out before the modal dialog opens.
            QTimer.singleShot(0, self.open_diagnostics)

    def _on_fatal(self, message: str) -> None:
        self.stop_agent()
        self.window.set_state("offline")
        self.window.show_notice(message)
        self.change_key()

    def _send_text(self, text: str) -> None:
        if not (self.agent and self.agent.send_text(text)):
            self.window.show_notice("Not connected: that message wasn't sent. "
                                    "Send it again once kai is listening.")

    def _toggle_mic(self, on: bool) -> None:
        if self.agent:
            self.agent.set_mic_enabled(on)


def send_diagnostics(include_conversation: bool) -> int:
    try:
        report_id = diag.upload(diag.collect(include_conversation, stored=True))
    except RuntimeError as e:
        print(e, file=sys.stderr)
        return 1
    print(f"Diagnostics sent. Reference: {report_id}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="kai", description="Voice assistant for your computer.")
    parser.add_argument("--version", action="version", version=f"kai {__version__}")
    parser.add_argument("--debug", action="store_true", help="detailed logs for this run")
    parser.add_argument("--send-diagnostics", action="store_true",
                        help="upload logs and system info (no conversation, no API key) and exit")
    parser.add_argument("--record", action="store_true",
                        help="record this run's conversation for diagnostics (stays on this "
                             "computer until you send it)")
    parser.add_argument("--include-conversation", action="store_true",
                        help="with --send-diagnostics: also send the recorded conversation")
    parser.add_argument("--self-test", action="store_true", help=argparse.SUPPRESS)
    opts, qt_args = parser.parse_known_args()

    settings = config.load_settings()
    logs.setup(detailed=opts.debug or settings["detailed_logs"])
    if opts.self_test:
        from kai import selftest

        return selftest.run()
    if opts.send_diagnostics:
        return send_diagnostics(opts.include_conversation)
    if opts.include_conversation and not opts.record:
        print("--include-conversation is for --send-diagnostics. Recording this run's "
              "conversation, as with --record.", file=sys.stderr)
        opts.record = True
    if opts.record:
        logging.getLogger("kai").info("Recording the conversation for this run (--record)")
    transcript.set_enabled(settings["record_conversation"] or opts.record)
    logs.route_qt_messages()
    # Let Ctrl+C in the terminal quit cleanly: Python only sees signals between Qt events.
    signal.signal(signal.SIGINT, lambda *_: QApplication.quit())

    app = QApplication(sys.argv[:1] + qt_args)
    app.setApplicationName("kai")
    app.setApplicationVersion(__version__)
    app.setStyleSheet(STYLESHEET)
    app.setWindowIcon(app_icon())
    app.setQuitOnLastWindowClosed(False)  # dialogs closing must not quit; use "Quit kai"

    heartbeat = QTimer(interval=250)  # wakes Python up so it can handle Ctrl+C
    heartbeat.timeout.connect(lambda: None)
    heartbeat.start()

    window = MainWindow()
    controller = Controller(window, record_run=opts.record)
    window.quit_requested.connect(app.quit)
    app.aboutToQuit.connect(controller.stop_agent)
    app.aboutToQuit.connect(controller.headset.stop)
    app.aboutToQuit.connect(controller.stopkey.stop)
    app.aboutToQuit.connect(browser.shutdown)  # close kai's browser window too
    if QSystemTrayIcon.isSystemTrayAvailable():
        tray = Tray(window)
        tray.show()
    window.show()
    controller.aside.exclude_from_capture()

    if settings["check_updates"]:
        update_check = updates.UpdateCheck()
        update_check.found.connect(window.offer_update)  # queued to the UI thread
        update_check.start()

    if config.get_api_key():
        controller.start_agent()
    elif not controller.change_key():
        return 0
    return app.exec()

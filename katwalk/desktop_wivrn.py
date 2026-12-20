"""Optional WiVRn dashboard shortcut and headset status for Live."""

import os
import shutil
import subprocess
from enum import Enum
from pathlib import Path

from PySide6.QtCore import QProcess, QStandardPaths, Qt, QTimer, Signal
from PySide6.QtWidgets import QHBoxLayout, QPushButton, QWidget

from .desktop_ui import set_tone, text_label

try:
    from PySide6.QtDBus import QDBusConnection, QDBusMessage, QDBusPendingCallWatcher, QDBusVariant
except ImportError:
    QDBusConnection = None


SERVICE = "io.github.wivrn.Server"
APP_ID = "io.github.wivrn.wivrn"


class LaunchStatus(Enum):
    """Setup receives a status when there is no launch command to display."""

    CHECKING = "Checking WiVRn…"
    STOPPED = "WiVRn isn’t running."
    STOPPED_WITH_SHORTCUT = "WiVRn isn’t running. Open it from Live."
    UNAVAILABLE = "Couldn’t read WiVRn’s launch options."


def dashboard_command():
    native = shutil.which("wivrn-dashboard")
    if native:
        return [native]
    flatpak = shutil.which("flatpak")
    if flatpak:
        data = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericDataLocation)
        for root in (Path(data) / "flatpak", Path("/var/lib/flatpak")):
            if (root / "app" / APP_ID / "current" / "active").is_dir():
                return [flatpak, "run", APP_ID]
    return []


def flatpak_dashboard_pid(rows, wrapper_pid, proc=Path("/proc")):
    """Resolve the window owner for just the Flatpak instance we started."""
    for row in rows.splitlines():
        fields = row.split()
        if (len(fields) == 3 and fields[0] == str(wrapper_pid) and fields[2] == APP_ID
                and fields[1].isdecimal() and int(fields[1]) > 0):
            # Flatpak may report the sandbox's bwrap init as child-pid.
            # Stay within this instance and never activate the VR server.
            child = fields[1]
            try:
                name = (proc / child / "comm").read_text().strip()
                if name == "wivrn-dashboard":
                    return int(child)
                if name == "bwrap":
                    children = (proc / child / "task" / child / "children").read_text()
                    for pid in children.split():
                        if pid.isdecimal() and (proc / pid / "comm").read_text().strip() == "wivrn-dashboard":
                            return int(pid)
            except OSError:
                return None
    return None


class WiVRn(QWidget):
    environment = Signal(object)
    headset_checked = Signal()

    def __init__(self):
        super().__init__()
        self.opted_in = False
        self.headset_state = "checking"
        self.dashboard = None
        self.focus_request = QProcess(self)
        self.resolving_pid = None
        self.focus_request.finished.connect(self._focus_finished)
        self.focus_request.errorOccurred.connect(self._focus_failed)
        self.pending = None
        self.command = []
        self.status = text_label(wrap=True, tone="muted")
        self.status.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.open_button = QPushButton("Open WiVRn")
        self.open_button.clicked.connect(self.open_dashboard)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        row.addWidget(self.status, 1)
        row.addWidget(self.open_button)
        self.feedback = QTimer(self, singleShot=True, interval=5000)
        self.launch_failed = False
        self.feedback.timeout.connect(self._feedback_expired)
        self.hide()

    def _feedback_expired(self):
        if self.isVisible():
            self.check()

    def set_opted_in(self, enabled):
        self.opted_in = enabled
        if not enabled:
            self.headset_state = "checking"
            self.feedback.stop()
            self.hide()
            self.command = []
            if self.pending is not None:
                self.pending.deleteLater()
                self.pending = None

    def sizeHint(self):
        size = super().sizeHint()
        width = self.status.fontMetrics().horizontalAdvance(self.status.text()) + 6
        if not self.open_button.isHidden():
            width += self.open_button.sizeHint().width() + self.layout().spacing()
        size.setWidth(width)
        return size

    def open_dashboard(self):
        if not self.opted_in:
            return
        if self.dashboard is not None and self.dashboard.poll() is None:
            self._focus_dashboard()
            return
        self.command = dashboard_command()
        self.dashboard = None
        try:
            if self.command:
                self.dashboard = subprocess.Popen(
                    self.command, start_new_session=True, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
        except OSError:
            pass
        started = self.dashboard is not None
        self.launch_failed = not started
        self.open_button.setEnabled(not started)
        if started:
            self._message("Opening WiVRn…")
        else:
            self._message("Could not open WiVRn. Try the app menu.", "error")
        self.feedback.start()

    def _focus_dashboard(self):
        if self.focus_request.state() != QProcess.ProcessState.NotRunning:
            return
        if len(self.dashboard.args) > 1:
            self.resolving_pid = self.dashboard.pid
            self.focus_request.start(self.dashboard.args[0], [
                "ps", "--columns=pid,child-pid,application",
            ])
        else:
            self._activate(self.dashboard.pid)

    def _activate(self, pid):
        kdotool = shutil.which("kdotool") if os.environ.get("WAYLAND_DISPLAY") else None
        tool = kdotool or shutil.which("xdotool")
        if not pid or not tool:
            self._focus_failed()
            return
        args = ["search", "--all", "--pid", str(pid), "--name", ".+"]
        if kdotool:
            args.extend(["windowstate", "--remove", "minimized"])
        self.focus_request.start(tool, [*args, "windowactivate"])

    def _focus_finished(self, code, status):
        wrapper, self.resolving_pid = self.resolving_pid, None
        if code or status != QProcess.ExitStatus.NormalExit:
            self._focus_failed()
        elif wrapper is not None and self.opted_in:
            rows = bytes(self.focus_request.readAllStandardOutput()).decode(errors="replace")
            if self.dashboard is not None and self.dashboard.pid == wrapper and self.dashboard.poll() is None:
                self._activate(flatpak_dashboard_pid(rows, wrapper))

    def _focus_failed(self):
        self.resolving_pid = None
        if self.opted_in:
            self.launch_failed = True
            self._message("WiVRn is open. Use the window switcher or tray.", "notice")
            self.feedback.start()

    def check(self, setup=False, *, fresh=False):
        if not self.opted_in:
            return
        if fresh:
            self.headset_state = "checking"
        if self.dashboard is not None and self.dashboard.poll() is not None:
            self.dashboard = None
        if self.pending is not None and self.pending_setup == setup and not fresh:
            return
        if self.pending is not None:
            self.pending.deleteLater()
            self.pending = None
        self.pending_setup = setup
        self.command = dashboard_command()
        bus = QDBusConnection.sessionBus() if QDBusConnection else None
        if not bus or not bus.isConnected():
            if setup:
                self.environment.emit(LaunchStatus.UNAVAILABLE)
            else:
                self.display(None)
            return
        request = QDBusMessage.createMethodCall(
            SERVICE, "/io/github/wivrn/Server", "org.freedesktop.DBus.Properties", "Get"
        )
        request.setArguments([SERVICE, "SteamCommand" if setup else "HeadsetConnected"])
        # A status check must never activate the server or change the VR runtime.
        request.setAutoStartService(False)
        self.pending = QDBusPendingCallWatcher(bus.asyncCall(request, 1500), self)
        self.pending.finished.connect(self._checked)

    def _checked(self, call):
        if call is not self.pending or not self.opted_in:
            return
        self.pending = None
        reply = call.reply()
        call.deleteLater()
        values = reply.arguments()
        error = reply.errorName()
        stopped = error in ("org.freedesktop.DBus.Error.NameHasNoOwner",
                            "org.freedesktop.DBus.Error.ServiceUnknown")
        value = values[0] if values and not error else None
        if isinstance(value, QDBusVariant):
            value = value.variant()
        if self.pending_setup:
            if stopped:
                self.environment.emit(LaunchStatus.STOPPED_WITH_SHORTCUT if self.command else LaunchStatus.STOPPED)
            else:
                self.environment.emit(value if isinstance(value, str) else LaunchStatus.UNAVAILABLE)
            return
        if stopped:
            self.display("stopped")
        elif isinstance(value, bool):
            self.display("connected" if value else "waiting")
        else:
            self.display(None)

    def display(self, state):
        # Dashboard launch feedback may temporarily cover the Live label.
        # Calibration still needs the actual result, including failed reads.
        self.headset_state = state
        self.headset_checked.emit()
        running = state in ("connected", "waiting")
        if self.feedback.isActive():
            if not running or self.launch_failed:
                return
            self.feedback.stop()
        self.setVisible(bool(self.command) or running)
        self.open_button.setVisible(bool(self.command))
        self.open_button.setEnabled(True)
        if state == "connected":
            self._message("Headset connected" if self.command else "WiVRn headset connected", "good")
        elif state == "waiting":
            self._message("Connect in WiVRn on your headset")
        elif state == "stopped":
            self._message("WiVRn server stopped")
        else:
            self._message("WiVRn status unavailable")

    def _message(self, message, tone="muted"):
        self.status.setText(message)
        set_tone(self.status, tone)

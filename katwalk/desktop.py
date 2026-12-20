"""Desktop entry point for Katwalk sessions."""

from __future__ import annotations

import os
import signal
import sqlite3
import stat
import sys
from datetime import datetime
from html import escape
from pathlib import Path
from time import sleep

from PySide6.QtCore import (
    QEvent,
    QLockFile,
    QObject,
    QRunnable,
    QSettings,
    QSignalBlocker,
    QStandardPaths,
    Qt,
    QThreadPool,
    QTimer,
    Signal,
)
from PySide6.QtGui import QAction, QIcon, QKeySequence
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QBoxLayout,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .desktop_ui import (
    Battery,
    STYLE,
    MotionDetails,
    MotionDish,
    clock_text,
    font,
    load_fonts,
    relative_angle,
    set_tone,
    text_label,
    value_text,
)
from . import config, overlay_xr, room
from .desktop_setup import LayerStatus, ReceiverStatus
from .desktop_devices import IdentifyDialog, PARTS
from .desktop_capture import CaptureDialog, capture_result
from .desktop_history_ui import HistoryTable
from .desktop_tuning import SlipMeter, SmoothingPlot, TreadmillPreview
from .desktop_wivrn import WiVRn
from .desktop_environment import GameEnvironment
from .core.locomotion import smoothing_weight
from .tuning import DIR_TRUST, LIMITS, SPRINT_BUTTONS

ICON = Path(__file__).with_name("desktop.png")
HISTORY_PAGE_SIZE = 50
PARAMETERS = (
    ("speed_multiplier", "Walking multiplier", "Higher values move you faster for the same step.", 2),
    ("deadzone", "Movement filter", "Raise if you drift. Lower if you miss small steps or sidesteps.", 0),
    ("accuracy", "Responsiveness", "Lower smooths speed changes. Higher reacts faster.", 2),
    ("sprint_threshold", "Sprint speed · km/h", "Measured before the walking multiplier.", 1),
    ("sprint_cadence", "Sprint cadence · steps/min", "Two fast steps, one from each shoe.", 0),
)
SETUP_NAMES = {"receiver": "Treadmill", "access": "Device permissions", "layer": "OpenXR layer"}
LAYER_ACTIONS = {
    "install": ("Not installed", "Build and Install"),
    "update": ("Update available", "Update Layer"),
    "repair": ("Needs repair", "Repair Layer"),
}


def button(label: str, action, style="") -> QPushButton:
    control = QPushButton(label)
    control.setObjectName(style)
    control.clicked.connect(action)
    return control


def panel(name: str, margins=(18, 15, 18, 15), spacing=8):
    frame = QFrame()
    frame.setObjectName(name)
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return frame, layout


def divider() -> QFrame:
    line = QFrame()
    line.setObjectName("line")
    line.setFixedHeight(1)
    return line


def section(layout: QVBoxLayout, title: str, description=""):
    layout.addWidget(text_label(title, scale=1.32, bold=True))
    if description:
        layout.addWidget(text_label(description, tone="muted", wrap=True))


def add_pair(layout: QVBoxLayout, title: str, value: str = "–") -> QLabel:
    row = QHBoxLayout()
    label = text_label(title, scale=1.08, tone="muted")
    row.addWidget(label)
    readout = text_label(value, scale=1.08, mono=True)
    label.setBuddy(readout)
    row.addWidget(readout, 1, Qt.AlignmentFlag.AlignRight)
    layout.addLayout(row)
    return readout


class SensorRow:
    def __init__(self, grid, index, key, name):
        self.key = key
        self.name = text_label(name, scale=1.04, tone="muted")
        self.percent = text_label(scale=0.98, mono=True)
        self.percent.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.battery = Battery()
        self.detail = text_label(scale=0.98, mono=True)
        self.detail.setMinimumWidth(self.detail.fontMetrics().horizontalAdvance("Down"))
        self.health = text_label(mono=True, scale=0.98)
        self.health.hide()
        grid.addWidget(self.health, index, 1, 1, 3, Qt.AlignmentFlag.AlignRight)
        for column, widget in enumerate((self.name, self.percent, self.battery, self.detail)):
            grid.addWidget(widget, index, column)

    def display(self, sensor, health=None):
        accessory = self.key in ("armband", "seat")
        present = sensor is not None
        level = sensor.get("battery") if present else None
        show_status = present and (health in ("invalid", "missing") or (health == "ready" and level is None))
        self.name.setVisible(present)
        self.health.setVisible(show_status)
        self.percent.setVisible(present and not show_status)
        self.detail.setVisible(present and not show_status)
        if show_status:
            label, tone = {"invalid": ("Invalid data", "notice"), "missing": ("No signal", "notice"),
                           "ready": ("Ready", "good")}[health]
            self.health.setText(label)
            self.health.setAccessibleName(f"{self.name.text()}, {label}")
            set_tone(self.health, tone)
        if not present or show_status:
            self.battery.hide()
            return
        self.battery.setVisible(level is not None or not accessory)
        self.battery.set_percent(level)
        detail = ""
        if self.key == "seat" and sensor.get("position") in ("up", "down"):
            detail = sensor["position"].title()
        elif not accessory and sensor.get("fw") is not None:
            detail = f"v{sensor['fw']}"
        self.detail.setText(detail)
        if level is not None:
            self.percent.setText(f"≈{level}%" if self.key == "seat" else f"{level}%")
        else:
            self.percent.setText("Connected" if accessory and not detail else "–")
        self.percent.setAccessibleName(f"{self.name.text()} battery, {self.percent.text()}")
        self.detail.setAccessibleName(f"{self.name.text()}, {detail}" if detail else "")


def optional_row(layout, build, title):
    """Collapse the entire row, including its label and spacing, when absent."""
    row = QWidget()
    content = QVBoxLayout(row)
    content.setContentsMargins(0, 0, 0, 0)
    content.setSpacing(layout.spacing())
    fields = build(content, title)
    row.hide()
    layout.addWidget(row)
    return row, fields


class Instance(QObject):
    """Use a private per-user socket to show the first instance's window."""

    requested = Signal()

    def __init__(self):
        super().__init__()
        runtime = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.RuntimeLocation))
        info = runtime.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise OSError("The desktop runtime directory must be private and owned by this user.")
        directory = runtime / "katwalk-desktop"
        directory.mkdir(mode=0o700, exist_ok=True)
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise OSError("The Katwalk desktop socket directory is unsafe.")
        self.address = str(directory / "window")
        self.lock = QLockFile(str(directory / "instance.lock"))
        self.lock.setStaleLockTime(0)
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)

    def acquire(self) -> bool:
        if not self.lock.tryLock(0):
            if self.lock.error() != QLockFile.LockError.LockFailedError:
                raise OSError("Could not lock the Katwalk desktop instance.")
            peer = QLocalSocket()
            for _ in range(10):
                peer.connectToServer(self.address)
                if peer.waitForConnected(150):
                    peer.disconnectFromServer()
                    return False
                peer.abort()
                # The first process may have acquired the lock before listening.
                sleep(0.05)
            raise OSError("The existing Katwalk desktop window did not respond.")
        self.server.removeServer(self.address)
        if not self.server.listen(self.address):
            self.lock.unlock()
            raise OSError(self.server.errorString())
        self.server.newConnection.connect(self._receive)
        return True

    def _receive(self) -> None:
        while self.server.hasPendingConnections():
            peer = self.server.nextPendingConnection()
            peer.close()
            peer.deleteLater()
        self.requested.emit()

    def release(self) -> None:
        self.server.close()
        if self.lock.isLocked():
            self.lock.unlock()


class SetupJob(QRunnable):
    class Result(QObject):
        ready = Signal(object, str, object)

    def __init__(self, check, action):
        super().__init__()
        self.reply = self.Result()
        self.check = check
        self.action = action

    def run(self):
        message = ""
        result = None
        try:
            if self.action:
                result = self.action()
        except Exception as error:
            message = str(error)
        try:
            state = self.check()
        except Exception as error:
            state = {}
            message = f"{message}\n{error}".strip()
        self.reply.ready.emit(state, message, result)


class DesktopWindow(QMainWindow):
    def __init__(self, session, setup):
        super().__init__()
        self.session = session
        self.setup = setup
        self.settings = QSettings("katwalk", "desktop")
        self._checks = {}
        self._job = None
        self._setup_mutating = False
        self._setup_failed = ""
        self._closing = False
        self.room_process = None
        self._checking_room = False
        self._room_dialog = None
        self._edit_targets = {}
        self._tuning_target = None
        self._seen_recenter = None
        self._history = None
        self._profiles = None
        self._setup_notice = ""
        self.setWindowTitle("KAT Walk")
        self.setWindowIcon(QIcon(str(ICON)))
        self.resize(1060, 750)
        self.setMinimumSize(470, 450)

        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._header())
        self.pages = QStackedWidget()
        layout.addWidget(self.pages, 1)
        for build in (self._live, self._tuning, self._history_page, self._setup_page):
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            page = QWidget()
            page.setObjectName("page")
            body = QVBoxLayout(page)
            body.setContentsMargins(24, 21, 24, 20)
            body.setSpacing(16)
            build(body)
            if build != self._live:
                body.addStretch()
            scroll.setWidget(page)
            self.pages.addWidget(scroll)

        quit_action = QAction("Quit KAT Walk", self)
        quit_action.setShortcut(QKeySequence.StandardKey.Quit)
        quit_action.triggered.connect(self.quit)
        self.addAction(quit_action)
        self.session.changed.connect(self.refresh)
        self.wivrn.headset_checked.connect(self._headset_checked)
        self._refresh_setup_timer = QTimer(self, interval=3000)
        self._refresh_setup_timer.timeout.connect(self._poll_setup)
        self._refresh_setup_timer.start()

    def _header(self):
        header = QFrame()
        header.setObjectName("top")
        self._header_layout = QGridLayout(header)
        self._header_layout.setContentsMargins(24, 10, 23, 10)
        self._header_layout.setSpacing(7)
        self._header_layout.setColumnStretch(1, 1)
        brand = QWidget()
        brand_layout = QHBoxLayout(brand)
        brand_layout.setContentsMargins(0, 0, 0, 0)
        brand_layout.setSpacing(8)
        logo = QLabel()
        logo.setPixmap(QIcon(str(ICON)).pixmap(32, 32))
        brand_layout.addWidget(logo)
        brand_layout.addWidget(text_label("KAT Walk", scale=1.13, bold=True))
        self._header_layout.addWidget(brand, 0, 0)
        self.nav_widget = QWidget()
        nav_layout = QHBoxLayout(self.nav_widget)
        nav_layout.setContentsMargins(0, 0, 0, 0)
        nav_layout.setSpacing(3)
        self.navigation = QButtonGroup(self)
        for index, name in enumerate(("Live", "Tuning", "History", "Setup")):
            tab = button(name, lambda checked=False, i=index: self.open_page(i), "nav")
            tab.setCheckable(True)
            self.navigation.addButton(tab, index)
            nav_layout.addWidget(tab)
        self.navigation.button(0).setChecked(True)
        self._header_layout.addWidget(self.nav_widget, 0, 1, Qt.AlignmentFlag.AlignHCenter)
        self._header_layout.addWidget(button("Quit", self.quit), 0, 2)
        return header

    def _page_title(self, layout, title: str, detail: str):
        layout.addWidget(text_label(title, scale=2.3, bold=True, wrap=True))
        layout.addWidget(text_label(detail, tone="muted", wrap=True))

    def _live(self, body):
        heading = self.live_heading = QGridLayout()
        heading.setHorizontalSpacing(14)
        heading.setVerticalSpacing(8)
        heading.setColumnStretch(0, 1)
        copy = QVBoxLayout()
        copy.setSpacing(4)
        copy.addWidget(text_label("Live Session", scale=2.75, bold=True, wrap=True))
        self.live_sub = text_label(scale=1.07, tone="muted", wrap=True)
        copy.addWidget(self.live_sub)
        heading.addLayout(copy, 0, 0)
        self.wivrn = WiVRn()
        heading.addWidget(self.wivrn, 0, 1, Qt.AlignmentFlag.AlignTop)
        self.start_button = button("Start Session", self.toggle_session, "primary")
        heading.addWidget(self.start_button, 0, 2, Qt.AlignmentFlag.AlignTop)
        body.addLayout(heading)

        self.live_error = text_label(tone="error", wrap=True)
        self.live_error.setVisible(False)
        body.addWidget(self.live_error)

        self._live_layout = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._live_layout.setSpacing(16)
        body.addLayout(self._live_layout, 1)
        deck, graph = panel("instrument", (18, 15, 18, 14), 3)
        deck.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        meter = QHBoxLayout()
        meter.setSpacing(12)
        speed = QVBoxLayout()
        speed.setSpacing(0)
        speed.addWidget(text_label("LOCOMOTION SPEED", scale=1.0, mono=True, bold=True, tone="muted"))
        number = QHBoxLayout()
        self.speed = text_label("–", scale=4.6, bold=True)
        number.addWidget(self.speed)
        number.addWidget(text_label("km/h", scale=1.0, mono=True, tone="muted"),
                         alignment=Qt.AlignmentFlag.AlignBaseline)
        number.addStretch()
        speed.addLayout(number)
        meter.addLayout(speed, 1)
        view_controls = QVBoxLayout()
        view_controls.setSpacing(8)
        self.motion = text_label("○  OFFLINE", scale=1.0, mono=True, bold=True, tone="muted")
        view_controls.addWidget(self.motion, alignment=Qt.AlignmentFlag.AlignRight)
        self.detail_button = button("Details", self.toggle_details, "viewToggle")
        self.detail_button.setToolTip("Show motion details")
        self.detail_button.setMinimumWidth(self.detail_button.sizeHint().width())
        view_controls.addWidget(self.detail_button, alignment=Qt.AlignmentFlag.AlignRight)
        view_controls.addStretch()
        meter.addLayout(view_controls)
        graph.addLayout(meter)
        self.views = QStackedWidget()
        self.dish = MotionDish()
        self.details = MotionDetails()
        self.views.addWidget(self.dish)
        self.views.addWidget(self.details)
        graph.addWidget(self.views, 1)
        graph.addWidget(divider())
        details = QHBoxLayout()
        details.setSpacing(12)
        self.angles = text_label(tone="muted", mono=True, scale=1.0, wrap=True)
        self.angles.setMinimumWidth(140)
        details.addWidget(self.angles, 1)
        self.recenter_button = button("Recenter", self.recenter)
        self.recenter_button.setToolTip("Face forward with your head and body aligned.")
        details.addWidget(self.recenter_button)
        graph.addLayout(details)
        self.recenter_feedback = text_label(tone="muted", wrap=True)
        self.recenter_feedback.setText("Face forward with your head and body aligned to recenter.")
        graph.addWidget(self.recenter_feedback)
        self._live_layout.addWidget(deck, 5)

        readouts, facts = panel("readouts", (17, 15, 17, 15), 9)
        self.facts = facts
        readouts.setMinimumWidth(249)
        section(facts, "Session Data")
        self.steps = add_pair(facts, "Steps")
        self.active_time = add_pair(facts, "Active time")
        self.cadence = add_pair(facts, "Cadence")
        self.pulse_row, self.pulse = optional_row(facts, add_pair, "Heart rate")
        facts.addWidget(divider())
        section(facts, "Sensors")
        self.sensor_grid = QGridLayout()
        self.sensor_grid.setColumnStretch(0, 1)
        self.sensor_grid.setHorizontalSpacing(8)
        facts.addLayout(self.sensor_grid)
        labels = (("direction", "Direction"), ("left", "Left shoe"), ("right", "Right shoe"),
                  ("armband", "Armband"), ("seat", "Seat"))
        self.sensors = {key: SensorRow(self.sensor_grid, index, key, name)
                        for index, (key, name) in enumerate(labels)}
        facts.addWidget(divider())
        section(facts, "OpenXR")
        self.output_state = text_label(tone="muted", wrap=True)
        facts.addWidget(self.output_state)
        facts.addWidget(divider())
        section(facts, "Active Profile")
        self.active_profile = text_label(wrap=True)
        facts.addWidget(self.active_profile)
        facts.addStretch()
        self._live_layout.addWidget(readouts, 2)

        self.live_body = body
        self.recovery = QWidget()
        self.recovery_row = QBoxLayout(QBoxLayout.Direction.LeftToRight, self.recovery)
        self.recovery_row.setContentsMargins(0, 0, 0, 0)
        self.recovery_row.setSpacing(10)
        self.diagnosis = text_label(wrap=True, tone="notice")
        self.recovery_row.addWidget(self.diagnosis, 1)
        self.reconnect_button = button("Reconnect receiver", self._reconnect_receiver)
        self.recovery_row.addWidget(self.reconnect_button, alignment=Qt.AlignmentFlag.AlignLeft)
        self.recovery.hide()
        body.addWidget(self.recovery)

    def _profile_action(self, row, label, action, style=""):
        def apply():
            target = self._edit_targets.pop(label, None)
            if target == self._tuning_target == self.session.edit_target:
                action(edit_target=target)
        control = button(label, apply, style)
        control.pressed.connect(lambda: self._pin_action(label))
        row.addWidget(control)
        return control

    @staticmethod
    def _scope_title(controls, title):
        row = QHBoxLayout()
        row.addWidget(title, 1)
        unsaved = text_label("Unsaved", tone="notice", bold=True)
        row.addWidget(unsaved)
        controls.addLayout(row)
        return unsaved

    def _tuning(self, body):
        heading = QVBoxLayout()
        heading.setSpacing(6)
        self._profile_layout = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        profile_row = QHBoxLayout()
        profile_row.setSpacing(9)
        profile_row.addWidget(text_label("Tuning", scale=2.3, bold=True))
        self.profile_box = QComboBox()
        self.profile_box.setAccessibleName("Game or profile")
        self.profile_box.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.profile_box.currentIndexChanged.connect(self._select_profile)
        profile_row.addWidget(self.profile_box, 1)
        self._profile_layout.addLayout(profile_row, 1)
        self.profile_actions = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.profile_actions.setSpacing(6)
        self._profile_layout.addLayout(self.profile_actions)
        manage, commit = QHBoxLayout(), QHBoxLayout()
        self.profile_actions.addLayout(manage)
        self.profile_actions.addLayout(commit)
        self.save_profile = self._profile_action(manage, "Save As…", self.new_profile)
        self.delete_profile = self._profile_action(manage, "Delete…", self.remove_profile, "danger")
        self.use_shared = self._profile_action(manage, "Use shared settings", self.session.use_shared_settings)
        self.use_shared.setToolTip("Remove this game's saved settings and return to the shared profile.")
        commit.addStretch()
        self.revert_changes = self._profile_action(commit, "Revert", self.session.revert_changes)
        self.save_changes = self._profile_action(commit, "Save", self.session.save_changes, "primary")
        self.save_changes.setShortcut(QKeySequence.StandardKey.Save)
        heading.addLayout(self._profile_layout)
        self.profile_hint = text_label(tone="muted", wrap=True)
        heading.addWidget(self.profile_hint)
        body.addLayout(heading)
        self.tuning_note = text_label(tone="notice", wrap=True)
        body.addWidget(self.tuning_note)

        self._tuning_layout = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        body.addLayout(self._tuning_layout)
        frame, controls = panel("panel", spacing=5)
        self._tuning_layout.addWidget(frame, 2)
        self.game_title = text_label(scale=1.32, bold=True)
        self.game_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.personal_title = text_label("Personal calibration · All games", scale=1.32, bold=True, wrap=True)
        self.profile_unsaved = self._scope_title(controls, self.game_title)
        self.param_fields = {}
        self.param_sliders = {}
        self.param_saved = {}
        for key, title, detail, digits in PARAMETERS:
            minimum, maximum, step = LIMITS[key]
            controls.addWidget(divider())
            if key == "deadzone":
                sprint = self.sprint_layout = QBoxLayout(QBoxLayout.Direction.LeftToRight)
                self.sprint_enabled = QCheckBox("Automatic sprint")
                self.sprint_enabled.setFont(font(1.14, bold=True))
                self.sprint_enabled.pressed.connect(lambda: self._pin_action("sprint_enabled"))
                self.sprint_enabled.clicked.connect(lambda enabled: self._commit_value("sprint_enabled", int(enabled)))
                sprint.addWidget(self.sprint_enabled, 1)
                self.sprint_button = QComboBox()
                self.sprint_button.setAccessibleName("Automatic sprint button")
                for code, name in SPRINT_BUTTONS.items():
                    if code:
                        self.sprint_button.addItem(name, code)
                self.sprint_button.setPlaceholderText("Choose button")
                self.sprint_button.activated.connect(
                    lambda index: self._commit_value("sprint_button", self.sprint_button.itemData(index)))
                sprint.addWidget(self.sprint_button)
                controls.addLayout(sprint)
                self.sprint_hint = text_label(tone="muted", wrap=True)
                controls.addWidget(self.sprint_hint)
                controls.addSpacing(9)
                self.personal_unsaved = self._scope_title(controls, self.personal_title)
                controls.addWidget(divider())
            row = QHBoxLayout()
            labels = QVBoxLayout()
            labels.setSpacing(0)
            field = QDoubleSpinBox()
            unit = 100 if key == "accuracy" else 1
            field.setDecimals(0 if key == "accuracy" else digits)
            field.setRange(minimum * unit, maximum * unit)
            field.setSingleStep(step * unit)
            field.setSuffix({"accuracy": "%", "speed_multiplier": "×"}.get(key, ""))
            field.setKeyboardTracking(False)
            field.setAccelerated(True)
            field.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
            field.setAccessibleName(title)
            field.setFixedWidth(field.fontMetrics().horizontalAdvance("000.0×") + 32)
            field.setAlignment(Qt.AlignmentFlag.AlignRight)
            slider = QSlider(Qt.Orientation.Horizontal)
            scale = 10 ** digits
            slider.setRange(round(minimum * scale), round(maximum * scale))
            slider.setSingleStep(round(step * scale))
            slider.setPageStep(round(step * scale * 5))
            slider.setTracking(False)
            slider.setAccessibleName(title)
            # Preview every tick. Apply once when released, persist only on Save.
            slider.sliderMoved.connect(lambda pos, f=field, s=scale, u=unit: self._show_value(f, pos * u / s))
            slider.sliderPressed.connect(lambda k=key: self._remember_target(k))
            field.lineEdit().textEdited.connect(lambda _, k=key: self._remember_target(k))
            slider.valueChanged.connect(lambda pos, k=key, s=scale: self._commit_value(k, pos / s))
            field.valueChanged.connect(lambda value, k=key, u=unit: self._commit_value(k, value / u))
            caption = text_label(title, bold=True, wrap=True)
            caption.setBuddy(field)
            labels.addWidget(caption)
            hint = text_label(detail, tone="muted", wrap=True)
            if key == "deadzone":
                self.filter_hint = hint
                slider.sliderMoved.connect(self._show_threshold)
            elif key == "accuracy":
                self.response_hint = hint
                self.response_plot = SmoothingPlot()
                slider.sliderMoved.connect(lambda pos, s=scale: self._show_response(pos / s))
            labels.addWidget(hint)
            row.addLayout(labels, 1)
            if key == "accuracy":
                row.addWidget(self.response_plot)
            row.addWidget(field)
            controls.addLayout(row)
            saved = text_label(tone="notice", wrap=True)
            controls.addWidget(saved)
            controls.addWidget(slider)
            self.param_fields[key] = field
            self.param_sliders[key] = slider, scale
            self.param_saved[key] = saved
        frame, readings = panel("instrument", spacing=9)
        self._tuning_layout.addWidget(frame, 1)
        section(readings, "Virtual Left Stick")
        self.preview = TreadmillPreview()
        readings.addWidget(self.preview, 1)
        readings.addWidget(divider())
        self.shoe_value = add_pair(readings, "Shoe motion")
        self.slip_meter = SlipMeter()
        readings.addWidget(self.slip_meter)
        self.slip_thresholds = text_label(tone="muted", wrap=True)
        readings.addWidget(self.slip_thresholds)
        readings.addWidget(divider())
        self.correction = text_label(tone="muted", wrap=True)
        readings.addWidget(self.correction)
        self.room_button = button("Calibrate in VR", self.start_room)
        readings.addWidget(self.room_button)
        self.room_note = text_label(wrap=True)
        self.room_note.hide()
        readings.addWidget(self.room_note)

    def _history_page(self, body):
        heading = QHBoxLayout()
        heading.addWidget(text_label("Session History", scale=2.3, bold=True, wrap=True), 1)
        self.clear_history = button("Clear All…", lambda: self._confirm_delete(None), "danger")
        self.clear_history.setAccessibleName("Clear all saved sessions")
        heading.addWidget(self.clear_history)
        body.addLayout(heading)
        body.addWidget(text_label("Distance and speed are estimates from shoe movement before game adjustments.",
                                  tone="muted", wrap=True))
        self.history_frame, panel_layout = panel("panel", spacing=12)
        body.addWidget(self.history_frame)
        self._history_offset = 0
        self.history_summary = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        panel_layout.addLayout(self.history_summary)
        self.history_totals = text_label(bold=True, wrap=True)
        self.history_summary.addWidget(self.history_totals, 1)
        self.history_pager = QWidget()
        pager = QHBoxLayout(self.history_pager)
        pager.setContentsMargins(0, 0, 0, 0)
        self.newer = button("Newer", lambda: self._move_history(-1), "viewToggle")
        self.history_range = text_label(tone="muted")
        self.older = button("Older", lambda: self._move_history(1), "viewToggle")
        pager.addWidget(self.newer)
        pager.addWidget(self.history_range, 0, Qt.AlignmentFlag.AlignCenter)
        pager.addWidget(self.older)
        self.history_summary.addWidget(self.history_pager)
        self.history_divider = divider()
        panel_layout.addWidget(self.history_divider)
        self.history_rows = QVBoxLayout()
        panel_layout.addLayout(self.history_rows)

    def _setup_page(self, body):
        self._page_title(body, "Setup", "Prepare the treadmill and OpenXR output for your existing launcher.")
        frame, checks = panel("panel", spacing=12)
        self.check_labels = {}
        self.setup_controls = {}
        for index, (key, title) in enumerate(SETUP_NAMES.items()):
            if index:
                checks.addWidget(divider())
            row = QHBoxLayout()
            row.addWidget(text_label(title, scale=1.14, bold=True), 1)
            state = text_label("Checking…", scale=0.88, mono=True, tone="muted")
            row.addWidget(state)
            checks.addLayout(row)
            detail = text_label(tone="muted", wrap=True)
            checks.addWidget(detail)
            self.check_labels[key] = state, detail
            if key == "receiver":
                self.device_note = text_label(tone="muted", wrap=True)
                self.identify_button = button("Identify device…", self.identify_device)
                checks.addWidget(self.device_note)
                checks.addWidget(self.identify_button, alignment=Qt.AlignmentFlag.AlignLeft)
            if key == "access":
                self.access_help = text_label(
                    "Linux asks for permission to install rules for the treadmill's USB devices.",
                    tone="muted", wrap=True
                )
                checks.addWidget(self.access_help)
                control = button("Enable Device Access…", self.authorize_setup)
                checks.addWidget(control, alignment=Qt.AlignmentFlag.AlignLeft)
                self.setup_controls[key] = control
            if key == "layer":
                self.layer_help = text_label(
                    "Use the host toolchain or enter the name of an existing Distrobox.",
                    tone="muted", wrap=True
                )
                checks.addWidget(self.layer_help)
                self.container_field = QLineEdit(self.settings.value("distrobox", "", type=str))
                self.container_field.setPlaceholderText("Distrobox name")
                self.container_field.setAccessibleName("Existing Distrobox for building the OpenXR layer")
                self.container_field.setToolTip("Leave empty to build with the host toolchain.")
                build = QHBoxLayout()
                build.addWidget(self.container_field, 1)
                control = button("Build and Install", self.install_layer)
                build.addWidget(control)
                checks.addLayout(build)
                self.setup_controls[key] = control
        self.check_again = button("Check Again", self.check_setup)
        checks.addWidget(self.check_again, alignment=Qt.AlignmentFlag.AlignLeft)
        body.addWidget(frame)
        self.setup_feedback = text_label(tone="notice", wrap=True)
        body.addWidget(self.setup_feedback)

        frame, wrist = panel("panel")
        wrist_row = QHBoxLayout()
        wrist_row.addWidget(text_label("Wrist hide distance", scale=1.14, bold=True, wrap=True), 1)
        self.wrist_distance = QDoubleSpinBox()
        self.wrist_distance.setAccessibleName("Wrist hide distance in metres")
        self.wrist_distance.setRange(overlay_xr.DIST_MIN, overlay_xr.DIST_MAX)
        self.wrist_distance.setSingleStep(overlay_xr.DIST_STEP)
        self.wrist_distance.setSuffix(" m")
        self.wrist_distance.setKeyboardTracking(False)
        self.wrist_distance.valueChanged.connect(self._set_wrist_distance)
        wrist_row.addWidget(self.wrist_distance)
        wrist.addLayout(wrist_row)
        self.wrist_note = text_label(
            "Increase this if the panel disappears before you can reach it.",
            tone="muted", wrap=True,
        )
        wrist.addWidget(self.wrist_note)
        body.addWidget(frame)

        frame, capture = panel("panel", spacing=9)
        section(capture, "Motion Capture",
                "Record a guided sequence of movements for later analysis.")
        self.capture_dialog = CaptureDialog(self.session, self)
        self.capture_button = button("Motion Capture…", self.capture_dialog.open)
        self.capture_info = text_label(wrap=True, tone="muted")
        self.capture_info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse |
                                                  Qt.TextInteractionFlag.TextSelectableByKeyboard)
        capture.addWidget(self.capture_button, alignment=Qt.AlignmentFlag.AlignLeft)
        capture.addWidget(self.capture_info)
        body.addWidget(frame)

        self.game_env = GameEnvironment(self.wivrn, self.settings)
        body.addWidget(self.game_env)

    def check_setup(self):
        self._setup_work()

    def identify_device(self):
        check = self._checks.get("receiver")
        if (not isinstance(check, ReceiverStatus) or self.session.active
                or self.room_process is not None or self._job is not None):
            return
        dialog = IdentifyDialog(self, check.choices)
        dialog.exec()
        dialog.deleteLater()
        self.check_setup()

    def _poll_setup(self, *, entering=False):
        page = self.pages.currentIndex()
        if not self.isVisible() or self.isMinimized():
            return
        if page in (0, 1, 3) and self.wivrn.opted_in:
            self.wivrn.check(setup=page == 3, fresh=entering and page == 1)
        if page in (1, 3) or (page == 0 and not self.session.active):
            self.check_setup()

    def authorize_setup(self):
        if self.session.active or self._job is not None:
            return
        self._setup_work(self.setup.install_access, "Requesting device access…")

    def install_layer(self):
        if self.session.active or self._job is not None:
            return
        container = self.container_field.text().strip()

        def build():
            return container if self.setup.install_layer(container) else None

        self._setup_work(build, "Building the OpenXR layer…")

    def _setup_work(self, action=None, message=""):
        if self._job is not None:
            return
        self._setup_mutating = action is not None
        if message:
            self._setup_notice = message
            self._setup_failed = ""
        self._job = SetupJob(self.setup.status, action)
        self._job.reply.ready.connect(self._checked_setup)
        QThreadPool.globalInstance().start(self._job)
        self.refresh()

    def _checked_setup(self, summary, error, result):
        self._job = None
        if error or self._setup_mutating:
            self._setup_failed = error
        # A successful host build returns the empty string. Other jobs return None.
        if isinstance(result, str):
            self.settings.setValue("distrobox", result)
            self._setup_notice = "Restart running OpenXR games to load the new layer."
        elif self._setup_mutating:
            self._setup_notice = ""
        self._setup_mutating = False
        self._checks = summary
        self.refresh()

    def toggle_details(self):
        detailed = self.views.currentWidget() is self.dish
        self.views.setCurrentWidget(self.details if detailed else self.dish)
        self.detail_button.setText("Deck" if detailed else "Details")
        self.detail_button.setToolTip("Show treadmill deck" if detailed else "Show motion details")
        self.refresh()

    def open_page(self, index):
        self._checking_room = False
        self.navigation.button(index).setChecked(True)
        self.pages.setCurrentIndex(index)
        self._poll_setup(entering=True)
        self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        self._poll_setup(entering=True)
        self.refresh()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self._checking_room = False
            if not self.isMinimized():
                self._poll_setup(entering=True)
                self.refresh()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = event.size().width()
        self._header_layout.removeWidget(self.nav_widget)
        if width >= 585:
            self._header_layout.addWidget(self.nav_widget, 0, 1, Qt.AlignmentFlag.AlignHCenter)
        else:
            self._header_layout.addWidget(self.nav_widget, 1, 0, 1, 3, Qt.AlignmentFlag.AlignLeft)
        self._live_layout.setDirection(
            QBoxLayout.Direction.LeftToRight if width >= 720 else QBoxLayout.Direction.TopToBottom
        )
        # Move the recovery action above the deck if it would scroll out of sight.
        short = event.size().height() < max(660, self.fontMetrics().height() * 37)
        index = 1 if width < 720 or short else self.live_body.count() - 1
        if self.live_body.indexOf(self.recovery) != index:
            self.live_body.removeWidget(self.recovery)
            self.live_body.insertWidget(index, self.recovery)
        self.recovery_row.setDirection(
            QBoxLayout.Direction.TopToBottom if width < 620 else QBoxLayout.Direction.LeftToRight
        )
        compact = width < self.fontMetrics().height() * 33 + 110
        self.live_heading.removeWidget(self.wivrn)
        if width < self.fontMetrics().height() * 45:
            self.live_heading.addWidget(self.wivrn, 1, 0, 1, 3)
        else:
            self.live_heading.addWidget(self.wivrn, 0, 1, Qt.AlignmentFlag.AlignTop)
        self.history_summary.setDirection(
            QBoxLayout.Direction.TopToBottom if compact else QBoxLayout.Direction.LeftToRight
        )
        self._profile_layout.setDirection(
            QBoxLayout.Direction.TopToBottom if compact else QBoxLayout.Direction.LeftToRight
        )
        self.profile_actions.setDirection(
            QBoxLayout.Direction.TopToBottom if width < self.fontMetrics().height() * 27
            else QBoxLayout.Direction.LeftToRight
        )
        self.sprint_layout.setDirection(
            QBoxLayout.Direction.TopToBottom if width < self.fontMetrics().height() * 22
            else QBoxLayout.Direction.LeftToRight
        )
        self._tuning_layout.setDirection(
            QBoxLayout.Direction.TopToBottom if compact else QBoxLayout.Direction.LeftToRight
        )
        self.preview.arrangement.setDirection(
            QBoxLayout.Direction.LeftToRight if compact else QBoxLayout.Direction.TopToBottom
        )

    def refresh(self):
        if self._closing and not self.session.active and self._job is None and self.room_process is None:
            self.close()
            QApplication.instance().quit()
        elif self.isVisible() and not self.isMinimized():
            (self._refresh_live, self._refresh_tuning, self._refresh_history,
             self._refresh_setup)[self.pages.currentIndex()]()

    def _reconnect_receiver(self):
        self.reconnect_button.setEnabled(False)
        self.session.reconnect_receiver()

    def _show_recovery(self, state, receiver):
        health = state.get("sensor_health", {})
        if receiver == "disconnected":
            message = "Check the base power and USB cable. KAT Walk will reconnect when the receiver returns."
        elif receiver == "reconnecting":
            message = state.get("status") or "Reconnecting receiver…"
        elif receiver == "error":
            message = state.get("reconnect_error") or "Reconnect failed. Check the base power and USB cable."
        elif receiver == "waiting":
            parts = []
            labels = {"direction": "direction sensor", "left": "left shoe", "right": "right shoe"}
            for kind, prefix in (("invalid", "Invalid data from"), ("missing", "No signal from")):
                names = [name for key, name in labels.items() if health.get(key) == kind]
                if names:
                    subject = ", ".join(names[:-1]) + " and " + names[-1] if len(names) > 1 else names[0]
                    parts.append(f"{prefix} the {subject}.")
            if "missing" in health.values():
                parts.append("Move to wake the sensors.")
            message = " ".join(parts) or "Checking for fresh sensor readings…"
        else:
            self.recovery.hide()
            self.reconnect_button.setEnabled(False)
            return False
        self.diagnosis.setText(message)
        set_tone(self.diagnosis, "error" if receiver == "error" else "notice")
        retry = receiver in ("waiting", "error") and bool(state.get("can_reconnect"))
        self.reconnect_button.setVisible(retry)
        self.reconnect_button.setEnabled(retry)
        self.reconnect_button.setAccessibleDescription(message)
        self.recovery.show()
        return True

    def _refresh_live(self):
        state = self.session.state or {}
        phase = self.session.phase
        active = self.session.active
        connected = bool(state.get("connected"))
        receiver = (state.get("receiver_state") if active and not connected and phase == "running"
                    and not self.session.sensor_only else None)
        paused = self._show_recovery(state, receiver)
        ready = all(self._checks.get(key, (False, ""))[0] for key in SETUP_NAMES)
        if self.session.sensor_only:
            self.live_sub.setText("Sensor-only capture · Game output is off")
        elif connected:
            self.live_sub.setText("Treadmill streaming")
        elif paused:
            status = {"waiting": "Receiver connected", "disconnected": "Receiver disconnected",
                      "reconnecting": "Checking sensors", "error": "Receiver needs attention"}[receiver]
            self.live_sub.setText(f"{status} · Movement paused")
        elif active:
            self.live_sub.setText(state.get("status", "Waiting for treadmill"))
        elif ready:
            self.live_sub.setText("Ready to start")
        elif not self._checks and not self._setup_failed:
            self.live_sub.setText("Checking the treadmill and OpenXR layer…")
        else:
            blocked = next((name for key, name in SETUP_NAMES.items()
                            if not self._checks.get(key, (False, ""))[0]), "Setup")
            self.live_sub.setText(f"{blocked} needs attention.")
        label = {
            "starting": "Cancel Start", "stopping": "Stopping…", "running": "Stop Session",
        }.get(phase, "Start Session")
        needs_setup = not active and not ready and bool(self._checks or self._setup_failed)
        if self.session.sensor_only and phase != "stopping":
            label = "End Capture"
        if needs_setup:
            label = "Open Setup"
        self.start_button.setText(label)
        self.start_button.setEnabled(phase != "stopping" and
                                     (active or ready or needs_setup) and not self._setup_mutating)
        self.live_error.setText(self.session.message)
        self.live_error.setVisible(bool(self.live_error.text()))
        self.views.currentWidget().show_state(state)
        self.speed.setText(value_text(state.get("speed") if connected else None, 2))
        gait = "PAUSED" if paused else "OFFLINE"
        if connected:
            gait = "SPRINT" if state.get("sprinting") else "WALK" if state.get("moving") else "IDLE"
        self.motion.setText(f"{'●' if connected else '○'}  {gait}")
        set_tone(self.motion, "notice" if paused else "good" if connected and state.get("moving") else "muted")
        offset = state.get("cal_offset", 0) if connected else 0
        heading = relative_angle(state.get("heading"), offset) if connected else None
        direction = relative_angle(state.get("direction"), offset) if connected else None
        self.angles.setText(
            f"Body {value_text(heading)}°  ·  Travel {value_text(direction)}°"
        )
        self.steps.setText(value_text(state.get("steps") if active else None))
        self.active_time.setText(clock_text(state.get("active_seconds") if active else None))
        cadence = state.get("cadence_spm") if connected else None
        self.cadence.setText(f"{value_text(cadence)} steps/min" if cadence is not None else "–")
        show_sensors = connected or receiver in ("waiting", "error")
        sensors = (state.get("sensors") or {}) if show_sensors else {}
        health = state.get("sensor_health", {}) if show_sensors else {}
        for key in ("direction", "left", "right"):
            self.sensors[key].display(sensors.get(key, {}), health.get(key))
        for key, side in (("left", "L"), ("right", "R")):
            grounded = state.get(f"grounded{side}") if connected else None
            contact = "" if grounded is None else ("On deck" if grounded else "Off deck")
            self.sensors[key].name.setAccessibleDescription(contact)
        accessories = state.get("accessories", {}) if active and phase != "stopping" else {}
        self.facts.setSpacing(7 if accessories else 9)
        self.sensor_grid.setVerticalSpacing(self.facts.spacing())
        bpm = accessories.get("armband", {}).get("hr")
        self.pulse_row.setVisible("armband" in accessories)
        self.pulse.setText(f"{bpm} bpm" if bpm else "Waiting")
        for key in ("armband", "seat"):
            self.sensors[key].display(accessories.get(key))
        if self.session.sensor_only:
            output, tone = "Off during sensor-only capture", "muted"
        elif not active:
            output, tone = "Starts with the session", "muted"
        elif phase == "starting":
            output, tone = "Starting output…", "muted"
        elif phase == "stopping":
            output, tone = "Stopping output…", "muted"
        elif not state.get("output_ready"):
            output, tone = "Output unavailable", "error"
        elif state.get("game_connected"):
            output, tone = self.session.game_name or "Game connected", "good"
        else:
            output, tone = "Ready · waiting for a game", "notice"
        self.output_state.setText(output)
        set_tone(self.output_state, tone)
        game_profile = self.session.game_customized or self.session.profile_dirty
        self.active_profile.setText(self.session.selected_game if self.session.selected_game and game_profile
                                    else self.session.profile)
        self.recenter_button.setEnabled(connected and phase == "running" and not self.session.sensor_only)
        self.recenter_feedback.setVisible(not paused)
        seq = state.get("recenter_seq")
        if seq is not None and self._seen_recenter is not None and seq != self._seen_recenter:
            self.recenter_feedback.setText("Forward direction saved.")
        if not connected:
            self.recenter_feedback.setText("Face forward with your head and body aligned to recenter.")
        elif self.session.message and self.recenter_feedback.text() == "Recentering…":
            self.recenter_feedback.setText("Face forward with your head and body aligned to recenter.")
        self._seen_recenter = seq

    def _show_threshold(self, value):
        slip = self.slip_meter.slip
        self.slip_meter.show_sample(slip, value)
        if slip is None:
            feedback = "Walk to check how the filter responds."
        elif not slip:
            feedback = "Feet at rest"
        elif slip < value:
            feedback = "Small slide filtered out"
        elif slip < value * DIR_TRUST:
            feedback = "Moving in the last step’s direction"
        else:
            feedback = "Following your step direction"
        self.slip_thresholds.setText(feedback)
        self.slip_meter.setAccessibleDescription(feedback)

    def _show_response(self, value):
        self.response_plot.set_weight(smoothing_weight(value))

    def _remember_target(self, key):
        self._edit_targets.setdefault(key, self.session.edit_target)

    def _pin_action(self, key):
        self._edit_targets[key] = self.session.edit_target

    def _commit_value(self, key, value):
        target = self._edit_targets.pop(key, self.session.edit_target)
        self.session.set_param(key, value, edit_target=target)

    def _select_profile(self, index):
        if index < 0:
            return
        kind, name = self.profile_box.itemData(index)
        select = self.session.select_game if kind == "game" else self.session.load_profile
        select(name, edit_target=self._tuning_target)

    def _refresh_picker(self):
        session = self.session
        game = session.selected_game
        connected = bool(session.game_name or session.state.get("game_connected"))
        items = [("profile", name) for name in session.profiles]
        items += [("game", name) for name in session.games if not connected or name == game]
        current = ("game", game) if game else ("profile", session.profile)
        pending = {("profile", name) for name in session.pending_profiles}
        pending.update(("game", name) for name in session.pending_games)
        pending.discard(current)  # The visible profile already has an Unsaved indicator.
        with QSignalBlocker(self.profile_box):
            if self._profiles != (items, pending):
                self._profiles = items, pending
                self.profile_box.clear()
                for kind, name in items:
                    label = f"Game · {name}" if kind == "game" else f"Profile · {name}"
                    if (kind, name) in pending:
                        label += "  •  Unsaved"
                    self.profile_box.addItem(label, (kind, name))
            self.profile_box.setCurrentIndex(items.index(current) if current in items else -1)
        self.profile_box.setToolTip(f"<p>{escape(self.profile_box.currentText())}</p>")
        self.use_shared.setVisible(bool(game and session.game_customized))
        self.save_profile.setVisible(not session.game_name)
        self.delete_profile.setVisible(not game)
        self.delete_profile.setEnabled(not game and session.profile != config.DEFAULT and len(session.profiles) > 1)
        self.save_changes.setEnabled(session.dirty)
        self.revert_changes.setEnabled(session.dirty)
        self.profile_unsaved.setVisible(session.profile_dirty)
        self.personal_unsaved.setVisible(session.personal_dirty)
        if session.game_name:
            source = "Matched automatically." if session.game_customized else "Using shared settings."
            hint = f"{source} Choose a profile to preview its multiplier and sprint button for this game."
        elif game:
            hint = "KAT Walk applies these settings automatically when this game opens."
        elif connected:
            hint = "Game name unavailable. Choose a profile manually."
        else:
            hint = "Games without their own settings use this profile with automatic sprint off."
        self.profile_hint.setText(hint)
        title = f"Game · {game}" if game else f"Profile · {session.profile}"
        self.game_title.setText(self.game_title.fontMetrics().elidedText(
            title, Qt.TextElideMode.ElideRight, max(120, self.game_title.width())
        ))
        self.game_title.setToolTip(f"<p>{escape(title)}</p>")
        self.game_title.setAccessibleName(title)

    def _refresh_tuning(self):
        if self.session.edit_target != self._tuning_target:
            self.sprint_button.hidePopup()
            self.profile_box.hidePopup()
            self._tuning_target = self.session.edit_target
        self._refresh_picker()
        blocker = self._calibration_blocker()
        self.room_button.setEnabled(not blocker)
        self.room_button.setAccessibleDescription(blocker)
        correction = "Shoe correction " + ("on" if self.session.correction_enabled else "off")
        self.correction.setText(f"{correction} · {blocker}" if blocker else correction)
        binding = self.session.params.get("sprint_button", 1)
        self.sprint_button.setCurrentIndex(self.sprint_button.findData(int(binding)))
        enabled = bool(binding and self.session.params.get("sprint_enabled"))
        self.sprint_enabled.setChecked(enabled)
        self.sprint_enabled.setEnabled(bool(binding))
        self.sprint_hint.setText("Holds the selected button while you run." if binding else
                                 "Choose a button before enabling sprint.")
        slip = self.preview.show_session(self.session, binding if enabled else 0)
        self.shoe_value.setText(f"{slip:.0f}" if slip is not None else "–")
        self.slip_meter.show_sample(slip, self.slip_meter.threshold)
        for key, field in self.param_fields.items():
            value = self.session.params.get(key)
            slider, scale = self.param_sliders[key]
            if not field.lineEdit().isModified() and not slider.isSliderDown():
                self._edit_targets.pop(key, None)
            field.setEnabled(value is not None)
            slider.setEnabled(value is not None)
            saved = self.param_saved[key]
            low, high, _ = LIMITS[key]
            outside = value is not None and not low <= value <= high
            unit = 100 if key == "accuracy" else 1
            finer = value is not None and round(value * scale) / scale != value
            saved.setText(f"Saved value: {value}. Select a new value to change it." if outside or finer else "")
            saved.setVisible(bool(saved.text()))
            if value is not None and not field.lineEdit().isModified() and not slider.isSliderDown():
                self._show_value(field, value * unit)
                self._show_value(slider, round(value * scale))
                if key == "deadzone":
                    self._show_threshold(value)
                elif key == "accuracy":
                    self._show_response(value)
        self.tuning_note.setText(self.session.message)
        self.tuning_note.setVisible(bool(self.session.message))

    def _confirm_delete(self, record):
        expected = self._history
        if record is None:
            action = "Clear All"
            title = "Clear Session History"
            count = len(expected)
            prompt = f"Delete all {count} saved sessions?" if count != 1 else "Delete the only saved session?"
        else:
            action = title = "Delete Session"
            started = datetime.fromisoformat(record["started_at"]).astimezone()
            prompt = (f"Delete the session from {started:%b %d, %Y at %H:%M:%S}?\n"
                      f"{record['steps']} steps · {clock_text(record['active_seconds'])} active")
        dialog = QMessageBox(QMessageBox.Icon.Warning, title, prompt, QMessageBox.StandardButton.Cancel, self)
        dialog.setInformativeText("This permanently deletes the selected history, including speed and heart rate readings.")
        confirm = dialog.addButton(action, QMessageBox.ButtonRole.DestructiveRole)
        confirm.setObjectName("danger")
        dialog.setDefaultButton(QMessageBox.StandardButton.Cancel)
        dialog.setEscapeButton(QMessageBox.StandardButton.Cancel)
        dialog.exec()
        accepted = dialog.clickedButton() == confirm
        dialog.deleteLater()
        if not accepted:
            return
        try:
            if not self.session.delete_history(expected, record):
                QMessageBox.information(self, "History Changed",
                                        "Nothing was deleted. Review the updated history and try again.")
        except (sqlite3.Error, OSError) as exc:
            QMessageBox.warning(self, "Could Not Delete History", f"Nothing was deleted.\n{exc}")

    def _move_history(self, direction):
        self._history_offset += direction * HISTORY_PAGE_SIZE
        self._show_history_page()
        self.pages.currentWidget().verticalScrollBar().setValue(0)

    def _refresh_history(self):
        history = self.session.history
        if self._history == history:
            return
        self._history = list(history)
        self.clear_history.setVisible(bool(history))
        self.history_totals.setVisible(bool(history))
        self.history_divider.setVisible(bool(history))
        self.history_pager.setVisible(len(history) > HISTORY_PAGE_SIZE)
        count = len(history)
        steps = sum(record["steps"] for record in history)
        active = clock_text(sum(record["active_seconds"] for record in history))
        self.history_totals.setText(
            f"{count} session{'s' if count != 1 else ''}    ·    {steps} steps    ·    {active} active"
        )
        self._show_history_page()

    def _show_history_page(self):
        while self.history_rows.count():
            widget = self.history_rows.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()
        count = len(self._history)
        if not count:
            self._history_offset = 0
            section(self.history_rows, "No completed sessions", "Start a treadmill session to record your activity.")
            return
        last_page = (count - 1) // HISTORY_PAGE_SIZE * HISTORY_PAGE_SIZE
        start = self._history_offset = max(0, min(self._history_offset, last_page))
        end = min(start + HISTORY_PAGE_SIZE, count)
        self.history_range.setText(f"{start + 1}–{end} of {count}" if start + 1 < end else f"{end} of {count}")
        self.newer.setEnabled(start > 0)
        self.older.setEnabled(end < count)
        self.history_rows.addWidget(HistoryTable(self.session, self._history[start:end], self._confirm_delete))

    def _set_wrist_distance(self, value):
        try:
            overlay_xr.write_max_dist(value)
        except (OSError, ValueError):
            self.wrist_note.setText("Could not save the hide distance. Check file permissions.")
            set_tone(self.wrist_note, "error")
            self._show_value(self.wrist_distance, overlay_xr.read_max_dist())
        else:
            self.wrist_note.setText("Distance from your hand to your headset.")
            set_tone(self.wrist_note, "muted")

    def _refresh_setup(self):
        if not self.wrist_distance.hasFocus():
            self._show_value(self.wrist_distance, overlay_xr.read_max_dist())
        for key, (state, detail) in self.check_labels.items():
            check = self._checks.get(key)
            if check is None:
                state.setText("Unknown" if self._setup_failed else "Checking…")
                set_tone(state, "muted")
                detail.clear()
            else:
                ready, reason = check[:2]
                action = check.action if isinstance(check, LayerStatus) else None
                state.setText(LAYER_ACTIONS[action][0] if action else "Ready" if ready else "Needs attention")
                set_tone(state, "good" if ready and not action else "notice")
                detail.setText(reason)
        receiver = self._checks.get("receiver")
        identify = isinstance(receiver, ReceiverStatus)
        self.identify_button.setVisible(identify)
        self.identify_button.setEnabled(not self.session.active and self.room_process is None and self._job is None)
        if identify:
            choices = receiver.choices
            if self.room_process is not None:
                note = "Finish calibration before identifying a device."
            elif self.session.active:
                note = "Stop the session to identify a USB device."
            elif len(choices.selected) < len(choices.unknown):
                note = "KAT Walk found another device." if receiver.ready else ""
                if receiver.ready and len(choices.unknown) == len(choices.available) == 1:
                    note += f" Is it your {PARTS[choices.available[0]].lower()}?"
            else:
                note = "Saved for this treadmill · " + ", ".join(PARTS[r] for r in choices.selected.values())
            self.device_note.setText(note)
        self.device_note.setVisible(identify and bool(self.device_note.text()))
        for key, control in self.setup_controls.items():
            check = self._checks.get(key)
            if isinstance(check, LayerStatus):
                control.setVisible(check.action is not None)
                if check.action:
                    control.setText(LAYER_ACTIONS[check.action][1])
            else:
                control.setVisible(check is not None and not check[0])
            control.setEnabled(not self.session.active and self._job is None)
        self.access_help.setVisible(self.setup_controls["access"].isVisibleTo(self.pages.widget(3)))
        show_build = self.setup_controls["layer"].isVisibleTo(self.pages.widget(3))
        self.layer_help.setVisible(show_build)
        self.container_field.setVisible(show_build)
        self.check_again.setEnabled(self._job is None)
        self.setup_feedback.setText(self._setup_failed or self._setup_notice)
        set_tone(self.setup_feedback, "error" if self._setup_failed else "notice")
        self.setup_feedback.setVisible(bool(self.setup_feedback.text()))
        self.capture_button.setEnabled(not self._setup_mutating)
        self.capture_info.setText(capture_result(self.session.capture))
        self.capture_info.setVisible(bool(self.capture_info.text()))
        if self.capture_dialog.isVisible():
            self.capture_dialog.refresh()

    def toggle_session(self):
        if self.room_process is not None:
            return
        if self.session.sensor_only:
            self.session.cancel_capture()
        elif self.session.active:
            self.session.stop()
        elif all(self._checks.get(key, (False, ""))[0] for key in SETUP_NAMES):
            self.session.start()
        else:
            self.open_page(3)

    @staticmethod
    def _show_value(control, value):
        with QSignalBlocker(control):
            control.setValue(value)

    def recenter(self):
        self.recenter_feedback.setText("Recentering…")
        self.session.recenter()

    def _calibration_blocker(self):
        if self.room_process is not None:
            return "Calibration in progress."
        if self._setup_mutating:
            return "Wait for Setup to finish."
        session = self.session
        if session.active:
            if session.phase == "stopping":
                return "Waiting for the session to stop."
            if session.sensor_only or session.capture["active"]:
                return "Finish motion capture first."
            if session.state.get("game_connected"):
                return "Close the game to calibrate."
            if session.phase != "running" or not session.state.get("connected"):
                return "Check sensor tracking on Live."
        if self.wivrn.opted_in:
            state = self.wivrn.headset_state
            if state == "checking":
                return "Checking the WiVRn headset…"
            if state == "stopped":
                return "WiVRn isn’t running. Open WiVRn from Live." if self.wivrn.command else "Start WiVRn."
            if state == "waiting":
                return "Connect in WiVRn on your headset."
            if state != "connected":
                return "Couldn’t check the headset. Check WiVRn on Live."
        layer = self._checks.get("layer")
        if layer is None:
            return "Check device access and OpenXR in Setup." if self._setup_failed else "Checking Setup…"
        if layer.custom:
            return "Calibration requires the KAT Walk OpenXR layer from Setup."
        if layer.action:
            return f"Go to Setup and choose {LAYER_ACTIONS[layer.action][1]} for OpenXR."
        if not layer.ready:
            return "Check the OpenXR layer in Setup."
        if not session.active:
            if not self._checks["receiver"][0]:
                return "Connect the treadmill and switch on the base."
            if not self._checks["access"][0]:
                return "Check device permissions in Setup."
        return ""

    def start_room(self):
        if self._checking_room or self._calibration_blocker():
            return
        if self.wivrn.opted_in:
            # The headset may have disconnected since the last periodic check.
            self._checking_room = True
            self.wivrn.check(fresh=True)
            self.refresh()
            return
        self._launch_room()

    def _headset_checked(self):
        requested, self._checking_room = self._checking_room, False
        if self.pages.currentIndex() != 1 or not self.isVisible() or self.isMinimized():
            return
        if requested and not self._closing and not self._calibration_blocker():
            self._launch_room()
        else:
            self.refresh()

    def _launch_room(self):
        self.room_note.hide()
        dialog = self._room_dialog = QDialog(self)
        dialog.setWindowTitle("KAT Walk")
        dialog.setMinimumWidth(360)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)
        section(layout, "VR calibration", "Put on your headset and point with the right controller.")
        cancel = button("Cancel calibration", dialog.reject)
        layout.addWidget(cancel, alignment=Qt.AlignmentFlag.AlignRight)
        dialog.rejected.connect(self._cancel_room)
        dialog.open()
        room.launch(self)
        self.refresh()

    def _cancel_room(self):
        if self.room_process is not None:
            self.centralWidget().setEnabled(False)
            child = self.room_process
            child.setProperty("cancelling", True)
            child.terminate()
            # Allow the receiver's five-second device sleep handshake. A
            # blocked xrWaitFrame can prevent Python from seeing SIGTERM.
            QTimer.singleShot(10000, lambda: child.kill() if self.room_process is child else None)

    def room_finished(self, message):
        if self._room_dialog is not None:
            self._room_dialog.accept()
            self._room_dialog.deleteLater()
            self._room_dialog = None
        self.centralWidget().setEnabled(True)
        self.room_note.setText(message)
        self.room_note.show()
        self.refresh()

    def new_profile(self, *, edit_target):
        dialog = QDialog(self)
        dialog.setWindowTitle("Save Profile As")
        layout = QVBoxLayout(dialog)
        title = text_label("Profile name")
        field = QLineEdit()
        field.setAccessibleName("Profile name")
        title.setBuddy(field)
        layout.addWidget(title)
        layout.addWidget(field)
        layout.addWidget(text_label("Copies the multiplier and button with sprint off. "
                                    "Personal calibration stays shared.", tone="muted", wrap=True))
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        save = buttons.button(QDialogButtonBox.StandardButton.Save)
        save.setEnabled(False)
        field.textChanged.connect(
            lambda name: save.setEnabled(bool(name.strip()) and name.strip() not in self.session.profiles)
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        field.setFocus()
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.session.save_profile(field.text().strip(), edit_target=edit_target)

    def remove_profile(self, *, edit_target):
        name = self.session.profile
        response = QMessageBox.question(
            self, "Delete Profile", f'Delete the profile "{name}"?',
            QMessageBox.StandardButton.Cancel | QMessageBox.StandardButton.Yes,
            QMessageBox.StandardButton.Cancel,
        )
        if response == QMessageBox.StandardButton.Yes:
            self.session.delete_profile(name, edit_target=edit_target)

    def present(self):
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.raise_()
        self.activateWindow()

    def quit(self):
        if self.capture_dialog.isVisible():
            self.capture_dialog.reject()
        self._closing = True
        self._cancel_room()
        if self.session.active:
            self.open_page(0)
            if self.session.phase != "stopping":
                self.session.stop()
        self.refresh()

    def closeEvent(self, event):
        self._checking_room = False
        if self.room_process is not None:
            self._cancel_room()
            event.ignore()
            if self.session.active and not self._closing:
                self.hide()
            else:
                self._closing = True
            return
        if self.capture_dialog.isVisible():
            self.capture_dialog.reject()
        if self.session.active and not self._closing:
            event.ignore()
            self._closing = self.session.sensor_only
            self.hide()
        elif self.session.active or self._job is not None:
            event.ignore()
            self._closing = True
        else:
            event.accept()
            QApplication.instance().quit()


def main() -> int:
    from . import desktop_setup
    from .desktop_session import Session

    app = QApplication(sys.argv)
    app.setApplicationName("KAT Walk")
    app.setDesktopFileName("katwalk-linux")
    app.setQuitOnLastWindowClosed(False)
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    load_fonts()
    base_font = font()
    base_font.setPointSizeF(max(10.5, base_font.pointSizeF()))
    app.setFont(base_font)
    app.setWindowIcon(QIcon(str(ICON)))

    try:
        instance = Instance()
        if not instance.acquire():
            return 0
    except OSError as error:
        QMessageBox.critical(None, "Could Not Open KAT Walk", str(error))
        return 1
    try:
        window = DesktopWindow(Session(), desktop_setup)
        instance.requested.connect(window.present)
        app.aboutToQuit.connect(window.session.shutdown)
        for signum in (signal.SIGINT, signal.SIGTERM):
            signal.signal(signum, lambda *_: QTimer.singleShot(0, window.quit))
        window.present()
        return app.exec()
    finally:
        instance.release()


if __name__ == "__main__":
    raise SystemExit(main())

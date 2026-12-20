"""Build launcher values and Steam launch options from the same settings."""

import math
import shlex

from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QTextOption
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFrame, QHBoxLayout, QLineEdit,
    QPushButton, QTextEdit, QVBoxLayout, QWidget,
)

from .desktop_ui import font, set_tone, text_label
from .desktop_wivrn import LaunchStatus

IMPORT_VAR = "PRESSURE_VESSEL_IMPORT_OPENXR_1_RUNTIMES"
PATH_VAR = "PRESSURE_VESSEL_FILESYSTEMS_RW"
OVERRIDE = "VR_OVERRIDE"


def game_environment(existing, recommendation=""):
    # Treat the D-Bus string as data. Never forward arbitrary launch arguments.
    values = {IMPORT_VAR: "1", PATH_VAR: ""}
    paths = existing.strip().split(":")
    for token in shlex.split(recommendation):
        if token in ("%command%", IMPORT_VAR + "=1"):
            continue
        key, _, value = token.partition("=")
        if key not in (PATH_VAR, OVERRIDE) or not value.startswith("/") or "%command%" in value:
            raise ValueError("Unsupported runtime option")
        if key == PATH_VAR:
            paths.extend(value.split(":"))
        else:
            values[key] = value
    paths.append("/tmp/katwalk")
    values[PATH_VAR] = ":".join(dict.fromkeys(path for path in paths if path))
    return values


def steam_options(values):
    return " ".join(f"{key}={shlex.quote(value)}" for key, value in values.items()) + " %command%"


class OutputRow(QWidget):
    def __init__(self, name, copied, steam=False):
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.field = QTextEdit()
        self.field.setObjectName("environmentKey")
        self.field.setReadOnly(True)
        self.field.setFont(font(0.9, mono=True))
        self.field.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.field.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.field.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.field.setAccessibleName(name)
        self.field.document().documentLayout().documentSizeChanged.connect(
            lambda size: self.field.setFixedHeight(math.ceil(size.height()) + 4)
        )
        layout.addWidget(self.field, 1)
        self.copy = QPushButton("Copy" if steam else "Copy Value")
        self.copy.setAccessibleName("Copy Steam launch options" if steam else f"Copy value for {name}")
        self.copy.clicked.connect(lambda: copied(name))
        layout.addWidget(self.copy)
        self.name = name
        self.steam = steam

    def show_value(self, value):
        text = value if self.steam else f"{self.name}\n{value}"
        if self.field.toPlainText() != text:
            self.field.setPlainText(text)


class GameEnvironment(QFrame):
    def __init__(self, wivrn, settings: QSettings):
        super().__init__()
        self.setObjectName("panel")
        self.wivrn = wivrn
        self.settings = settings
        self.recommendation = LaunchStatus.CHECKING
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 15, 18, 15)
        layout.setSpacing(9)
        layout.addWidget(text_label("Game environment", scale=1.32, bold=True))
        layout.addWidget(text_label(
            "For Proton games using the Steam Linux Runtime. Native OpenXR games need no extra settings.",
            tone="muted", wrap=True))
        self.enabled_box = QCheckBox("Use WiVRn")
        self.enabled_box.setToolTip("Show headset status on Live and include WiVRn game settings.")
        self.enabled_box.setChecked(self.settings.value("wivrn", False, type=bool))
        self.enabled_box.toggled.connect(self._toggle)
        layout.addWidget(self.enabled_box)
        self.runtime_status = text_label(wrap=True)
        layout.addWidget(self.runtime_status)
        self.paths = QLineEdit()
        self.paths.setAccessibleName("Existing value of " + PATH_VAR)
        self.paths.setPlaceholderText("Existing paths, separated by colons (optional)")
        self.paths.textChanged.connect(self._refresh)
        layout.addWidget(self.paths)
        self.format = QComboBox()
        self.format.setAccessibleName("Launcher format")
        self.format.addItems(["Environment variables", "Steam launch options"])
        self.format.currentIndexChanged.connect(self._refresh)
        layout.addWidget(self.format)
        self.rows = {key: OutputRow(key, self._copy, key == "Steam")
                     for key in (IMPORT_VAR, PATH_VAR, OVERRIDE, "Steam")}
        for row in self.rows.values():
            layout.addWidget(row)
        self.notice = text_label(tone="good", wrap=True)
        layout.addWidget(self.notice)
        self.wivrn.environment.connect(self._received)
        self.wivrn.set_opted_in(self.enabled_box.isChecked())
        self._refresh()

    def _toggle(self, enabled):
        self.settings.setValue("wivrn", enabled)
        self.wivrn.set_opted_in(enabled)
        self.recommendation = LaunchStatus.CHECKING
        self._refresh()
        if enabled:
            self.wivrn.check(setup=True)

    def _received(self, result: str | LaunchStatus):
        if self.enabled_box.isChecked() and self.recommendation != result:
            self.recommendation = result
            self._refresh()

    def _refresh(self):
        result = self.recommendation
        try:
            self.values = game_environment(self.paths.text(), result if isinstance(result, str) else "")
        except ValueError:
            self.values = game_environment(self.paths.text())
            result = LaunchStatus.UNAVAILABLE
        if isinstance(result, LaunchStatus):
            self.runtime_status.setText(result.value)
            set_tone(self.runtime_status, "muted" if result is LaunchStatus.CHECKING else "notice")
        else:
            self.runtime_status.setText("WiVRn settings included")
            set_tone(self.runtime_status, "good")
        self.runtime_status.setVisible(self.enabled_box.isChecked())
        self.values["Steam"] = steam_options(self.values)
        steam = self.format.currentIndex() == 1
        for key, row in self.rows.items():
            row.setVisible(key in self.values and row.steam == steam)
            row.show_value(self.values.get(key, ""))
        self.notice.hide()

    def _copy(self, name):
        QApplication.clipboard().setText(self.values[name])
        self.notice.setText("Launch options copied." if name == "Steam" else "Value copied.")
        self.notice.show()

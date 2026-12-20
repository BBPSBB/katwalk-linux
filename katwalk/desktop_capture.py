"""Guided capture opened from Setup. Timing and recording belong to Session."""

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QGridLayout, QHBoxLayout, QProgressBar, QPushButton, QScrollArea,
    QSpinBox, QVBoxLayout, QWidget,
)

from .capture import ACTIONS
from .desktop_ui import clock_text, font, set_tone, text_label, value_text


def capture_result(capture):
    if capture["phase"] not in ("done", "interrupted"):
        return ""
    message = capture["message"]
    if capture["file"]:
        label = "Recording" if capture["phase"] == "done" else "Partial recording"
        return f"{message}\n{label} · {capture['count']} frames\n{capture['file']}".strip()
    return message or "No frames recorded."


class CaptureDialog(QDialog):
    def __init__(self, session, parent):
        super().__init__(parent)
        self.session = session
        self.setWindowTitle("Motion Capture")
        self.resize(690, 590)
        body = QVBoxLayout(self)
        body.setContentsMargins(22, 18, 22, 18)
        body.setSpacing(12)
        self.title = text_label("Motion Capture", bold=True, scale=1.65, wrap=True)
        self.mode = text_label(tone="muted", wrap=True)
        body.addWidget(self.title)
        body.addWidget(self.mode)
        self.result_label = text_label(wrap=True)
        self.result_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse |
                                                   Qt.TextInteractionFlag.TextSelectableByKeyboard)
        body.addWidget(self.result_label)

        self.sequence = QScrollArea()
        self.sequence.setWidgetResizable(True)
        self.sequence.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        steps = QWidget()
        steps.setObjectName("page")
        rows = QGridLayout(steps)
        rows.setContentsMargins(14, 14, 14, 14)
        rows.setSpacing(10)
        rows.setColumnStretch(1, 1)
        for i, action in enumerate(ACTIONS, 1):
            rows.addWidget(text_label(f"{i:02}", mono=True, tone="good"), i, 0)
            rows.addWidget(text_label(action.title, bold=True, wrap=True), i, 1)
            rows.addWidget(text_label(f"{action.seconds} s", mono=True, tone="muted"), i, 2,
                           Qt.AlignmentFlag.AlignRight)
        self.sequence.setWidget(steps)
        self.sequence.setAccessibleName("Movement sequence")
        body.addWidget(self.sequence, 1)

        self.stage = QWidget()
        layout = QVBoxLayout(self.stage)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addStretch()
        self.prompt = text_label(bold=True, wrap=True)
        self.instructions = text_label(scale=1.2, wrap=True)
        self.timer = text_label(tone="good")
        for label in (self.prompt, self.instructions, self.timer):
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(label)
        layout.addStretch()
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(5)
        self.progress.setRange(0, len(ACTIONS))
        self.progress.setAccessibleName("Movement number")
        layout.addWidget(self.progress)
        self.readings = text_label(mono=True, scale=0.93, wrap=True)
        self.frames = text_label(mono=True, scale=0.93, tone="muted", wrap=True)
        layout.addWidget(self.readings)
        layout.addWidget(self.frames)
        body.addWidget(self.stage, 1)

        self.delay = QWidget()
        controls = QHBoxLayout(self.delay)
        controls.setContentsMargins(0, 0, 0, 0)
        label = text_label("Countdown before first movement", wrap=True)
        self.lead = QSpinBox()
        self.lead.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.lead.setRange(5, 600)
        self.lead.setValue(45)
        self.lead.setSuffix(" s")
        label.setBuddy(self.lead)
        controls.addWidget(label, 1)
        controls.addWidget(self.lead)
        body.addWidget(self.delay)

        actions = QHBoxLayout()
        self.close_button = QPushButton("Close")
        self.close_button.clicked.connect(self.reject)
        self.start = QPushButton("Start Capture")
        self.start.setObjectName("primary")
        self.start.clicked.connect(lambda: self.session.start_capture(self.lead.value()))
        self.skip = QPushButton("Skip Phase")
        self.skip.clicked.connect(self.session.skip_capture)
        self.end = QPushButton("End Capture")
        self.end.setObjectName("danger")
        self.end.clicked.connect(self.session.cancel_capture)
        actions.addStretch()
        for button in (self.close_button, self.start, self.skip, self.end):
            button.setAutoDefault(False)
            actions.addWidget(button)
        body.addLayout(actions)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        compact = event.size().height() < 500 or event.size().width() < 550
        self.prompt.setFont(font(1.7 if compact else 2.45, bold=True))
        self.timer.setFont(font(3.2 if compact else 5.2, mono=True, bold=True))

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()

    def reject(self):
        if self.session.capture["active"]:
            self.session.cancel_capture()
        super().reject()

    def refresh(self):
        capture = self.session.capture
        active = capture["active"]
        phase = capture["phase"]
        self.stage.setVisible(active)
        self.end.setVisible(active)
        self.skip.setVisible(active)
        self.sequence.setVisible(not active)
        self.delay.setVisible(not active)
        self.start.setVisible(not active)
        self.close_button.setVisible(not active)
        self.result_label.setVisible(not active and phase in ("interrupted", "done"))
        if not active:
            self.title.setText("Capture Complete" if phase == "done" else "Motion Capture")
            self.result_label.setText(capture_result(capture))
            set_tone(self.result_label, "notice" if phase == "interrupted" else "good")
            self.start.setText("Record Again" if phase == "done" else "Start Capture")
            play = self.session.active and not self.session.sensor_only
            ready = all(self.parent()._checks.get(k, (False,))[0] for k in ("receiver", "access"))
            self.start.setEnabled((play and self.session.phase == "running")
                                  or (not self.session.active and ready))
            if self.session.phase == "stopping":
                self.mode.setText("Waiting for the treadmill to stop…")
            elif play:
                self.mode.setText("Record during play. Your movements still reach the game.")
            elif ready:
                self.mode.setText("Sensor only. No game output or play history. "
                                  "The countdown starts once both shoes and the body sensor are streaming.")
            else:
                self.mode.setText("Check the treadmill connection and device permissions in Setup.")
            return

        state = self.session.state
        index = capture["index"]
        action = ACTIONS[index]
        timed = phase in ("lead", "ready", "recording", "rest")
        self.skip.setEnabled(timed)
        self.end.setEnabled(phase != "saving")
        self.mode.setText("Sensor only · Game output off" if self.session.sensor_only
                          else "Play session · Game output enabled")
        steps = phase in ("ready", "recording", "rest")
        self.progress.setVisible(steps)
        self.progress.setValue(index + 1)
        self.title.setText(f"Movement {index + 1} of {len(ACTIONS)}" if steps else "Motion Capture")
        prompt, detail = {
            "waiting": ("Waiting for sensors", state.get("status") or "Wake both shoes and the body sensor."),
            "lead": ("Strap in", "First movement · " + ACTIONS[0].title),
            "ready": ("Get ready", action.title),
            "recording": (action.title, action.detail),
            "rest": ("Rest", "Up next · " + action.title),
            "saving": ("Saving recording…", ""),
        }[phase]
        self.prompt.setText(prompt)
        self.instructions.setText(detail)
        self.timer.setText(clock_text(capture["seconds"]) if timed else "")
        self.timer.setVisible(timed)
        self.timer.setAccessibleName(f"{capture['seconds']} seconds remaining")
        if state.get("connected"):
            self.readings.setText(
                f"{value_text(state.get('speed'), 2)} km/h  ·  {value_text(state.get('heading'))}°"
                f"  ·  L {state.get('footL', '–')}  R {state.get('footR', '–')}"
            )
        else:
            self.readings.setText("Waiting for sensor data")
        recording = phase == "recording"
        summary = f"{capture['count']} frames"
        if capture["file"]:
            summary += "  ·  " + Path(capture["file"]).name
        self.frames.setText(("Recording  ·  " if recording else "") + summary)
        set_tone(self.frames, "good" if recording else "muted")

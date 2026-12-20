"""Identify only the KAT USB devices that automatic detection missed."""

from PySide6.QtWidgets import QComboBox, QDialog, QDialogButtonBox, QVBoxLayout

from .desktop_ui import text_label


PARTS = {"receiver": "Receiver", "seat": "Seat", "armband": "Armband"}


class IdentifyDialog(QDialog):
    def __init__(self, parent, choices):
        super().__init__(parent)
        self.choices = choices
        self.pickers = {}
        self.setWindowTitle("Identify device")
        body = QVBoxLayout(self)
        body.setContentsMargins(22, 18, 22, 18)
        body.setSpacing(12)
        question = "Which part is this?" if len(choices.unknown) == 1 else "Which parts are these?"
        if len(choices.unknown) == len(choices.available) == 1:
            question = f"Is this your {PARTS[choices.available[0]].lower()}?"
        body.addWidget(text_label(question, scale=1.45, bold=True, wrap=True))
        hint = ("If you’re unsure, leave it unassigned." if len(choices.unknown) == 1
                else "Leave any part you’re unsure about unassigned.")
        if "receiver" in choices.available:
            hint = "The receiver connects both shoes and the direction sensor. " + hint
        body.addWidget(text_label(hint, tone="muted", wrap=True))
        for device in choices.unknown:
            name = device.name or "KAT USB device"
            title = text_label(name, bold=True, wrap=True)
            body.addWidget(title)
            detail = f"USB {device.pid}"
            if len(choices.unknown) > 1:
                detail += f"  ·  {device.serial or device.path}"
            body.addWidget(text_label(detail, mono=True, scale=0.93, tone="muted", wrap=True))
            picker = QComboBox()
            picker.setAccessibleName(f"Identify {name}, {detail}")
            title.setBuddy(picker)
            picker.addItem("Leave unassigned", "")
            for role in choices.available:
                picker.addItem(PARTS[role], role)
            picker.setCurrentIndex(picker.findData(choices.selected.get(device.path, "")))
            picker.currentIndexChanged.connect(self.validate)
            self.pickers[device.path] = picker
            body.addWidget(picker)
        self.message = text_label(tone="error", wrap=True)
        body.addWidget(self.message)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        self.save = buttons.button(QDialogButtonBox.StandardButton.Save)
        self.save.setObjectName("primary")
        buttons.accepted.connect(self.apply)
        buttons.rejected.connect(self.reject)
        body.addWidget(buttons)
        self.validate()
        width = min(parent.width(), 460)
        self.resize(width, body.totalHeightForWidth(width))

    def selection(self):
        return {path: box.currentData() for path, box in self.pickers.items() if box.currentData()}

    def validate(self):
        selected = self.selection()
        duplicate = len(set(selected.values())) != len(selected)
        self.message.setText("Choose each part only once." if duplicate else "")
        self.message.setVisible(duplicate)
        self.save.setEnabled(not duplicate and selected != self.choices.selected)
        if self.isVisible():
            self.resize(self.width(), self.layout().totalHeightForWidth(self.width()))

    def apply(self):
        if self.parent().session.active or self.parent().room_process is not None:
            self.reject()
            return
        try:
            self.parent().setup.identify_devices(self.choices, self.selection())
        except (OSError, ValueError) as error:
            self.message.setText(f"Couldn’t save. {error}")
            self.message.show()
            self.resize(self.width(), self.layout().totalHeightForWidth(self.width()))
            return
        self.accept()

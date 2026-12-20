"""Live treadmill contribution and filter previews for the Tuning page."""

from math import cos, hypot, radians, sin

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF, QRadialGradient
from PySide6.QtWidgets import QBoxLayout, QVBoxLayout, QWidget

from .desktop_ui import ACCENT, MUTED, set_tone, stick_magnitude, text_label
from .tuning import DIR_TRUST, LIMITS, SPRINT_BUTTONS


class StickPlot(QWidget):
    """The layer applies a radial deadzone before merging physical input."""

    def __init__(self):
        super().__init__()
        self.point = None
        self.setMinimumSize(118, 118)
        self.setAccessibleName("Virtual left stick position")

    def show_vector(self, stick):
        magnitude = stick_magnitude(stick)
        point = QPointF(stick[0], -stick[1]) if stick else None
        if magnitude == 0:
            point = QPointF()
        if point != self.point:
            self.point = point
            self.setAccessibleDescription(
                f"X {point.x():.2f}, Y {-point.y():.2f}" if point is not None else "No input"
            )
            self.update()
        return magnitude

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        center = QRectF(self.rect()).center()
        radius = min(center.x(), center.y()) - 11
        painter.translate(center)
        shade = QRadialGradient(QPointF(), radius)
        shade.setColorAt(0, QColor("#293722"))
        shade.setColorAt(1, QColor("#101610"))
        painter.setBrush(shade)
        painter.setPen(QPen(QColor("#748367"), 1.3))
        painter.drawEllipse(QPointF(), radius, radius)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor("#405036"), 1))
        painter.drawEllipse(QPointF(), radius * 0.5, radius * 0.5)
        for deg in range(0, 360, 10):
            unit = QPointF(cos(radians(deg)), sin(radians(deg)))
            if deg % 90 == 0:
                painter.drawLine(QPointF(), unit * radius)
            painter.drawLine(unit * (radius - (8 if deg % 30 == 0 else 4)), unit * radius)
        if self.point is None:
            return
        tip = self.point * radius
        painter.setPen(QPen(QColor(ACCENT), 2))
        painter.drawLine(QPointF(), tip)
        painter.setBrush(QColor("#607238"))
        painter.drawEllipse(tip, 8, 8)
        painter.setBrush(QColor(ACCENT))
        painter.drawEllipse(tip, 3, 3)


class SlipMeter(QWidget):
    """Show the low end of the sensor range where the two filters operate."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(20)
        self.setAccessibleName("Shoe motion with movement and direction thresholds")
        self.setToolTip("The first mark lets small steps through. Past the second, "
                        "your shoes can change the direction of travel.")
        self.slip = self.threshold = None

    def show_sample(self, slip, threshold):
        if (slip, threshold) != (self.slip, self.threshold):
            self.slip, self.threshold = slip, threshold
            self.update()

    def paintEvent(self, _event):
        if self.threshold is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        width = self.width() - 6
        limit = max(LIMITS["deadzone"][1] * 2, self.threshold * DIR_TRUST)

        def x(value):
            return 3 + width * min(1, max(0, value / limit))

        painter.fillRect(QRectF(3, 7, width, 6), QColor("#394335"))
        if self.slip is not None:
            painter.fillRect(QRectF(3, 7, x(self.slip) - 3, 6), QColor(ACCENT))
        for value, height in ((self.threshold, 6), (self.threshold * DIR_TRUST, 9)):
            marker = x(value)
            painter.fillRect(QRectF(marker - 2, 10 - height, 4, height * 2), QColor("#111410"))
            painter.fillRect(QRectF(marker - 1, 10 - height, 2, height * 2), QColor("#edf1e8"))


class SmoothingPlot(QWidget):
    """Slip filter step response, before acceleration limiting."""

    def __init__(self):
        super().__init__()
        self.setFixedSize(72, 34)
        self.weight = 0.0
        self.setAccessibleName("Smoothing response to a sudden change in shoe speed")

    def set_weight(self, weight):
        if self.weight != weight:
            self.weight = weight
            self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(MUTED), 1, Qt.PenStyle.DotLine))
        painter.drawPolyline(QPolygonF([QPointF(1, 31), QPointF(7, 31),
                                        QPointF(7, 3), QPointF(70, 3)]))
        painter.setPen(QPen(QColor(ACCENT), 2))
        painter.drawPolyline(QPolygonF([
            QPointF(7 + i * 3, 3 + 28 * (1 - self.weight) ** i) for i in range(22)
        ]))


class TreadmillPreview(QWidget):
    def __init__(self):
        super().__init__()
        self.plot = StickPlot()
        self.percent = text_label(scale=2.65, bold=True)
        self.speed = text_label(mono=True)
        self.request = text_label(tone="muted", wrap=True)
        self.status = text_label(tone="muted", wrap=True)
        self.arrangement = QBoxLayout(QBoxLayout.Direction.TopToBottom, self)
        self.arrangement.setContentsMargins(0, 0, 0, 0)
        self.arrangement.addWidget(self.plot, 1)
        numbers = QVBoxLayout()
        numbers.setSpacing(3)
        for label in (self.percent, self.speed, self.request, self.status):
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            numbers.addWidget(label)
        self.arrangement.addLayout(numbers)

    def show_session(self, session, button):
        state = session.state if session.state.get("connected") and session.phase == "running" else {}
        magnitude = self.plot.show_vector(state.get("stick"))
        self.percent.setText(f"{magnitude:.0%}" if magnitude is not None else "–")
        self.speed.setText(self.locale().toString(float(state["speed"]), "f", 2) + " km/h"
                           if "speed" in state else "– km/h")
        if not session.active:
            status = "Start a session on Live to see readings."
        elif session.sensor_only:
            status = "Sensor only · Game output off"
        elif not state:
            status = "Waiting for sensors"
        elif not state.get("output_ready"):
            status = "Game output unavailable"
        else:
            status = "Treadmill input only"
        self.status.setText(status)
        sample_button = state.get("params", {}).get("sprint_button", button)
        held = (button and button == sample_button and state.get("sprinting")
                and not session.sensor_only and state.get("output_ready"))
        request = "No sprint request" if button else "Automatic sprint off"
        self.request.setText(f"Requesting {SPRINT_BUTTONS[button]}" if held else request)
        set_tone(self.request, "good" if held else "muted")
        return max((hypot(*state["foot" + side]) for side in "LR"
                    if state.get("grounded" + side) and state.get("foot" + side)),
                   default=0 if state else None)

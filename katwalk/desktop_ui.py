"""Visual components for the native Katwalk desktop window."""

from collections import deque
from math import cos, hypot, radians, sin
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QRadialGradient,
)
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QVBoxLayout, QWidget

ACCENT = "#d9f85b"
MUTED = "#a9b0a5"
INK = "#edf1e8"
DISPLAY_FONT = "Space Grotesk"
MONO_FONT = "IBM Plex Mono"

STYLE = """
QMainWindow, QWidget#root, QScrollArea, QWidget#page { background: #111410; }
QWidget { color: #edf1e8; }
QFrame#top { background: #181c17; border-bottom: 1px solid #30372b; }
QFrame#instrument { background: #181d16; border: 1px solid #33402b; border-radius: 12px; }
QFrame#readouts { background: #1a1f18; border: 1px solid #333b2f; border-radius: 12px; }
QFrame#panel { background: #181c17; border: 1px solid #30372b; border-radius: 10px; }
QFrame#line { background: #333b2f; }
QPushButton, QComboBox, QDoubleSpinBox, QSpinBox, QLineEdit {
    background: #252b22; border: 1px solid #3b4735; border-radius: 6px; padding: 8px 12px;
}
QComboBox { combobox-popup: 0; }
QComboBox QAbstractItemView {
    background: #252b22; color: #edf1e8; border: 1px solid #667653;
    selection-background-color: #3d4d2b; selection-color: #edf9c3;
}
QToolTip {
    background: #252b22; color: #edf1e8; border: 1px solid #667653; padding: 4px 7px;
}
QPushButton:hover, QComboBox:hover { background: #303a29; border-color: #667653; }
QPushButton:focus, QComboBox:focus, QDoubleSpinBox:focus, QSpinBox:focus, QLineEdit:focus {
    border: 1px solid #d9f85b;
}
QPushButton:disabled { background: #20261e; color: #899385; border-color: #343c30; }
QPushButton#primary {
    background: #d9f85b; color: #1b240a; border: 1px solid #d9f85b;
    padding: 10px 20px; font-weight: 700;
}
QPushButton#primary:hover { background: #e7ff8c; }
QPushButton#primary:focus { border: 1px solid #1b240a; background: #e7ff8c; }
QPushButton#primary:disabled { background: #2a3224; color: #adb6a6; border-color: #414d36; }
QPushButton#nav { background: transparent; padding: 9px 13px; border: 1px solid transparent; }
QPushButton#nav:hover { background: #293125; }
QPushButton#nav:checked { background: #2c3822; color: #e1fb85; }
QPushButton#nav:focus { border: 1px solid #d9f85b; }
QPushButton#viewToggle { padding: 4px 9px; }
QPushButton#danger { color: #ffc0af; }
QPushButton#timeline { background: transparent; padding: 6px; border-color: transparent; color: #d9f85b; }
QPushButton#timeline:hover { background: #303a29; }
QPushButton#timeline:focus { border-color: #d9f85b; }
QPushButton#deleteSession { background: transparent; padding: 7px; border-color: transparent; }
QPushButton#deleteSession:hover { background: #402923; border-color: #78463b; }
QPushButton#deleteSession:focus { border-color: #d9f85b; }
QTextEdit#environmentKey { background: transparent; border: 1px solid transparent; }
QTextEdit#environmentKey:focus { border-color: #d9f85b; }
QSlider { min-height: 23px; }
QSlider::groove:horizontal { height: 5px; background: #394335; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #9fb44c; border-radius: 2px; }
QSlider::handle:horizontal {
    background: #d9f85b; width: 15px; margin: -5px 0; border-radius: 7px;
}
QSlider::handle:horizontal:focus { background: #efffb3; border: 1px solid #111410; }
QSlider::handle:horizontal:disabled { background: #66745f; }
QProgressBar { background: #394335; border: 0; border-radius: 2px; }
QProgressBar::chunk { background: #a4bd51; border-radius: 2px; }
QLabel[tone="muted"] { color: #a9b0a5; }
QLabel[tone="speed"] { color: #d9f85b; }
QLabel[tone="pulse"] { color: #ffc0af; }
QLabel[tone="good"] { color: #dcf878; }
QLabel[tone="notice"] { color: #f1c48b; }
QLabel[tone="error"] { color: #ffc0af; }
QScrollArea { border: 0; }
QScrollBar:vertical { width: 10px; background: #181c17; margin: 0; }
QScrollBar::handle:vertical { background: #46513f; border-radius: 4px; min-height: 28px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QDialog, QMessageBox, QInputDialog { background: #181c17; }
QDialogButtonBox { dialogbuttonbox-buttons-have-icons: 0; }
"""


def load_fonts() -> None:
    home = Path(__file__).with_name("fonts")
    for filename in ("SpaceGrotesk[wght].ttf", "IBMPlexMono-Regular.ttf"):
        QFontDatabase.addApplicationFont(str(home / filename))


def font(scale: float = 1.0, *, mono: bool = False, bold: bool = False) -> QFont:
    result = QFont(QApplication.font())
    result.setFamilies([MONO_FONT if mono else DISPLAY_FONT, result.family()])
    result.setPointSizeF(max(1, result.pointSizeF()) * scale)
    result.setBold(bold)
    return result


def text_label(text: str = "", *, scale: float = 1.0, mono: bool = False,
               bold: bool = False, tone: str = "", wrap: bool = False) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setFont(font(scale, mono=mono, bold=bold))
    label.setWordWrap(wrap)
    label.setProperty("tone", tone)
    return label


def set_tone(label: QLabel, tone: str) -> None:
    if tone != label.property("tone"):
        label.setProperty("tone", tone)
        label.style().unpolish(label)
        label.style().polish(label)


def value_text(value, precision=0) -> str:
    return format(value, f".{precision}f") if value is not None else "–"


def relative_angle(angle, offset):
    return (angle - (offset or 0) + 180) % 360 - 180 if angle is not None else None


def stick_magnitude(stick):
    """Fraction of full deflection after the OpenXR layer's radial deadzone."""
    if not stick:
        return None
    magnitude = hypot(*stick)
    return 0.0 if magnitude < 0.05 else min(magnitude, 1.0)


def clock_text(value) -> str:
    if value is None:
        return "–"
    hours, seconds = divmod(max(0, int(value)), 3600)
    minutes, seconds = divmod(seconds, 60)
    if hours:
        return f"{hours:d}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


class MotionDish(QWidget):
    """Project the curved deck, top-level directions and each shoe's contact."""

    def __init__(self):
        super().__init__()
        self.state = {}
        self.setMinimumHeight(246)
        self.setAccessibleName("Treadmill direction and foot contact visualization")
        self.setAccessibleDescription("Angles and sensor states are also shown as text.")

    def show_state(self, state: dict) -> None:
        self.state = state
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.draw_dish(painter, QRectF(self.rect()), self.state)

    @staticmethod
    def draw_dish(painter: QPainter, viewport: QRectF, state: dict) -> None:
        painter.save()
        painter.translate(viewport.center())
        scale = min(viewport.width() / 550, viewport.height() / 259)
        painter.scale(scale, scale)
        live = bool(state.get("connected"))
        halo = QRadialGradient(QPointF(0, 0), 242)
        halo.setColorAt(0, QColor("#5f763c" if live else "#4b5c3a"))
        halo.setColorAt(0.62, QColor("#354329"))
        halo.setColorAt(1, QColor("#181d16"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.save()
        painter.translate(0, 27)
        painter.scale(1.13, 0.39)
        painter.setBrush(halo)
        painter.drawEllipse(QRectF(-242, -242, 484, 484))
        painter.restore()

        def surface(x: float, y: float) -> QPointF:
            height = 28 * (x * x + y * y)
            return QPointF(x * 234, y * 93 - height + 12)

        def rim(radius: float, offset=0.0) -> QPainterPath:
            points = [surface(radius * cos(radians(deg)), radius * sin(radians(deg)))
                      + QPointF(0, offset) for deg in range(0, 361, 4)]
            result = QPainterPath(points[0])
            for point in points[1:]:
                result.lineTo(point)
            result.closeSubpath()
            return result

        casing = QLinearGradient(0, -70, 0, 110)
        casing.setColorAt(0, QColor("#879571"))
        casing.setColorAt(0.76, QColor("#46533b"))
        casing.setColorAt(1, QColor("#222d1f"))
        painter.setBrush(casing)
        painter.setPen(QPen(QColor("#495442"), 1.3))
        painter.drawPath(rim(1.0, 20))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor("#748367"), 1.15))
        painter.drawPath(rim(1.0, 13))

        top = QLinearGradient(0, -139, 0, 100)
        top.setColorAt(0, QColor("#101710"))
        top.setColorAt(0.54, QColor("#273322"))
        top.setColorAt(1, QColor("#414d31"))
        painter.setBrush(top)
        painter.setPen(QPen(QColor("#a1af85" if live else "#7c896d"), 1.65))
        painter.drawPath(rim(1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for radius in (0.25, 0.47, 0.69, 0.89):
            painter.setPen(QPen(QColor("#54664a"), 1.0))
            painter.drawPath(rim(radius))
        for deg in range(0, 360, 15):
            angle = radians(deg)
            point = surface(cos(angle), sin(angle))
            start = surface(0.91 * cos(angle), 0.91 * sin(angle))
            painter.setPen(QPen(QColor("#82906c" if deg % 90 == 0 else "#54634a"), 1.1))
            painter.drawLine(start, point)
        painter.setPen(QPen(QColor("#536444"), 1.0, Qt.PenStyle.DashLine))
        painter.drawLine(surface(0, -0.89), surface(0, 0.89))
        painter.drawLine(surface(-0.88, 0), surface(0.88, 0))
        painter.setFont(font(0.88, mono=True, bold=True))
        painter.setPen(QColor("#b0bb9d"))
        painter.drawText(QRectF(-90, -134, 180, 19), Qt.AlignmentFlag.AlignCenter, "FORWARD")

        for side, x in (("L", -0.17), ("R", 0.17)):
            ground = state.get(f"grounded{side}") if live else None
            point = surface(x, 0.23)
            painter.save()
            painter.translate(point)
            if side == "R":
                painter.scale(-1, 1)
            painter.rotate(-12)
            shoe = QPainterPath(QPointF(-9, 15))
            shoe.cubicTo(-8, 11, -7, 9, -8, 5)
            shoe.cubicTo(-9, 0, -13, -5, -12, -12)
            shoe.cubicTo(-11, -21, 2, -24, 8, -15)
            shoe.cubicTo(12, -9, 8, -3, 5, 3)
            shoe.cubicTo(3, 9, 5, 12, 4, 17)
            shoe.cubicTo(3, 23, -10, 23, -9, 15)
            shoe.closeSubpath()
            edge = QColor(ACCENT if ground else "#94a08a" if live else "#768269")
            painter.setPen(QPen(edge, 1.45, Qt.PenStyle.SolidLine if ground else Qt.PenStyle.DashLine))
            painter.setBrush(QColor("#6a8240" if ground else "#233021"))
            painter.drawPath(shoe)
            painter.setPen(QPen(edge, 0.9))
            painter.drawLine(QPointF(-7, -9), QPointF(5, -9))
            painter.drawLine(QPointF(-6, -5), QPointF(4, -5))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(edge)
            painter.drawEllipse(QRectF(-4, 12, 4, 4))
            painter.restore()

        def direction(degrees: float, reach: float, color: str, width: float, dashed=False):
            angle = radians(degrees)
            center = surface(0, 0)
            if dashed:
                tip = surface(reach * sin(angle), -reach * cos(angle))
            else:
                # Project the rim first so half stick is halfway across the visible deck.
                edge = surface(sin(angle), -cos(angle))
                tip = center + (edge - center) * reach
            vector = tip - center
            length = hypot(vector.x(), vector.y())
            unit = vector / length
            perpendicular = QPointF(-unit.y(), unit.x())
            head = min(13, length * 0.8)
            base = tip - unit * head
            wing = perpendicular * min(5, head / 2)
            painter.setPen(QPen(QColor(color), width,
                                Qt.PenStyle.DashLine if dashed else Qt.PenStyle.SolidLine,
                                Qt.PenCapStyle.RoundCap))
            painter.drawLine(center, base)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(color))
            painter.drawPolygon(QPolygonF([tip, base + wing, base - wing]))

        if live:
            offset = state.get("cal_offset", 0)
            heading = relative_angle(state.get("heading"), offset)
            travel = relative_angle(state.get("direction"), offset)
            if heading is not None:
                direction(heading, 0.88, "#a9b4a1", 1.6, dashed=True)
            reach = stick_magnitude(state.get("stick"))
            if travel is not None and reach:
                direction(travel, reach, ACCENT, 3.2)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(ACCENT if reach else "#c1cdb3"))
            painter.drawEllipse(surface(0, 0), 4, 4)
        painter.restore()


class MotionDetails(QWidget):
    """Relative travel and optical input, sampled only while this view is open."""

    def __init__(self):
        super().__init__()
        self.trail = deque(maxlen=400)
        self.last = None
        self.state = {}
        self.setMinimumHeight(265)
        self.setAccessibleName("Relative movement trail, shoe sensors and game stick")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 3, 0, 6)
        self.trail_area = QWidget()
        self.trail_area.setMinimumHeight(105)
        layout.addWidget(self.trail_area, 3)
        self.legend = text_label("Relative travel", scale=0.93, tone="muted")
        self.legend.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.legend)
        self.pads = []
        self.readouts = []
        row = QHBoxLayout()
        for title in ("Left shoe", "Right shoe", "Game stick"):
            column = QVBoxLayout()
            column.setSpacing(2)
            pad = QWidget()
            pad.setMinimumHeight(65)
            column.addWidget(pad, 1)
            self.pads.append(pad)
            label = text_label(title, bold=True)
            value = text_label("–", scale=0.92, mono=True, wrap=True, tone="muted")
            for widget in (label, value):
                widget.setAlignment(Qt.AlignmentFlag.AlignCenter)
                column.addWidget(widget)
            self.readouts.append(value)
            row.addLayout(column, 1)
        layout.addLayout(row, 2)

    def hideEvent(self, event):
        self.show_state({})
        super().hideEvent(event)

    def show_state(self, state):
        now = monotonic()
        if (not state.get("connected") or self.last is None
                or state.get("recenter_seq") != self.state.get("recenter_seq")):
            self.trail.clear()
            self.last = now
        self.state = state if state.get("connected") else {}
        if self.state:
            if not self.trail:
                self.trail.append(QPointF())
            if state.get("moving"):
                angle = radians(relative_angle(state.get("direction"), state.get("cal_offset")) or 0)
                distance = min(now - self.last, 0.25) * state.get("speed", 0) * 32
                self.trail.append(self.trail[-1] + QPointF(sin(angle), -cos(angle)) * distance)
        self.last = now
        self.legend.setText("Relative travel" if self.state else "Waiting for live input")
        for label, key in zip(self.readouts, ("footL", "footR", "stick")):
            pair = self.state.get(key)
            digits = 2 if key == "stick" else 0
            label.setText("  ".join(value_text(n, digits) for n in pair) if pair else "–")
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        region = QRectF(self.trail_area.geometry())
        painter.save()
        painter.setClipRect(region)
        painter.fillRect(region, QColor("#111610"))
        center = region.center()
        offset = center - (self.trail[-1] if self.trail else QPointF())
        painter.setPen(QPen(QColor("#263024"), 1))
        for x in range(int(offset.x() % 32), self.width(), 32):
            painter.drawLine(x, 0, x, self.height())
        for y in range(int(offset.y() % 32), self.height(), 32):
            painter.drawLine(0, y, self.width(), y)
        if self.trail:
            painter.setPen(QPen(QColor("#8da853"), 2.5))
            painter.drawPolyline(QPolygonF([point + offset for point in self.trail]))
            painter.translate(center)
            painter.rotate(relative_angle(self.state.get("heading"), self.state.get("cal_offset")) or 0)
            painter.setPen(QPen(QColor("#efffb3"), 1))
            painter.setBrush(QColor(ACCENT))
            painter.drawPolygon(QPolygonF([QPointF(0, -13), QPointF(9, 9), QPointF(0, 5), QPointF(-9, 9)]))
        painter.restore()
        for pad, key in zip(self.pads, ("footL", "footR", "stick")):
            rect = QRectF(pad.geometry())
            center = rect.center()
            radius = min(rect.height(), rect.width()) / 2 - 6
            painter.setPen(QPen(QColor("#536444"), 1))
            painter.setBrush(QColor("#111610"))
            painter.drawEllipse(center, radius, radius)
            painter.drawLine(center - QPointF(radius, 0), center + QPointF(radius, 0))
            painter.drawLine(center - QPointF(0, radius), center + QPointF(0, radius))
            pair = self.state.get(key)
            if not pair:
                continue
            if key != "stick" and not self.state.get("grounded" + key[-1]):
                painter.setPen(QColor(MUTED))
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, "Air")
                continue
            limit = 1 if key == "stick" else 600
            x, y = (min(1, max(-1, n / limit)) for n in pair)
            point = center + QPointF(x, -y) * radius
            painter.setPen(QPen(QColor(ACCENT), 2))
            painter.drawLine(center, point)
            painter.setBrush(QColor(ACCENT))
            painter.drawEllipse(point, 3.5, 3.5)


class Battery(QWidget):
    """Small battery outline. Its adjacent text exposes the exact reading."""

    def __init__(self):
        super().__init__()
        self.percent = None
        self.setFixedSize(23, 12)

    def set_percent(self, percent) -> None:
        if self.percent != percent:
            self.percent = percent
            self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QColor("#8c9984"))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(0.5, 1.5, 19, 9), 2, 2)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#8c9984"))
        painter.drawRoundedRect(QRectF(20, 4, 2, 4), 0.5, 0.5)
        if self.percent is not None:
            fraction = min(100, max(0, self.percent)) / 100
            painter.setBrush(QColor("#f1c48b" if fraction < 0.2 else ACCENT))
            painter.drawRoundedRect(QRectF(2.5, 3.5, 15 * fraction, 5), 1, 1)

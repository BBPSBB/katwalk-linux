"""On-demand speed and heart rate charts for one recorded session."""

import sqlite3
from bisect import bisect_left
from math import ceil

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QAbstractSlider, QPushButton, QSizePolicy, QVBoxLayout, QWidget

from .desktop_ui import ACCENT, INK, MUTED, clock_text, font, text_label


class TimelineButton(QPushButton):
    def __init__(self, session, record, when, grid, detail_row):
        super().__init__("Timeline")
        self.setObjectName("timeline")
        self.session = session
        self.record = record
        self.when = when
        self.grid = grid
        self.detail_row = detail_row
        self.detail = None
        self.setAccessibleName(f"Show timeline for {when}")
        self.clicked.connect(self.toggle_timeline)

    def toggle_timeline(self):
        if self.detail is not None:
            self.detail.hide()
            self.detail.deleteLater()
            self.detail = None
            self.setText("Timeline")
            self.setAccessibleName(f"Show timeline for {self.when}")
            self.setFocus()
            return
        legacy = "pulse_id" in self.record
        try:
            if legacy:
                speed, pulse = [], self.session.pulse_timeline(self.record["pulse_id"])
            else:
                speed, pulse = self.session.timeline(self.record["timeline_id"])
        except (OSError, sqlite3.Error):
            speed, pulse = [], []
        self.detail = QWidget()
        body = QVBoxLayout(self.detail)
        body.setContentsMargins(0, 0, 0, 6)
        previous = self
        for samples, unit in ((speed, "km/h"), (pulse, "bpm")):
            if not any(value is not None for _, value in samples):
                continue
            chart = Timeline(samples, self.when, unit, legacy)
            body.addWidget(chart)
            if previous is not self:
                previous.valueChanged.connect(chart.setValue)
                chart.valueChanged.connect(previous.setValue)
            previous = chart
        if not body.count():
            body.addWidget(text_label(
                "Could not read the timeline. Check access to session history and reopen the timeline.",
                tone="notice", wrap=True,
            ))
        self.grid.addWidget(self.detail, self.detail_row, 0, 1, -1)
        previous = self
        for chart in self.detail.findChildren(Timeline):
            QWidget.setTabOrder(previous, chart)
            previous = chart
        self.setText("Hide")
        self.setAccessibleName(f"Hide timeline for {self.when}")


class Timeline(QAbstractSlider):
    """Use a shared bin index for keyboard and pointer inspection."""

    def __init__(self, samples, when, unit, legacy):
        super().__init__()
        self.setOrientation(Qt.Orientation.Horizontal)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.times, rates = zip(*samples)
        self.samples = samples
        self.legacy = legacy
        self.unit = unit
        values = [value for value in rates if value is not None]
        if unit == "bpm":
            self.title = "Heart rate"
            self.low = max(0, int(min(values) // 10) * 10 - 5)
            self.high = ceil(max(values) / 10) * 10 + 5
            self.color = QColor("#ffc0af")
        else:
            self.title = "Walking speed"
            self.low = 0
            self.high = max(2, ceil(max(values) / 2) * 2)
            self.color = QColor(ACCENT)
        self.setFont(font(0.94, mono=True))
        self.setFixedHeight(max(168, self.fontMetrics().height() * 9))
        self.setRange(0, len(samples) - 1)
        self.setMouseTracking(True)
        self.setAccessibleName(f"{self.title} timeline for {when}")
        self.valueChanged.connect(self._describe)
        self._describe()

    def _describe(self):
        elapsed, value = self.samples[self.value()]
        reading = "No signal"
        if value is not None:
            digits = 1 if self.unit == "km/h" else 0
            reading = self.locale().toString(float(value), "f", digits) + " " + self.unit
        self.reading = f"{self._time(elapsed)}   {reading}"
        self.setAccessibleDescription(self.reading + ". Use arrow keys to inspect readings.")

    def _time(self, elapsed):
        if self.times[-1] < 10:
            return self.locale().toString(float(elapsed), "f", 2) + " s"
        return clock_text(elapsed)

    def _plot(self):
        metrics = self.fontMetrics()
        return QRectF(self.rect()).adjusted(
            metrics.horizontalAdvance("000") + 16, metrics.height() + 18,
            -12, -metrics.height() - 15,
        )

    def _select(self, event):
        plot = self._plot()
        ratio = (event.position().x() - plot.left()) / max(1, plot.width())
        t = ratio * self.times[-1]
        index = min(bisect_left(self.times, t), self.maximum())
        if index and t - self.times[index - 1] < self.times[index] - t:
            index -= 1
        self.setValue(index)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._select(event)

    def mouseMoveEvent(self, event):
        self._select(event)

    def wheelEvent(self, event):
        event.ignore()  # Scroll through sessions normally.

    def resizeEvent(self, event):
        super().resizeEvent(event)
        plot = self._plot()
        self.lines = []
        for i, (t, value) in enumerate(self.samples):
            if value is None:
                continue
            if (not i or self.samples[i - 1][1] is None
                    or (self.legacy and t - self.times[i - 1] >= 5)):
                self.lines.append(QPolygonF())
            self.lines[-1].append(self._point(plot, t, value))

    def _point(self, plot, elapsed, value):
        x = plot.left() + plot.width() * elapsed / (self.times[-1] or 1)
        y = plot.bottom() - plot.height() * (value - self.low) / (self.high - self.low)
        return QPointF(x, y)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor("#111610"))
        painter.setPen(QColor(ACCENT if self.hasFocus() else "#333b2f"))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 6, 6)
        plot = self._plot()
        h = self.fontMetrics().height()
        box = self.rect().adjusted(10, 7, -10, -7)
        align = Qt.AlignmentFlag
        painter.setPen(self.color)
        room = box.width() - self.fontMetrics().horizontalAdvance(self.reading) - 8
        title = self.fontMetrics().elidedText(self.title, Qt.TextElideMode.ElideRight, room)
        painter.drawText(box, align.AlignLeft | align.AlignTop, title)
        painter.setPen(QColor(MUTED))
        painter.drawText(box, align.AlignHCenter | align.AlignBottom, "Elapsed")
        painter.drawText(box, align.AlignRight | align.AlignBottom, self._time(self.times[-1]))
        if self.times[-1] > 0:
            painter.drawText(box.adjusted(int(plot.left()) - 10, 0, 0, 0),
                             align.AlignLeft | align.AlignBottom, self._time(0))
        for tick in (self.low, (self.low + self.high) // 2, self.high):
            start = self._point(plot, 0, tick)
            painter.setPen(QColor("#333b2f"))
            painter.drawLine(start, QPointF(plot.right(), start.y()))
            painter.setPen(QColor(MUTED))
            painter.drawText(QRectF(0, start.y() - h / 2, start.x() - 7, h),
                             align.AlignVCenter | align.AlignRight, str(tick))
        painter.setPen(QPen(self.color, 2))
        painter.setBrush(self.color)
        for line in self.lines:
            if line.size() == 1:
                painter.drawEllipse(line.first(), 2, 2)
            else:
                painter.drawPolyline(line)
        elapsed, value = self.samples[self.value()]
        cursor = self._point(plot, elapsed, value if value is not None else self.low)
        painter.setPen(QPen(QColor(MUTED), 1, Qt.PenStyle.DashLine))
        painter.drawLine(QPointF(cursor.x(), plot.top()), QPointF(cursor.x(), plot.bottom()))
        painter.setPen(QColor(INK))
        if value is not None:
            painter.drawEllipse(cursor, 4, 4)
        painter.drawText(box, align.AlignRight | align.AlignTop, self.reading)

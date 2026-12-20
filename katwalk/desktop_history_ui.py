"""Completed sessions, with an inline timeline for each recorded series."""

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QFrame, QGridLayout, QPushButton, QSizePolicy, QWidget

from .desktop_pulse import TimelineButton
from .desktop_ui import clock_text, text_label


class HistoryTable(QWidget):
    def __init__(self, session, records, confirm_delete):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(7)
        grid.setColumnStretch(0, 2)
        self.headers = []
        self.rows = []
        headings = ("Started", "Steps", "Active", "Distance", "Avg", "Peak", "Avg", "Peak")
        for column, heading in enumerate(headings):
            label = text_label(heading, scale=0.94, bold=True, tone="muted")
            grid.addWidget(label, 1, column, Qt.AlignmentFlag.AlignRight if column else Qt.AlignmentFlag.AlignLeft)
            self.headers.append(label)
            if column and column not in (5, 7):
                grid.setColumnStretch(column, 1)
        for column, group in ((4, "Speed · km/h"), (6, "Heart rate · bpm")):
            label = text_label(group, scale=0.94, bold=True, tone="speed" if column == 4 else "pulse")
            grid.addWidget(label, 0, column, 1, 2, Qt.AlignmentFlag.AlignRight)
            self.headers.append(label)

        trash = QIcon(str(Path(__file__).with_name("delete.svg")))
        for index, record in enumerate(records):
            row = 3 + index * 4
            line = QFrame()
            line.setObjectName("line")
            line.setFixedHeight(1)
            grid.addWidget(line, row - 1, 0, 1, 10)
            if not index:
                self.headers.append(line)
            when = datetime.fromisoformat(record["started_at"]).astimezone().strftime("%b %d, %Y · %H:%M")
            date = text_label(when, bold=True, wrap=True)
            grid.addWidget(date, row, 0)
            fields = self._values(record)
            values = []
            for column, value in enumerate(fields, 1):
                cell = text_label(value, mono=True, tone="muted" if value == "–" else "")
                heading = headings[column]
                if column >= 4:
                    heading += " speed in km/h" if column <= 5 else " heart rate in bpm"
                cell.setAccessibleName(f"{heading}, {value if value != '–' else 'unavailable'}")
                grid.addWidget(cell, row, column, Qt.AlignmentFlag.AlignRight)
                values.append(cell)
            if "pulse_id" in record or "timeline_id" in record:
                toggle = TimelineButton(session, record, when, grid, row + 2)
                grid.addWidget(toggle, row, 8)
            delete = QPushButton(trash, "")
            delete.setObjectName("deleteSession")
            delete.clicked.connect(lambda checked=False, item=record: confirm_delete(item))
            delete.setAccessibleName(f"Delete session from {when}, {record['steps']} steps")
            delete.setToolTip("Delete session…")
            grid.addWidget(delete, row, 9)

            steps, active, distance, avg, peak, pulse, high = fields
            description = f"{steps} steps    ·    {active} active"
            if "distance_m" in record:
                description += f"    ·    {distance}"
            if "avg_kmh" in record or "peak_kmh" in record:
                description += f"\nSpeed    Avg {avg}    Peak {peak} km/h"
            if "hr_avg" in record:
                description += f"\nHeart rate    Avg {pulse}    Peak {high} bpm"
            compact = text_label(description, wrap=True, tone="muted")
            grid.addWidget(compact, row + 1, 0, 1, 10)
            compact.hide()
            self.rows.append((row, date, values, compact))

        self.compact = False
        self.wide_minimum = grid.minimumSize().width() + self.fontMetrics().horizontalAdvance("000000")

    def _values(self, record):
        def number(key, digits=1):
            if key not in record:
                return "–"
            return self.locale().toString(float(record[key]), "f", digits)

        distance = "–"
        if "distance_m" in record:
            meters = record["distance_m"]
            if meters >= 1000:
                distance = self.locale().toString(meters / 1000, "f", 2) + " km"
            else:
                distance = number("distance_m", 1 if meters < 10 else 0) + " m"
        return (str(record["steps"]), clock_text(record["active_seconds"]), distance,
                number("avg_kmh"), number("peak_kmh"), number("hr_avg"), number("hr_peak", 0))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        compact = event.size().width() < self.wide_minimum
        if self.compact == compact:
            return
        self.compact = compact
        for label in self.headers:
            label.setVisible(not compact)
        for row, date, values, description in self.rows:
            self.layout().addWidget(date, row, 0, 1, 8 if compact else 1)
            description.setVisible(compact)
            for cell in values:
                cell.setVisible(not compact)

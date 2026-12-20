"""Guided motion recording protocol shared by the receiver and desktop."""

import json
import math
import tempfile
import threading
import time
from pathlib import Path
from typing import NamedTuple


class Action(NamedTuple):
    label: str
    title: str
    detail: str
    seconds: int


ACTIONS = (
    Action("stand_still", "Stand still", "Keep both feet still at the center.", 5),
    Action("forward_slow", "Walk forward slowly", "Take gentle alternating steps.", 8),
    Action("forward_med", "Walk forward", "Walk at your normal pace.", 8),
    Action("forward_fast", "Walk fast or jog", "Take quick steps forward.", 8),
    Action("back_step", "Step backward", "Step back, pause, let your foot return and repeat.", 10),
    Action("left_Lfoot", "Step left", "Use your left foot only. Step out, pause, return and repeat.", 10),
    Action("right_Rfoot", "Step right", "Use your right foot only. Step out, pause, return and repeat.", 10),
    Action("diag_fl_Lfoot", "Step forward-left", "Take single diagonal steps with your left foot. Pause between steps.", 8),
    Action("diag_fr_Rfoot", "Step forward-right", "Take single diagonal steps with your right foot. Pause between steps.", 8),
    Action("turn_left", "Turn left in place", "Shuffle to rotate your body without moving forward.", 6),
    Action("turn_right", "Turn right in place", "Shuffle to rotate your body without moving forward.", 6),
)

FRAME_KINDS = {"body", "foot_left", "foot_right", "status_left", "status_right", "status_direction"}


def idle_status():
    return dict(phase="idle", active=False, index=0, seconds=0, count=0, file=None, message="")


class Recording:
    """One capture. The HID reader owns timing, files and published snapshots."""

    def __init__(self, directory: Path, lead: int):
        self.directory = directory
        self.lead = lead
        self.status = dict(idle_status(), phase="waiting", active=True)
        self._start_lock = threading.Lock()
        self._cancel = threading.Event()
        self._skip = None
        self._file = None
        self._started = self._deadline = 0.0

    def cancel(self):
        self._cancel.set()
        # No reader ticks during USB discovery. Finish immediately if still waiting.
        with self._start_lock:
            if self.status["phase"] == "waiting":
                self.finish("Capture canceled.")

    def skip(self, phase, index):
        # A double click or late UI event must never skip the next phase.
        self._skip = (phase, index)

    def _begin(self, now, phase, seconds, index):
        self._started = now
        self._deadline = now + seconds
        self.status = dict(self.status, phase=phase, index=index, seconds=seconds)

    def _advance(self, now, phase, index):
        if phase in ("lead", "rest"):
            self._begin(now, "ready", 3, index)
        elif phase == "ready":
            if self._file is None:
                self.directory.mkdir(mode=0o700, exist_ok=True)
                self._file = tempfile.NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=self.directory, delete=False,
                    prefix=time.strftime("motion-%Y%m%d-%H%M%S-"), suffix=".jsonl",
                )
                self.status = dict(self.status, file=self._file.name)
            self._begin(now, "recording", ACTIONS[index].seconds, index)
        elif phase == "recording":
            self._file.flush()
            if index + 1 == len(ACTIONS):
                self.finish()
            else:
                self._begin(now, "rest", 3, index + 1)

    def tick(self, now, connected, frame=None):
        """Check commands and timing after tracking validation, before writing the frame."""
        phase = self.status["phase"]
        if not self.status["active"]:
            return
        if phase == "waiting":
            if connected:
                with self._start_lock:
                    if not self._cancel.is_set():
                        self._begin(now, "lead", self.lead, 0)
            return
        if self._cancel.is_set():
            self.finish("Capture canceled.")
            return
        if not connected:
            self.finish("Tracking lost. Reconnect the sensors and try again.")
            return
        try:
            index = self.status["index"]
            if now >= self._deadline or self._skip == (phase, index):
                self._advance(now, phase, index)
            else:
                seconds = math.ceil(self._deadline - now)
                if seconds != self.status["seconds"]:
                    self.status = dict(self.status, seconds=seconds)
            if (self.status["phase"] == "recording" and frame is not None
                    and frame.kind in FRAME_KINDS and not self._cancel.is_set()):
                self._write(now, frame)
        except OSError as exc:
            self.finish(f"Could not save the capture. {exc}", failed=True)

    def _write(self, now, frame):
        record = {
            "t": round(now - self._started, 4),
            "label": ACTIONS[self.status["index"]].label,
            "kind": frame.kind,
            "raw": bytes(frame.raw).hex(),
        }
        if frame.foot is not None:
            record["x"], record["y"] = frame.foot
        if frame.quat is not None:
            record["quat"] = [round(v, 5) for v in frame.quat]
        if frame.battery is not None:
            record["battery"] = frame.battery
        self._file.write(json.dumps(record) + "\n")
        self.status = dict(self.status, count=self.status["count"] + 1)

    def finish(self, message="", *, failed=False):
        if not self.status["active"]:
            return
        if self._file is not None:
            self.status = dict(self.status, phase="saving", seconds=0)
            try:
                self._file.close()
            except OSError as exc:
                message = f"Could not finish saving the capture. {exc}"
                failed = True
            self._file = None
        if not message and not self.status["count"]:
            message = "No frames were recorded."
        self.status = dict(self.status, active=False, phase="interrupted" if message else "done",
                           seconds=0, message=message, file=None if failed else self.status["file"])

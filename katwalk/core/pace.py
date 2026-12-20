"""Rehearse the sprint trigger on recent calibration motion, without game output."""

from collections import deque
from dataclasses import replace
import math

from .locomotion import LocomotionModel, Params, STEP_MIN_DT, STEP_TIMEOUT


class PacePreview:
    def __init__(self, params):
        self.detector = LocomotionModel(replace(params, sprint_enabled=1, sprint_button=1))
        # Two maximum-length steps at the receiver's ~48 Hz, with headroom.
        self.samples = deque(maxlen=256)
        self.grounded = False, False
        self.side = self.landed = None
        self.slip = self.peak = self.previous_peak = self.cadence = self.transfer = 0.0
        self.last_pair = None
        self.reading = {}

    def _detect(self, sample):
        stamp, landed_l, landed_r, left, right, moving = sample
        triggered = self.detector._sprint(self.detector.p, stamp, landed_l, landed_r, left, right)
        return moving and triggered

    def retune(self, params):
        """Replay the same steps on adjustment, including while standing still."""
        p = self.detector.p
        if (p.sprint_threshold, p.sprint_cadence, p.deadzone) == (
                params.sprint_threshold, params.sprint_cadence, params.deadzone):
            return
        self.detector.p = replace(params, sprint_enabled=1, sprint_button=1)
        if self.last_pair:
            samples, result = self.last_pair
            result["sprinting"] = self._replay(samples)
        live = self._replay(self.samples)
        if self.reading and not self.reading["previous"]:
            self.reading["sprinting"] = live

    def _replay(self, samples):
        self.detector.reset_sprint()
        triggered = False
        for sample in samples:
            triggered = self._detect(sample)
        return triggered

    def update(self, stamp, state):
        grounded = state["groundedL"], state["groundedR"]
        landed = tuple(down and not was_down for down, was_down in zip(grounded, self.grounded))
        self.grounded = grounded
        feet = tuple(state["foot" + side] if down else None for side, down in zip("LR", grounded))
        moving = state["physical_moving"]
        sample = stamp, *landed, *feet, moving
        self.samples.append(sample)
        triggered = self._detect(sample)

        # The bars describe the latest alternating pair. Use the strongest
        # sustained reading (two adjacent frames) from each stance. Only the
        # real detector above decides the verdict, including transfer and release.
        if any(landed):
            side = None if all(landed) else landed.index(True)
            dt = stamp - self.landed if self.landed is not None else math.inf
            pair = (side is not None and self.side is not None and self.side != side
                    and STEP_MIN_DT < dt <= STEP_TIMEOUT)
            self.transfer = min(self.previous_peak, self.peak) if pair else 0.0
            self.cadence = 60 / dt if pair else 0.0
            self.previous_peak = self.peak if pair else 0.0
            self.slip = self.peak = 0.0
            self.side, self.landed = side, stamp
        previous_speed = min(self.peak, self.previous_peak)
        if self.side is not None and stamp - self.landed <= STEP_TIMEOUT:
            slip = math.hypot(*(feet[self.side] or (0, 0))) * Params.base_scale
            self.peak = max(self.peak, min(slip, self.slip))
            self.slip = slip
        else:
            self.cadence = self.peak = 0.0
        speed = min(self.peak, self.previous_peak)
        # A touchdown starts near zero. Hold the last pair's level through
        # the same weight transfer window as the detector, never its verdict.
        level = speed
        if self.transfer and stamp - self.landed <= STEP_MIN_DT:
            level = max(speed, self.transfer)
        self.reading = dict(speed=level, cadence=self.cadence, paired=bool(self.cadence),
                            sprinting=triggered, previous=False)
        # Keep the effort at its strongest sustained sample. An overdue
        # landing while the wearer stops must not overwrite it with release.
        # A final landing can report idle noise while smoothed motion decays.
        # Preserve the last intentional stride for tuning at rest.
        if speed > previous_speed and moving and speed >= self.detector.p.deadzone * Params.base_scale:
            self.last_pair = tuple(self.samples), dict(self.reading, speed=speed, previous=True)
        if not moving and self.last_pair:
            self.reading = self.last_pair[1]
        return self.reading

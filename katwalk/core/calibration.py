"""Fit the optical axes of each shoe from an optional straight walk."""

import math
from collections import deque
from statistics import median

from .locomotion import DIR_TRUST, Params

MAX_CORRECTION = 45.0
STEPS_PER_SHOE = 10
# Ten votes in the last fifteen require a two-thirds majority even if the
# wearer keeps walking. A 20 degree band allows sway around a forward stride.
WINDOW = 15
ANGLE_BAND = 20.0


def _consensus(angles):
    """Find the most populated band without letting an outlier set its center."""
    ordered = sorted(angles)
    start = best = count = 0
    for end, angle in enumerate(ordered):
        while angle - ordered[start] > ANGLE_BAND:
            start += 1
        if end - start + 1 > count:
            best, count = start, end - start + 1
    return min(count, STEPS_PER_SHOE), median(ordered[best:best + count])


class StraightWalk:
    """Keep collecting both shoes until the recent strides agree."""

    def __init__(self, *, noise_floor=Params.deadzone):
        self._noise_floor = noise_floor
        self._angles = (deque(maxlen=WINDOW), deque(maxlen=WINDOW))
        self._fits = [(0, None), (0, None)]
        self._stance = [None, None]
        self.error = ""
        self.result = None

    @property
    def counts(self):
        return tuple(count for count, _ in self._fits)

    @property
    def progress(self):
        return sum(self.counts) / (2 * STEPS_PER_SHOE)

    def update(self, state):
        """Return signed (left, right) offsets in degrees after both shoes qualify."""
        if self.result is not None or self.error:
            return self.result
        if not state.get("connected"):
            self.error = "Tracking lost. Reconnect both shoes and try again."
            return None
        cutoff = max(self._noise_floor, state["params"]["deadzone"]) * DIR_TRUST
        for i, side in enumerate(("L", "R")):
            if not state["grounded" + side]:
                if self._stance[i]:
                    self._finish(i)
                    self._stance[i] = None
                continue
            x, y = state["foot" + side]
            weight = math.hypot(x, y)
            if weight >= cutoff:
                sx, sy, total, count = self._stance[i] or (0, 0, 0, 0)
                self._stance[i] = sx + x, sy + y, total + weight, count + 1
        if min(self.counts) == STEPS_PER_SHOE:
            self.result = tuple(angle for _, angle in self._fits)
        return self.result

    def _finish(self, i):
        # Weight by slip, not the noisy angle at initial contact. Each stance
        # then contributes one vote regardless of its duration or speed.
        x, y, total, count = self._stance[i]
        if count < 2:
            return
        angle = math.degrees(math.atan2(-x, y))
        # A curved slide still has a useful net direction. Ignore sideways,
        # backward and mostly cancelling slides without losing other steps.
        if abs(angle) > MAX_CORRECTION or math.hypot(x, y) < total * math.cos(math.radians(MAX_CORRECTION)):
            return
        steps = self._angles[i]
        steps.append(angle)
        self._fits[i] = _consensus(steps)

"""Measure standing noise, shoe alignment and walking and sprint settings."""

from dataclasses import dataclass, replace
from itertools import pairwise
import math
from statistics import median, quantiles

from ..tuning import LIMITS, validate
from .calibration import MAX_CORRECTION, StraightWalk
from .fusion import stick_from_state
from .locomotion import DIR_TRUST, STEP_MIN_DT, STEP_TIMEOUT, LocomotionModel, Params


_WALKS = ("slow", "normal", "brisk")
_STAGES = ("rest", *_WALKS, "done")
_PREPARE = 2  # Discard motion while the wearer sees the next prompt and changes pace.
_REST = 2
_STEPS = 8  # Three walks give twelve alternating steps per shoe for the ten-step fit.
_SETTING_NAMES = {
    "deadzone": "filter", "alignment": "shoe alignment",
    "speed_multiplier": "sensitivity", "sprint_threshold": "sprint triggers",
}


@dataclass
class _Step:
    side: int
    frames: list
    end: float
    peak: float  # Highest forward slip sustained over two consecutive readings.
    sprint_peak: float  # The sprint detector counts slip in any direction.
    cadence: float


def _rounded(key, value):
    low, high, increment = LIMITS[key]
    return validate(key, min(high, max(low, round(round(value / increment) * increment, 3))))


def _movement_filter(noise, slow):
    if noise is None:
        return None
    _, maximum, step = LIMITS["deadzone"]
    # Walking only validates the candidate. A stronger stride must never
    # increase the filter. Each shoe must still be able to steer on small steps.
    candidate = (math.floor(noise / step) + 1) * step
    if candidate > maximum:
        return None
    for side in (0, 1):
        peaks = [s.peak for s in slow if s.side == side]
        if quantiles(peaks, method="inclusive")[0] < candidate * DIR_TRUST:
            return None
    return candidate


def _alignment(walks, deadzone):
    # Rest gave us a personal noise floor. The default alone can exclude
    # every slow stride, leaving too few votes for either shoe.
    fit = StraightWalk(noise_floor=max(1, deadzone))
    state = dict(connected=True, params={"deadzone": deadzone}, groundedL=False, groundedR=False)
    for steps in walks:
        for step in steps:
            side = "LR"[step.side]
            state["grounded" + side] = True
            for _, feet in step.frames:
                foot = feet[step.side]
                if foot is None:
                    continue
                # Limit an isolated peak's vote without losing short stances.
                length = math.hypot(*foot)
                if length > step.peak:
                    foot = tuple(v * step.peak / length for v in foot)
                state["foot" + side] = foot
                fit.update(state)
            state["grounded" + side] = False
            if fit.update(state):
                return True, *fit.result
    return None


def _replay(steps, params, settings):
    """Measure each step through the actual acceleration and gains."""
    model = LocomotionModel(replace(params, cruise_enabled=0, sprint_enabled=0))
    if settings[0]:
        model.correction = settings[1:]
    for step in steps:
        peak = 0.0
        for stamp, (left, right) in step.frames:
            s = model.update(None, left, right, left is not None, right is not None, sample_time=stamp)
            peak = max(peak, s["speed"])
        yield stick_from_state(0, peak)[1]


def _multiplier(steps, params, settings):
    if params.walk_speed_type >= 0.5:
        return None
    # Find the lowest supported gain that brings a typical stride to full
    # deflection. Exclude the initial acceleration from a standing start.
    low, high, increment = LIMITS["speed_multiplier"]
    start, stop = round(low / increment), round(high / increment)
    result = None
    while start <= stop:
        mid = (start + stop) // 2
        gain = _rounded("speed_multiplier", mid * increment)
        draft = replace(params, speed_multiplier=gain)
        if median(list(_replay(steps, draft, settings))[2:]) >= 1:
            result = gain
            stop = mid - 1
        else:
            start = mid + 1
    return result


def _sprint(brisk, params):
    # Both feet must qualify. Don't pair strides across discarded landings.
    peak = max((min(a.sprint_peak, b.sprint_peak) for a, b in pairwise(brisk)
                if a.side != b.side and a.end == b.frames[0][0]), default=None)
    if peak is None:
        return None, "No paired steps"
    peak *= Params.base_scale
    _, maximum, increment = LIMITS["sprint_threshold"]
    # Snap floating-point residue at exact tick boundaries before stepping up.
    tick = math.floor(round(peak / increment, 9)) + 1
    if tick > round(maximum / increment):
        return None, "Out of range"
    # The same brisk rhythm must still qualify when the shoes slide faster.
    cadence = min(step.cadence for step in brisk)
    return replace(params, sprint_threshold=_rounded("sprint_threshold", tick * increment),
                   sprint_cadence=_rounded("sprint_cadence", math.floor(round(cadence, 5)))), None


class GuidedWalk:
    def __init__(self, params, settings):
        self.params, self.settings = params, settings
        self.reasons = {}
        self._multipliers = {}
        self._steps = {}
        self._noise = None
        self.stage = "rest"
        self.interrupt()

    @property
    def notes(self):
        return tuple(f"{reason}. Kept {_SETTING_NAMES[key]}." for key, reason in self.reasons.items())

    def multiplier_for(self, pace):
        return self._multipliers.get(pace)

    def interrupt(self):
        """Repeat only the current measurement after a gap in tracking."""
        if self.stage == "done":
            return
        self._steps[self.stage] = []
        self._last = self._start = self._quiet = self._side = None
        self._ground = (False, False)
        self._frames = []
        self._idle = []
        self.countdown = _PREPARE
        self.progress = 0
        self.hint = ""

    def _advance(self):
        self.stage = _STAGES[_STAGES.index(self.stage) + 1]
        if self.stage != "done":
            self.interrupt()
        else:
            self.countdown, self.progress, self.hint = 0, 1, ""
            self._fit()

    def update(self, state):
        if self.stage == "done":
            return
        if not state.get("connected") or state.get("hmd_yaw", 0) is None:
            self.interrupt()
            return
        now = state["sample_time"]
        if self._last is not None and now <= self._last:
            return
        self._last = now
        if self._start is None:
            self._start = now
        feet = tuple(tuple(state["foot" + s]) if state["grounded" + s] else None for s in "LR")
        ground = tuple(foot is not None for foot in feet)
        landed = [i for i in range(2) if ground[i] and not self._ground[i]]
        self._ground = ground
        elapsed = now - self._start
        self.countdown = max(0, math.ceil(_PREPARE - elapsed))
        if self.countdown:
            return

        if self.stage == "rest":
            if not all(ground):
                self._idle.clear()
                self._quiet = None
                self.progress = 0
                self.hint = "Keep both feet planted."
            else:
                self.hint = ""
                if self._quiet is None:
                    self._quiet = now
                if len(self._idle) < 512:
                    self._idle.append(max(math.hypot(*foot) for foot in feet))
                self.progress = min(1, (now - self._quiet) / _REST)
            # Use the stronger shoe as in the actual game. Ignore isolated
            # spikes, but never clamp unreliable readings to the slider maximum.
            if self.progress == 1:
                if len(self._idle) >= 20:
                    noise = quantiles(self._idle, n=20, method="inclusive")[-1]
                    if noise < LIMITS["deadzone"][1]:
                        self._noise = noise
                self._advance()
            elif elapsed >= _PREPARE + 2 * _REST:
                # Repeated lifts leave no reliable planted sample. Continue
                # with the saved filter rather than restarting indefinitely.
                self._advance()
            return

        if elapsed > _PREPARE + STEP_TIMEOUT:
            self.hint = "Keep taking forward steps with both feet."

        if landed:
            next_side = landed[0] if len(landed) == 1 else None
            if next_side is not None and self._side is not None and next_side != self._side:
                self._finish_step(now)
                if self.progress == 1:
                    self._advance()
                    return
            self._frames = []
            self._side = next_side
        if self._side is not None:
            if len(self._frames) >= 256 or (self._frames and now - self._frames[0][0] > STEP_TIMEOUT):
                self._side = None
                self._frames.clear()
            else:
                self._frames.append((now, feet))

    def _finish_step(self, now):
        frames = self._frames
        duration = now - frames[0][0]
        if not STEP_MIN_DT < duration <= STEP_TIMEOUT:
            return
        peak = last = sprint_peak = last_slip = 0.0
        for _, feet in frames:
            x, y = feet[self._side] or (0, 0)
            slip = math.hypot(x, y)
            sprint_peak = max(sprint_peak, min(slip, last_slip))
            last_slip = slip
            if y < slip * math.cos(math.radians(MAX_CORRECTION)):
                slip = 0.0
            peak = max(peak, min(slip, last))
            last = slip
        # Alternating contact and sustained forward motion establish a step.
        # Discarding small steps here biases the later filter check upwards.
        if not peak:
            return
        steps = self._steps[self.stage]
        if steps and steps[-1].side == self._side:
            return
        steps.append(_Step(self._side, frames, now, peak, sprint_peak, 60 / duration))
        self.progress = len(steps) / _STEPS

    def _fit(self):
        walks = [self._steps[stage] for stage in _WALKS]
        slow, normal, brisk = walks
        p = self.params
        deadzone = _movement_filter(self._noise, slow)
        if deadzone is not None:
            p = replace(p, deadzone=deadzone)
        elif self._noise is None:
            self.reasons["deadzone"] = "Noisy sample"
        else:
            self.reasons["deadzone"] = "Steps too small"

        fit = _alignment(walks, self._noise if deadzone is not None else Params.deadzone)
        if fit:
            self.settings = fit
        else:
            self.reasons["alignment"] = "Strides varied"

        for name, steps in (("normal", normal), ("brisk", brisk)):
            self._multipliers[name] = _multiplier(steps, p, self.settings)
        gain = self.multiplier_for("brisk")
        normal_gain = self.multiplier_for("normal")
        if normal_gain is not None and (gain is None or gain >= normal_gain):
            self._multipliers.clear()
            self.reasons["speed_multiplier"] = "Paces too close"
        elif gain is not None:
            p = replace(p, speed_multiplier=gain)
        elif p.walk_speed_type >= 0.5:
            self.reasons["speed_multiplier"] = "Fixed speed"
        else:
            self.reasons["speed_multiplier"] = "Out of range"

        thresholds, reason = _sprint(brisk, p)
        if reason:
            self.reasons["sprint_threshold"] = reason
        self.params = thresholds or p

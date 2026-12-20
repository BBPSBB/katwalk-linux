"""Locomotion model: foot-slip velocity -> walk/run speed + body-relative direction.

Speed = the stance foot's optical SLIP VELOCITY (how fast it slides on the deck), low-pass
smoothed. It does NOT use step-cadence x gain, and it does NOT scale by height/leg length
(foot-slip already physically encodes stride, so a height term would double-count). Calibrated
against a real walk capture (2026-06-27). Optional sprint uses consecutive alternating
footfalls and each stance's optical speed, independent of in-game speed settings.

Tunables: overall multiplier, per-direction sensitivity (forward/lateral/back), and a
linear-vs-constant speed mode.
"""

from __future__ import annotations

import math
import time
from dataclasses import asdict, dataclass

from .fusion import heading_deg

STEP_TIMEOUT = 1.5  # s without a footfall -> stepping has stopped, cadence decays
CAD_MAX = 4.0  # steps/sec upper clamp (~240 spm); no lower floor (measure real rate)
STEP_MIN_DT = (
    0.15  # ignore alternating footfalls closer than this (sensor bounce/noise)
)
# Allow for subtraction of two large monotonic readings at an exact cadence boundary.
_CLOCK_EPSILON = 1e-8
DIR_TRUST = 1.8  # only RE-READ the move direction when slip exceeds deadzone*this - the
# slip ANGLE is pure noise at low magnitude (the "random directions at
# onset" bug), so hold the last direction until the slide is unambiguous.


def smoothing_weight(accuracy: float) -> float:
    """Fraction of the latest slip reading used in one speed update."""
    return 0.10 + 0.40 * max(0.0, min(1.0, accuracy))


@dataclass
class Params:
    speed_multiplier: float = 1.0  # overall speed scale (default 1.0)
    deadzone: float = 60.0  # slip counts below this = not moving. Raised from 30:
    # low slip is noisy at onset. Tunable in the overlay.
    accuracy: float = 0.35  # slip smoothing 0(smooth)..1(responsive)
    player_height: float = (
        1.78  # metres. NOT used for speed: walk speed is driven by foot-slip,
    )
    # which already encodes stride length, so a height term would
    # double-count. Kept for body IK.
    # Per-direction gains (forward / lateral / back). 1.0 = no change. Lets you damp the
    # harder-to-control strafe / back-step independently of forward speed.
    forward_sens: float = 1.0
    lateral_sens: float = 1.0
    back_sens: float = 1.0
    # Speed mode. <0.5 = linear (speed ~ slip velocity);
    # >=0.5 = constant (a fixed pace whenever stepping, regardless of effort).
    walk_speed_type: float = 0.0
    constant_speed: float = 4.0  # km/h used when walk_speed_type selects constant mode
    # Cruise - optional auto-walk, OFF by default. Sustained forward walking latches a steady
    # cruise speed so long treks don't need constant stepping; a deliberate back-step releases it.
    # (Engage time is exposed as a param.)
    cruise_enabled: float = 0.0  # >=0.5 enables cruise latching
    cruise_speed: float = 3.5  # km/h sustained while cruising
    cruise_engage_s: float = (
        1.0  # seconds of continuous forward walking to latch cruise
    )
    sprint_threshold: float = 3.8  # estimated km/h per shoe, before game modifiers
    speed_scale: float = (
        1.0  # km/h per unit normalized foot-slip velocity. Replaying the
    )
    # 2026-06-27 walk capture: fastest walk (~5 km/h, user-confirmed)
    # maps to full stick; slow≈1.5, med≈3 (linear mode).
    base_scale: float = 1.0 / 350.0  # raw slip counts -> normalized slip velocity
    accel_up: float = 0.15  # km/h per frame ramp up (~0.2s to walk speed)
    accel_down: float = 0.30  # decel responsiveness (quick stop)
    cadence_gain: float = 1.5  # (legacy, unused)
    min_cadence: float = 1.4  # (legacy, unused)
    sprint_button: int = 1  # OpenXR click selection, 0 disables automatic clicks
    sprint_enabled: int = 0  # a saved binding alone is never permission to press it
    sprint_cadence: float = 150.0  # steps/minute, at most 0.4 seconds between landings


@dataclass
class _RunStep:
    left: bool
    landed: float
    paired: bool = False
    held: bool = False
    expected_peak: float = math.inf
    period: float = math.inf
    above: bool = False
    fast_at: float = -math.inf
    moving_at: float = -math.inf


class LocomotionModel:
    def __init__(self, params: Params | None = None):
        self.p = params or Params()
        self.heading = 0.0
        self.steps = 0
        self.correction = (0.0, 0.0)
        self.reset_tracking()

    def reset_tracking(self) -> None:
        """Clear transient motion without losing calibration, settings or step totals."""
        self.speed = 0.0  # km/h-ish output
        self.direction = 0.0
        self.move_offset = 0.0  # move dir relative to heading, from the foot-slip angle
        self.backward = False
        self.amp = 0.0  # smoothed slip amplitude (move gate)
        self.cadence = 0.0  # steps/sec (measured rate of ALTERNATING footfalls)
        self.physical_moving = False
        self._last_step = None  # time of the last counted (alternating) footfall
        self._last_foot = None  # which foot took the last counted step ('L'/'R')
        self._pg_l = self._pg_r = False
        self.reset_sprint()
        self._cruise_on = False  # cruise currently latched
        self._cruise_since = (
            None  # when continuous forward walking began (for the engage timer)
        )

    def reset_sprint(self):
        """A new game must earn a fresh pair even if both use the same settings."""
        self._sprint_profile = None
        self._run_step = None

    def _sprint(self, p, now, left_landed, right_landed, left, right):
        if self._sprint_profile is not p:
            self.reset_sprint()
            self._sprint_profile = p
        if (p.sprint_enabled != 1 or not p.sprint_button or p.sprint_threshold <= 0
                or not 60 / STEP_TIMEOUT <= p.sprint_cadence <= 60 * CAD_MAX):
            return False

        # The displayed cadence is smoothed and can lag by several steps. Use
        # the actual interval between the two stances for a two-step start.
        step = self._run_step
        interval = 60 / p.sprint_cadence
        if step and step.held:
            # A very low cadence setting must not keep a single sliding
            # shoe sprinting long after the next alternating step was due.
            interval = min(interval, step.period + STEP_MIN_DT)
        if step and now - step.landed > interval + _CLOCK_EPSILON:
            self._run_step = step = None
        if left_landed or right_landed:
            if (left_landed and right_landed) or (step and now - step.landed <= STEP_MIN_DT):
                self.reset_sprint()
                return False
            previous = step
            self._run_step = step = _RunStep(left_landed, now, moving_at=now)
            if previous and previous.left != left_landed and previous.fast_at != -math.inf:
                # Qualify the cadence by landings, not by where in each
                # slide the shoe reached speed. A held run may bridge the
                # next touchdown while that shoe accelerates to its peak.
                step.paired = True
                step.held = previous.held
                step.period = now - previous.landed
                step.expected_peak = previous.fast_at + step.period
        if step is None:
            return False

        # A shoe often lands at zero slip, then accelerates. Require two
        # consecutive fast readings from THIS shoe, never the trailing foot.
        foot = left if step.left else right
        slip = math.hypot(*foot) if foot else 0
        speed = slip * Params.base_scale if slip >= p.deadzone else 0
        above = speed >= p.sprint_threshold
        # A peak can come early or late in the stride. Allow a full step
        # between peaks with some variation in the timing of the handover.
        if (step.held and step.fast_at == -math.inf
                and now - step.expected_peak > STEP_MIN_DT + _CLOCK_EPSILON):
            self._run_step = None
            return False
        # A sustained sharp slowdown or loss of contact releases sooner,
        # without waiting a whole stride for the next expected peak.
        if speed >= p.sprint_threshold / 2:
            step.moving_at = now
        elif now - step.moving_at > STEP_MIN_DT + _CLOCK_EPSILON:
            self._run_step = None
            return False
        if above and step.above and step.fast_at == -math.inf:
            step.fast_at = now
            step.held = step.paired
        step.above = above
        return step.held

    def _update_cruise(self, now, moving, p: Params) -> bool:
        """Cruise latch: sustained forward walking engages; a back-step releases. Off => never."""
        if p.cruise_enabled < 0.5:
            self._cruise_on = False
            self._cruise_since = None
            return False
        cos_mo = math.cos(math.radians(self.move_offset))
        if moving and cos_mo < 0.0:  # deliberate back-step disengages
            self._cruise_on = False
            self._cruise_since = None
        elif moving and cos_mo >= 0.0:  # walking forward -> run the engage timer
            if self._cruise_since is None:
                self._cruise_since = now
            if now - self._cruise_since >= p.cruise_engage_s:
                self._cruise_on = True
        # feet idle while engaged: stays latched (that's the auto-walk)
        return self._cruise_on

    def set(self, key: str, value) -> bool:
        if key in ("sprint_button", "sprint_enabled", "sprint_cadence", "sprint_threshold"):
            from ..tuning import validate

            try:
                setattr(self.p, key, validate(key, value))
            except ValueError:
                return False
            self.reset_sprint()
            return True
        if key in Params.__dataclass_fields__:
            setattr(self.p, key, float(value))
            return True
        return False

    @staticmethod
    def _active(fl, fr):
        fl = fl or (0, 0)
        fr = fr or (0, 0)
        return fl if (fl[0] ** 2 + fl[1] ** 2) >= (fr[0] ** 2 + fr[1] ** 2) else fr

    @staticmethod
    def _correct(foot, degrees):
        if not degrees or not foot:
            return foot
        # The mirrored X convention makes forward atan2(-x, y).
        angle = math.radians(degrees)
        c, s = math.cos(angle), math.sin(angle)
        x, y = foot
        return x * c + y * s, y * c - x * s

    def update(
        self,
        body_quat,
        foot_left,
        foot_right,
        ground_left: bool = False,
        ground_right: bool = False,
        *,
        sample_time: float | None = None,
    ) -> dict:
        # Desktop and HUD edits replace the profile. Use one profile for this whole report.
        p = self.p
        now = time.monotonic() if sample_time is None else sample_time
        if body_quat:
            # Body heading must agree in SIGN with the HMD yaw that fusion.stick_from_state
            # subtracts later - otherwise turning the body rotates movement the WRONG way (and
            # doubles it). Live VR measurement (2026-06-28, DEBUG tab): on a right turn the HMD
            # yaw counts UP while the raw decode counts DOWN - opposite - so negate it here.
            self.heading = -heading_deg(body_quat)

        # A STEP = a foot landing (airborne->grounded) with the OTHER foot than the previous
        # step. Same-foot repeats (sensor bounce/noise) do NOT count - walking alternates feet.
        # Cadence is the measured rate of these alternating footfalls; no assumed floor.
        left_landed = ground_left and not self._pg_l
        right_landed = ground_right and not self._pg_r
        fell = "L" if left_landed else "R" if right_landed else None
        self._pg_l, self._pg_r = ground_left, ground_right
        if fell is not None and fell != self._last_foot:
            if self._last_step is not None:
                dt = now - self._last_step
                if dt > STEP_MIN_DT:  # interval between alternating steps
                    self.cadence += 0.5 * (min(CAD_MAX, 1.0 / dt) - self.cadence)
            self._last_step = now
            self._last_foot = fell
            self.steps += 1

        # No recent step -> stepping stopped: decay cadence and reset the alternation clock so a
        # fresh start measures cleanly (a single isolated step then reads 0, not a fake number).
        if self._last_step is None or (now - self._last_step) > STEP_TIMEOUT:
            self.cadence *= 0.90
            self._last_step = None
            self._last_foot = None

        # SPEED comes from the grounded (stance) foot's optical SLIP VELOCITY - how fast it
        # slides on the deck IS how fast you're moving. It does NOT use cadence × gain; we
        # low-pass the slip velocity. Cadence affects only the optional sprint request.
        # `amp` is the smoothed normalized slip magnitude; it also sets the move gate + the
        # direction sign.
        left = foot_left if ground_left else None
        right = foot_right if ground_right else None
        sprinting = self._sprint(p, now, left_landed, right_landed, left, right)
        lc, rc = self.correction
        corrected_left = self._correct(left, lc)
        corrected_right = self._correct(right, rc)
        # Compare raw lengths so rotation roundoff cannot change ties or
        # push a reading just below the configured deadzone.
        active = self._active(left, right)
        fx, fy = (corrected_left if active is left else corrected_right) or (0, 0)
        mag = math.hypot(*active)
        if mag < p.deadzone:
            mag = 0.0
        a = smoothing_weight(p.accuracy)
        self.amp += a * (mag * p.base_scale - self.amp)
        moving = self.amp > 0.03
        self.physical_moving = moving  # Cruise can keep the virtual stick moving at rest.

        # SPEED - two modes:
        #   linear   (default): proportional to foot-slip velocity (amp * speed_scale).
        #   constant: a fixed pace whenever you're stepping, regardless of how hard.
        # NO height term (foot-slip already encodes stride).
        if not moving:
            target = 0.0
        elif p.walk_speed_type >= 0.5:
            target = p.constant_speed * p.speed_multiplier
        else:
            target = self.amp * p.speed_scale * p.speed_multiplier
        if target > self.speed:
            self.speed = min(target, self.speed + p.accel_up)  # gentle ramp up
        else:
            self.speed += p.accel_down * (target - self.speed)  # quick stop
        if self.speed < 0.02:
            self.speed = 0.0

        # move direction = the foot-slip ANGLE relative to the BODY, so sliding the feet
        # sideways/diagonally walks you that way (omnidirectional), not just fwd/back.
        # +Y slip = forward; -fx so +X (a step to the right) maps to a rightward stick
        # (the raw sensor X is mirrored). The body heading is added below to form the world
        # direction. Hold the last angle while slip is below the trust threshold so direction
        # doesn't snap to 0 between steps.
        if (
            mag >= p.deadzone * DIR_TRUST
        ):  # trust the angle only when slip is clear
            self.move_offset = math.degrees(math.atan2(-fx, fy))

        # CRUISE - optional auto-walk; latches a steady forward speed after sustained walking so
        # long treks don't need constant stepping. Off by default; back-step releases.
        if self._update_cruise(now, moving, p):
            self.speed = max(self.speed, p.cruise_speed * p.speed_multiplier)
            moving = True

        # PER-DIRECTION SENSITIVITY (separate forward / lateral / back gains). Decompose the
        # body-frame velocity, scale each axis independently, recombine - so e.g. you can damp the
        # harder-to-control strafe/back-step without touching forward speed. With all gains 1.0 this
        # is the identity (out_speed == self.speed, out_offset == move_offset).
        mo = math.radians(self.move_offset)
        cos_mo = math.cos(mo)
        vx = self.speed * math.sin(mo) * p.lateral_sens
        vy = (
            self.speed
            * cos_mo
            * (p.forward_sens if cos_mo >= 0 else p.back_sens)
        )
        out_speed = math.hypot(vx, vy)
        out_offset = (
            math.degrees(math.atan2(vx, vy)) if out_speed > 1e-6 else self.move_offset
        )

        # BODY-relative direction: WORLD move direction = body heading (waist IMU) +
        # foot-slip angle. You travel where your BODY faces and can look around freely - the head
        # yaw is removed later (fusion.stick_from_state) so the head-relative thumbstick still
        # produces body-direction movement.
        self.direction = self.heading + out_offset
        self.backward = abs(((out_offset + 180.0) % 360.0) - 180.0) > 90.0

        return {
            "heading": round(self.heading, 1),
            "direction": round(self.direction, 1),
            "speed": round(out_speed, 2),
            "cadence_spm": round(self.cadence * 60),  # steps per minute
            "moving": moving,
            "sprinting": self.physical_moving and sprinting,
            "footL": list(foot_left) if foot_left else [0, 0],
            "footR": list(foot_right) if foot_right else [0, 0],
            "params": asdict(p),
        }

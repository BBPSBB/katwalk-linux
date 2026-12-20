"""One guided gait measurement and a private, interactive movement trial."""

from dataclasses import replace
import math
import time

from .core.calibration import MAX_CORRECTION
from .core.guided import GuidedWalk
from .room_visuals import ACCENT, BG, ERROR, INK, LINE, MARK, MUTED, Canvas, contains, magnitude
from .tuning import DIR_TRUST, LIMITS, validate


# The wearer can follow the whole sequence without operating a controller.
STAGES = {
    "rest": ("Feet planted", "Keep both feet planted",
             "Shift your weight and gently turn your upper body. This sets the movement filter."),
    "slow": ("Small steps", "Take small steps",
             "Walk slowly forward. Use the smallest steps you want the game to pick up."),
    "normal": ("Natural walk", "Walk naturally",
               "Walk straight ahead at your usual pace. Let your feet turn naturally "
               "so we can measure your shoe angles."),
    "brisk": ("Brisk walk", "Set your fastest walk",
              "Walk as fast as you comfortably can without running. This sets full left-stick "
              "input. Two faster steps at this rhythm trigger sprint."),
}
LABELS = {
    "speed_multiplier": ("Walking multiplier", "Raise to reach full speed with less effort."),
    "deadzone": ("Movement filter", "Raise if you drift. Lower if small steps are missed."),
    "accuracy": ("Responsiveness", "Lower for smoother steps. Raise for quicker stops."),
    "alignment": ("Shoe alignment", "Turn on to correct the angle of each shoe."),
    "left": ("Left shoe", "The hollow dot shows your uncorrected direction."),
    "right": ("Right shoe", "The hollow dot shows your uncorrected direction."),
    "sprint_threshold": ("Sprint speed", "Raise if walking starts a sprint. Lower if runs miss the speed mark."),
    "sprint_cadence": ("Sprint cadence", "Raise if walking starts a sprint. Lower if runs miss the cadence mark."),
}


def _value(field, params, settings):
    if field == "alignment":
        return settings[0]
    if field in ("left", "right"):
        return settings[1 if field == "left" else 2]
    return getattr(params, field)


def _limits(field):
    if field in ("left", "right"):
        return -MAX_CORRECTION, MAX_CORRECTION, 1
    return LIMITS[field]


def _formatted(field, value):
    if field == "alignment":
        return "On" if value else "Off"
    if field in ("left", "right"):
        return f"{value:+.1f}°"
    if field == "speed_multiplier":
        return f"{value:.2f}×"
    if field == "accuracy":
        return f"{value:.0%}"
    if field == "sprint_threshold":
        return f"{value:.1f}"
    return f"{value:g}"


class RoomPanel:
    def __init__(self, params, settings, *, preview=None):
        self._initial = (params, settings)
        self._start = self._trial_values = (preview or params, settings)
        self.state = {}
        self.page = "welcome"
        self.guide = self.result = None
        self.error = ""
        self._pending = None
        self._retry_after = 0.0
        self._centered = False
        self._centered_until = 0.0
        self._targets = {}

    @property
    def params(self):
        return self._trial_values[0]

    @property
    def settings(self):
        return self._trial_values[1]

    @property
    def correction(self):
        return self.settings[1:] if self.settings[0] else (0.0, 0.0)

    @property
    def tracked(self):
        yaw = self.state.get("hmd_yaw")
        return bool(self.state.get("connected")) and yaw is not None and math.isfinite(yaw)

    @property
    def changed(self):
        return self._trial_values != self._initial

    @property
    def can_reconnect(self):
        return (not self.state.get("connected") and self.state.get("can_reconnect", False)
                and self.state.get("receiver_state") in ("waiting", "error"))

    def _trial(self):
        self._trial_values = self.guide.params, self.guide.settings
        self.result, self.guide = self.guide, None
        self.page = "trial"
        self._targets.clear()

    def update(self, state):
        was_tracked = self.tracked
        was_recoverable = self.can_reconnect
        self.state = state
        if self.tracked != was_tracked or self.can_reconnect != was_recoverable:
            self._targets.clear()
        if not self.tracked:
            self._pending = None
            self._centered = False
            self._centered_until = 0.0
            if was_tracked and self.guide:
                self.guide.interrupt()
            return
        if self._pending is not None:
            if state.get("recenter_seq", 0) <= self._pending:
                return
            self._pending = None
            self._centered = True
            self._centered_until = time.monotonic() + 1.5
            self._targets.clear()
        if self.guide:
            before = self.guide.stage
            self.guide.update(state)
            if self.guide.stage != before:
                self._targets.clear()
            if self.guide.stage == "done":
                self._trial()

    def _adjust(self, key):
        field = key[:-1]
        low, high, step = _limits(field)
        value = _value(field, *self._trial_values) + (step if key[-1] == "+" else -step)
        value = min(high, max(low, round(value, 3)))
        if field in ("left", "right"):
            _, left, right = self.settings
            self._trial_values = self.params, (True, value if field == "left" else left,
                                               value if field == "right" else right)
        else:
            self._trial_values = replace(self.params, **{field: validate(field, value)}), self.settings

    def _target_at(self, x, y):
        return next((name for name, box in self._targets.items() if contains(box, (x, y))), None)

    def repeat_at(self, x, y):
        key = self._target_at(x, y)
        return key if key and key.endswith(("+", "-")) else None

    def click(self, x, y):
        """Only controls visible in the last rendered state can receive a hit."""
        key = self._target_at(x, y)
        if not key:
            return None
        self._targets.clear()
        if key == "exit":
            return "cancel"
        if key == "cancel":
            self._trial_values = self._start
            self.page = "welcome"
            self.guide = self.result = self._pending = None
            self.error = ""
            self._centered = False
            self._centered_until = 0
            return None
        if key == "reconnect" and self.can_reconnect:
            return key
        if not self.tracked:
            return None
        if key == "dismiss":
            self.error = ""
        elif key in ("save", "done"):
            if self.page in ("trial", "adjust") and not self.error:
                return key
        elif key == "recenter":
            self._centered = False
            self._pending = self.state.get("recenter_seq", 0)
            self._retry_after = time.monotonic() + 2.0
            if self.guide:
                self.guide.interrupt()
            return "recenter"
        elif key == "start":
            self.guide = GuidedWalk(*self._start)
            self.page = "measure"
        elif key == "adjust":
            self.page = "adjust"
        elif key == "toggle":
            self._trial_values = self.params, (not self.settings[0], *self.settings[1:])
        elif key.endswith(("+", "-")):
            self._adjust(key)
        return None

    def render(self, cursor=None):
        c = Canvas(cursor)
        practice = self.page in ("trial", "adjust") and self.tracked and not self.error
        if not practice:
            c.text(48, 62, "KAT Walk", 36)
            c.d.line((244, 41, 244, 83), LINE, 3)
            c.text(275, 62, "Calibration", 34, MUTED)
            c.d.line((48, 122, 1232, 122), LINE, 2)
        first = self.page == "welcome" and not self._centered
        now = time.monotonic()
        retry = self._pending is not None and now >= self._retry_after
        recenter = "Recenter"
        if self._pending is not None:
            recenter = "Retry" if retry else "Centering..."
        elif now < self._centered_until:
            recenter = "Centered"
        position = (226, 704, 432, 776) if practice else (1004, 24, 1232, 100)
        if self.page == "welcome":
            c.button("exit", "Exit", (1052, 24, 1232, 100))
            position = (796, 24, 1024, 100)
        else:
            c.button("cancel", "Cancel", (32, 704, 208, 776))
        if not first:
            c.button("recenter", recenter, position,
                     enabled=self.tracked and (self._pending is None or retry), size=30)
        if not self.tracked:
            self._tracking_status(c)
        elif first:
            c.text(640, 216, "Set your forward direction", 52, anchor="mm")
            c.text(640, 301, "Plant both feet. Face straight ahead with your head and torso aligned.",
                   32, anchor="mm")
            c.button("recenter", recenter, (444, 393, 836, 493), primary=True,
                     enabled=self._pending is None or retry, size=38)
            hint = ("Still waiting for the treadmill. Face forward and try again." if retry else
                    "Hold this position." if self._pending is not None else
                    "Point at Recenter and press the trigger.")
            c.text(640, 561, hint, 30, MARK if retry else MUTED, anchor="mm")
            c.text(640, 740, "Next, choose guided calibration or practice.", 29, MUTED, anchor="mm")
        elif self.guide and self._pending is not None:
            c.text(640, 344, "Calibration paused", 50, anchor="mm")
            hint = "Face forward and try again." if retry else "Keep facing forward while we recenter."
            c.text(640, 440, hint, 34, MARK if retry else MUTED, anchor="mm")
        elif self.error:
            c.text(56, 272, "Changes not saved", 50)
            c.paragraph(56, 360, self.error, 1120, 36, ERROR)
            c.button("dismiss", "Back to settings", (450, 704, 828, 776), primary=True)
        elif practice:
            self._test(c)
        else:
            self._guide(c)
        self._targets = c.targets
        return c.finish()

    def _guide(self, c):
        guide = self.guide
        if guide:
            _, title, instruction = STAGES[guide.stage]
            stage = tuple(STAGES).index(guide.stage)
            lead = (f"Starting in {guide.countdown}" if guide.countdown
                    else f"Measuring   {guide.progress:.0%}")
            if guide.hint:
                c.text(48, 511, guide.hint, 28, MARK)
        else:
            stage = -1
            lead = "Forward direction set"
            title = "Calibrate your stride"
            instruction = ("Walk at three paces, then test walking and sprinting on the track. "
                           "Choose Practice to try your current settings.")
            c.button("adjust", "Practice", (501, 704, 772, 776))
            c.button("start", "Start calibration", (803, 704, 1232, 776), primary=True)
            c.text(48, 740, "Point and press the trigger.", 28, MUTED)
        if guide:
            next_title = tuple(STAGES.values())[stage + 1][1] if stage + 1 < len(STAGES) else "Practice"
            c.text(1232, 740, f"Next   /   {next_title}", 30, MUTED, anchor="rm")
        c.text(48, 188, lead, 31, ACCENT, mono=True)
        c.text(48, 256, title, 51)
        c.paragraph(48, 330, instruction, 774, 34, INK)
        c.stick(1042, 304, 130, self.state, contact=True)
        c.text(1042, 491, f"Stick   {magnitude(self.state):.0%}", 30, MUTED, anchor="mm")
        stride = (1232 - 48 + 16) // len(STAGES)
        for i, (label, _, _) in enumerate(STAGES.values()):
            x = 48 + i * stride
            progress = guide.progress if i == stage else int(i < stage)
            c.stage(x, 565, stride - 16, label, progress, i == stage)

    def _test(self, c):
        c.d.line((425, 30, 425, 666), LINE, 2)
        self._movement(c)
        c.text(455, 39, "Calibration", 32)
        c.text(786, 39, "Saved", 30, MUTED, anchor="mm")
        c.text(1060, 39, "New", 30, ACCENT, anchor="mm")
        c.d.line((455, 72, 1240, 72), LINE, 2)
        reasons = self.result.reasons if self.result else {}
        beyond_limit = reasons.get("sprint_threshold") == "Out of range"
        hint = ("Kept both sprint settings. Walk, then run and adjust speed or cadence." if beyond_limit else
                "Walk, then run. Hit both marks on two alternating steps to sprint.")
        highlight = ""
        for i, (field, (label, help_text)) in enumerate(LABELS.items()):
            y = 110 + i * 76
            if contains((444, y - 37, 1248, y + 37), c.cursor):
                hint = help_text
                highlight = field
            value = _value(field, *self._trial_values)
            saved = _value(field, *self._initial)
            reason = reasons.get(field) if saved == value else None
            if field == "sprint_threshold" and beyond_limit:
                reason = f"Walk hit {LIMITS[field][1]:g} km/h limit"
            if i in (3, 6):
                c.d.line((455, y - 38, 867, y - 38), LINE, 2)
            c.text(455, y - 15 if reason else y, label, 30)
            if reason:
                c.text(455, y + 18, reason, 25, MARK)
            c.text(786, y, _formatted(field, saved), 29, MUTED, mono=True, anchor="mm")
            if field == "alignment":
                c.button("toggle", "On" if value else "Off", (884, y - 34, 1236, y + 34),
                         active=value, size=30)
                continue
            low, high, _ = _limits(field)
            c.button(field + "-", "−", (884, y - 35, 960, y + 35), enabled=value > low, size=39)
            c.button(field + "+", "+", (1160, y - 35, 1236, y + 35), enabled=value < high, size=39)
            c.text(1060, y, _formatted(field, value), 33, ACCENT if saved != value else INK,
                   mono=True, anchor="mm")
        c.stick(214, 201, 108, self.state, compare=highlight in ("left", "right"))
        c.text(214, 350, f"Game stick   {magnitude(self.state):.0%}", 30, anchor="mm")
        if highlight == "deadzone":
            self._filter(c)
        else:
            self._pace(c)
        c.paragraph(462, 722, hint, 516, 27, MUTED)
        if self.changed:
            c.button("save", "Save", (1000, 704, 1248, 776), primary=True)
        else:
            c.button("done", "Done", (1000, 704, 1248, 776), primary=True)

    def _filter(self, c):
        slip = max((math.hypot(*self.state["foot" + side]) for side in "LR"
                    if self.state.get("grounded" + side)), default=0.0)
        if not slip:
            status = "At rest"
        elif slip < self.params.deadzone:
            status = "Slide ignored"
        elif slip < self.params.deadzone * DIR_TRUST:
            status = "Direction held"
        else:
            status = "Steering"
        c.text(36, 437, status, 34, ACCENT)
        c.text(36, 526, "Shoe motion", 28)
        c.text(389, 526, f"{slip:.0f}", 28, mono=True, anchor="rm")
        c.meter(36, 389, 566, slip, 2 * LIMITS["deadzone"][1], self.params.deadzone)
        c.text(36, 618, "Filter", 28, MARK)
        c.text(389, 618, f"{self.params.deadzone:g}", 28, MARK, mono=True, anchor="rm")

    def _movement(self, c):
        pace = self.state.get("pace", {})
        if self._pending is not None:
            c.text(214, 45, "Paused", 36, MUTED, anchor="mm")
        elif pace.get("sprinting") and not pace.get("previous"):
            c.d.rounded_rectangle((30, 13, 398, 77), 15, ACCENT)
            for x in (93, 115):
                c.d.line(((x, 30), (x + 14, 45), (x, 60)), BG, 7, joint="curve")
            c.text(245, 45, "Sprinting", 39, BG, anchor="mm")
        else:
            moving = self.state.get("physical_moving", magnitude(self.state) > 0)
            c.text(214, 45, "Walking" if moving else "At rest", 37, INK if moving else MUTED, anchor="mm")

    def _pace(self, c):
        pace = self.state.get("pace", {})
        paired = pace.get("paired")
        if pace.get("previous"):
            c.text(36, 425, "Last stride", 30, MUTED)
            c.text(389, 425, "Sprint" if pace.get("sprinting") else "Walk", 30, anchor="rm")
        else:
            c.text(36, 425, "Live pace" if paired else "Take two steps", 30)
        for y, field, key, label, unit in (
            (495, "sprint_threshold", "speed", "Speed", "km/h"),
            (604, "sprint_cadence", "cadence", "Cadence", "steps/min"),
        ):
            value = pace.get(key, 0)
            target = getattr(self.params, field)
            digits = f"~{value:.1f}" if key == "speed" else f"{value:.0f}"
            c.text(36, y, label, 28, MUTED)
            c.text(389, y, f"{digits if paired else '--'} {unit}", 27, mono=True, anchor="rm")
            c.meter(36, 389, y + 37, value, LIMITS[field][1], target)

    def _tracking_status(self, c):
        state = self.state
        receiver = state.get("receiver_state")
        health = state.get("sensor_health", {})
        title = "Checking sensors"
        message = state.get("status")
        if state.get("connected"):
            title = "Headset tracking lost"
            message = "Keep the headset in view of its tracking system."
        elif receiver == "error":
            title = "Reconnect failed"
            message = state.get("reconnect_error") or "Check the base power and USB cable."
        elif receiver == "disconnected":
            title = "Receiver disconnected"
            message = "Check the base power and USB cable. Tracking resumes when the receiver returns."
        elif receiver == "reconnecting":
            title = "Reconnecting receiver"
            if not message or message.startswith("Reconnecting"):
                message = "Keep the base powered on while the receiver restarts."
        elif receiver == "waiting":
            title = "Tracking paused"
            if "invalid" in health.values():
                message = "Invalid readings. If tracking stays paused, retry the connection."
            elif "missing" in health.values():
                message = "Move to wake the sensors. If they stay silent, reconnect the receiver."
        if not message or message == "starting":
            message = "Waiting for treadmill sensors."
        c.text(48, 216, title, 53)
        c.paragraph(48, 306, message, 663, 33, ERROR if receiver == "error" else MUTED)
        for i, (key, name) in enumerate((("direction", "Direction"), ("left", "Left shoe"), ("right", "Right shoe"))):
            y = 216 + i * 132
            value = health.get(key) if receiver in ("waiting", "error", "streaming") else None
            label, color = {
                "ready": ("Ready", ACCENT), "missing": ("No signal", MARK), "invalid": ("Invalid data", ERROR),
            }.get(value, ("Waiting", MUTED))
            c.text(824, y, name, 30, MUTED)
            c.text(824, y + 54, label, 42, color)
        if self.can_reconnect:
            c.button("reconnect", "Reconnect receiver", (470, 704, 880, 776), primary=True)

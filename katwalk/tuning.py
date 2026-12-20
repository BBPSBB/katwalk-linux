"""Editable values shared by the desktop and wrist HUD."""

import math

from .core.locomotion import CAD_MAX, DIR_TRUST, STEP_TIMEOUT, Params

# Stable profile codes. The OpenXR input packet uses code minus one when held.
SPRINT_BUTTONS = {
    0: "Off",
    1: "Left stick click",
    2: "Right stick click",
    3: "Left X",
    4: "Left Y",
    5: "Right A",
    6: "Right B",
}

# Minimum, maximum and control increment. Existing profiles may have finer values.
LIMITS = {
    "speed_multiplier": (0.2, 3.0, 0.05),
    "deadzone": (0, 300, 5),
    "accuracy": (0.0, 1.0, 0.02),
    "sprint_threshold": (1.0, 12.0, 0.1),
    "sprint_cadence": (int(60 / STEP_TIMEOUT), int(60 * CAD_MAX), 1),
}


def valid_sprint_button(value):
    return type(value) in (int, float) and value in SPRINT_BUTTONS


def validate(key, value):
    if key not in Params.__dataclass_fields__ or isinstance(value, bool):
        raise ValueError("Invalid tuning parameter.")
    if key == "sprint_button":
        if not valid_sprint_button(value):
            raise ValueError("Choose a supported sprint button.")
        return int(value)
    if key == "sprint_enabled":
        if type(value) not in (int, float) or value not in (0, 1):
            raise ValueError("Choose whether to enable automatic sprint.")
        return int(value)
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        raise ValueError("Enter a numeric tuning value.") from None
    if not math.isfinite(number):
        raise ValueError("Tuning values must be finite.")
    if key in LIMITS:
        low, high, _ = LIMITS[key]
        if not low <= number <= high:
            raise ValueError(f"{key} must be between {low} and {high}.")
    return number

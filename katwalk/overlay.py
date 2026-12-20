#!/usr/bin/env python3
"""Draw the wrist panel with Pillow.

katwalk.overlay_xr sends each image to the OpenXR layer and handles clicks
on the controls defined here. See openxr-driver/README.md for the game side.
"""

from __future__ import annotations

import math
from pathlib import Path

from katwalk.tuning import SPRINT_BUTTONS

try:
    from katwalk import __version__ as VERSION
except Exception:  # loaded standalone (tests) without the package on the path
    VERSION = "?"

W, H = 512, 304  # taller: body + a tab/button row at the bottom
SPEED_MAX = 8.0  # km/h-ish mapped to full stick (matches katwalk.core.fusion)
# Mirror desktop_ui without loading Qt in the HUD process.
BG = (17, 20, 16, 255)
EDGE = (102, 118, 83, 255)
ACCENT = (217, 248, 91, 255)
WHITE = (237, 241, 232, 255)
MUTED = (169, 176, 165, 255)
GREEN = (220, 248, 120, 255)
ORANGE = (241, 196, 139, 255)
IDLE = (137, 147, 133, 255)
TRACK = (57, 67, 53, 255)
RED = (255, 192, 175, 255)
PANEL2 = (37, 43, 34, 255)

# --- bottom tab row (buttons that switch the body view) ---
VIEWS = ("DEBUG", "SENSORS", "SETUP", "PROFILE")

# --- DEBUG dashboard: two foot pads + heading dial + output, in a 4-cell row ---
PAD_Y0, SQ = 66, 80  # pad top y + square size (px)
_PAD_CX = (76, 196, 316, 436)  # cell centers: FOOT L, FOOT R, HEADING, OUTPUT
FOOT_MAX = 1000.0  # raw foot-slip count mapped to a pad edge
GRID = (66, 78, 59, 255)
_TAB_Y0, _TAB_Y1 = 246, 292
_RECENTER = (365, _TAB_Y0, 496, _TAB_Y1)
_SETUP_LOCK = _SPRINT_TOGGLE = (296, 47, 492, 86)
_SPD_MINUS = _DZ_MINUS = (296, 94, 344, 133)
_SPD_PLUS = _DZ_PLUS = (444, 94, 492, 133)
_DIST_MINUS, _DIST_PLUS = (296, 141, 344, 180), (444, 141, 492, 180)
_BIND_PREV, _BIND_NEXT = (214, 141, 262, 180), (444, 141, 492, 180)
_REVERT, _SAVE = (260, 194, 371, 235), (381, 194, 492, 235)
_CALIB_CANCEL = (
    181,
    252,
    331,
    294,
)  # CANCEL button (legacy guided-capture, no longer launched)


def _tab_rects():
    n, m, gap = len(VIEWS), 16, 7
    wt = (_RECENTER[0] - m - gap * n) / n
    return [
        (m + i * (wt + gap), _TAB_Y0, m + i * (wt + gap) + wt, _TAB_Y1)
        for i in range(n)
    ]


TABS = _tab_rects()  # (x0, y0, x1, y1) per tab, in image (top-left) coords

def load_fonts():
    from PIL import ImageFont

    home = Path(__file__).with_name("fonts")

    def display(size):
        face = ImageFont.truetype(home / "SpaceGrotesk[wght].ttf", size)
        face.set_variation_by_axes([650])
        return face

    return {"hero": display(86), "h2": display(30), "badge": display(22),
            "body": display(22), "nav": display(19), "title": display(17),
            "label": ImageFont.truetype(home / "IBMPlexMono-Regular.ttf", 15)}


def _ctext(d, cx, y, text, font, fill):
    """draw text horizontally centered on cx."""
    d.text((cx - d.textlength(text, font=font) / 2, y), text, font=font, fill=fill)


def _tint(col, frac=0.20):
    """opaque blend of col over the panel BG, so fills don't punch transparent holes."""
    return tuple(round(BG[i] + (col[i] - BG[i]) * frac) for i in range(3)) + (255,)


def _accent(state):
    return (
        ORANGE if state.get("sprinting") else (GREEN if state.get("moving") else IDLE)
    )


def _square_pad(d, fonts, cx, dotx, doty, accent, label, sub, sub_col):
    """Joystick-square viz: bordered box + crosshair + a dot at (dotx, doty),
    each in [-1, 1] with +y = up (forward)."""
    h = SQ // 2
    cy = PAD_Y0 + h
    x0, y0, x1, y1 = cx - h, cy - h, cx + h, cy + h
    d.rectangle([x0, y0, x1, y1], fill=PANEL2, outline=GRID, width=1)
    d.line([cx, y0, cx, y1], fill=GRID, width=1)
    d.line([x0, cy, x1, cy], fill=GRID, width=1)
    dx = cx + max(-1.0, min(1.0, dotx)) * (h - 6)
    dy = cy - max(-1.0, min(1.0, doty)) * (h - 6)
    d.ellipse([dx - 7, dy - 7, dx + 7, dy + 7], fill=accent, outline=WHITE, width=1)
    _ctext(d, cx, y0 - 19, label, fonts["label"], MUTED)
    _ctext(d, cx, y1 + 6, sub, fonts["label"], sub_col)


def _heading_dial(d, fonts, cx, heading):
    """Compass dial: a needle at the body heading (0° = up), numeric value below."""
    r = SQ // 2
    cy = PAD_Y0 + r
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=PANEL2, outline=GRID, width=1)
    for ang in (0, 90, 180, 270):
        a = math.radians(ang)
        d.line(
            [
                cx + (r - 6) * math.sin(a),
                cy - (r - 6) * math.cos(a),
                cx + r * math.sin(a),
                cy - r * math.cos(a),
            ],
            fill=MUTED,
            width=1,
        )
    if heading is not None:
        a = math.radians(heading)
        nx, ny = cx + (r - 9) * math.sin(a), cy - (r - 9) * math.cos(a)
        d.line([cx, cy, nx, ny], fill=ACCENT, width=3)
        d.ellipse([nx - 4, ny - 4, nx + 4, ny + 4], fill=ACCENT)
    d.ellipse([cx - 3, cy - 3, cx + 3, cy + 3], fill=WHITE)
    _ctext(d, cx, PAD_Y0 - 19, "HEADING", fonts["label"], MUTED)
    _ctext(
        d,
        cx,
        cy + r + 6,
        f"{heading:.0f}°" if heading is not None else "-",
        fonts["label"],
        WHITE,
    )


def _body_debug(d, fonts, state, locked=False):
    """True debug dashboard: both foot sensors as joystick squares, the body-heading dial, and
    the FINAL output stick - plus a numeric readout strip. All live daemon data."""
    fl = state.get("footL") or [0, 0]
    fr = state.get("footR") or [0, 0]
    gl, gr = state.get("groundedL"), state.get("groundedR")
    stick = state.get("stick") or [0, 0]
    hd = state.get("heading")
    spd = float(state.get("speed", 0.0) or 0.0)
    a = _accent(state)
    _square_pad(
        d,
        fonts,
        _PAD_CX[0],
        fl[0] / FOOT_MAX,
        fl[1] / FOOT_MAX,
        GREEN if gl else IDLE,
        "FOOT L",
        f"{int(fl[0])} / {int(fl[1])}",
        GREEN if gl else MUTED,
    )
    _square_pad(
        d,
        fonts,
        _PAD_CX[1],
        fr[0] / FOOT_MAX,
        fr[1] / FOOT_MAX,
        GREEN if gr else IDLE,
        "FOOT R",
        f"{int(fr[0])} / {int(fr[1])}",
        GREEN if gr else MUTED,
    )
    _heading_dial(d, fonts, _PAD_CX[2], hd)
    _square_pad(
        d,
        fonts,
        _PAD_CX[3],
        stick[0],
        stick[1],
        a,
        "OUTPUT",
        f"{stick[0]:+.2f},{stick[1]:+.2f}",
        WHITE,
    )

    # diagnostic strip - the angles that decide direction. HEAD shows "OFF" in red if the daemon
    # isn't reading HMD yaw (so a broken head-comp is visible at a glance).
    direction = state.get("direction")
    hy = state.get("hmd_yaw")
    cols = [
        ("HEAD", "OFF" if hy is None else f"{hy:.0f}°", RED if hy is None else WHITE),
        ("BODY", f"{hd:.0f}°" if hd is not None else "-", WHITE),
        ("MOVE", f"{direction:.0f}°" if direction is not None else "-", WHITE),
        ("SPEED", f"{spd:.1f}", a),
    ]
    for i, (lab, val, col) in enumerate(cols):
        cx = W * (2 * i + 1) / 8
        _ctext(d, cx, 188, lab, fonts["label"], MUTED)
        _ctext(d, cx, 206, val, fonts["body"], col)


SENSORS = (("direction", "Direction"), ("left", "Left shoe"), ("right", "Right shoe"))


def _sensor_rows(state):
    sensors = state.get("sensors") or {}
    for key, name in SENSORS:
        info = sensors.get(key) or {}
        battery, firmware = info.get("battery"), info.get("fw")
        level = f"{battery}%" if battery is not None else "-"
        version = f"v{firmware}" if firmware is not None else "-"
        yield name, level, version


def _body_sensors(d, fonts, state, locked=False):
    hd = state.get("heading")
    fl, fr = state.get("footL") or [0, 0], state.get("footR") or [0, 0]
    stick = state.get("stick") or [0, 0]
    gl, gr = state.get("groundedL"), state.get("groundedR")
    # foot value turns green when that foot is grounded (on the deck)
    rows = [
        ("Heading", f"{hd:.0f}°" if hd is not None else "-", WHITE),
        ("Cadence", f"{state.get('cadence_spm', 0) or 0:.0f} spm", WHITE),
        ("Foot L", f"{int(fl[0])} / {int(fl[1])}", GREEN if gl else WHITE),
        ("Foot R", f"{int(fr[0])} / {int(fr[1])}", GREEN if gr else WHITE),
        ("Stick", f"{stick[0]:+.2f}, {stick[1]:+.2f}", WHITE),
    ]
    for i, (name, value, color) in enumerate(rows):
        y = 40 + i * 28
        d.text((28, y + 5), name, font=fonts["label"], fill=MUTED)
        d.text((160, y), value, font=fonts["body"], fill=color)

    d.line([20, 183, W - 20, 183], fill=GRID)
    for i, (name, level, version) in enumerate(_sensor_rows(state)):
        cx = W * (2 * i + 1) / 6
        _ctext(d, cx, 189, name, fonts["label"], MUTED)
        _ctext(d, cx - 17, 208, level, fonts["body"], WHITE)
        _ctext(d, cx + 42, 213, version, fonts["label"], ACCENT)


def _pill(d, fonts, rect, text, col, filled=True):
    x0, y0, x1, y1 = rect
    d.rounded_rectangle(
        [x0, y0, x1, y1],
        radius=min(12, (y1 - y0) // 2),
        fill=_tint(col) if filled else PANEL2,
        outline=col,
        width=2,
    )
    d.text(((x0 + x1) / 2, (y0 + y1) / 2), text, font=fonts["badge"], fill=col, anchor="mm")


def _stepper(d, fonts, label, minus, plus, val, *, choices=False):
    """A '[-] value [+]' row: label left, ± pills right, value centered between them."""
    cy = (minus[1] + minus[3]) / 2
    d.text((22, cy), label, font=fonts["body"], fill=WHITE, anchor="lm")
    _pill(d, fonts, minus, "‹" if choices else "–", MUTED, filled=False)
    _pill(d, fonts, plus, "›" if choices else "+", MUTED, filled=False)
    d.text(((minus[2] + plus[0]) / 2, cy), val, font=fonts["nav" if choices else "badge"],
           fill=WHITE, anchor="mm")


def _edit_actions(d, fonts, state):
    dirty = state.get("dirty")
    if dirty:
        scopes = []
        if state.get("profile_dirty"):
            scopes.append("game" if state.get("game_name") else "profile")
        if state.get("personal_dirty"):
            scopes.append("global")
        text = "Unsaved · " + " + ".join(scopes)
    elif state.get("game_name"):
        text = "Using game settings" if state.get("game_customized") else "Using shared settings"
    else:
        text = "Using saved profile"
    d.line([20, 187, 492, 187], fill=GRID)
    d.text((22, 215), text, font=fonts["title"], fill=ORANGE if dirty else MUTED, anchor="lm")
    for box, label in ((_REVERT, "Revert"), (_SAVE, "Save")):
        primary = dirty and box == _SAVE
        d.rounded_rectangle(box, radius=8, fill=ACCENT if primary else PANEL2,
                            outline=ACCENT if primary else GRID, width=2)
        color = (BG if primary else WHITE) if dirty else IDLE
        d.text(((box[0] + box[2]) / 2, 215), label, font=fonts["nav"],
               fill=color, anchor="mm")


def _body_profile(d, fonts, state, locked=False):
    p = state.get("params") or {}
    code = p.get("sprint_button")
    enabled = bool(code and p.get("sprint_enabled"))
    d.text((22, 67), "Automatic sprint", font=fonts["body"], fill=WHITE, anchor="lm")
    color = (GREEN if enabled else MUTED) if code else IDLE
    _pill(d, fonts, _SPRINT_TOGGLE, "On" if enabled else "Off", color, filled=bool(code))
    _stepper(d, fonts, "Walking multiplier", _SPD_MINUS, _SPD_PLUS,
             f"{float(p.get('speed_multiplier', 1.0)):.2f}×")
    _stepper(d, fonts, "Sprint button", _BIND_PREV, _BIND_NEXT,
             SPRINT_BUTTONS.get(code, "Choose") if code else "Choose", choices=True)
    _edit_actions(d, fonts, state)


def _body_setup(d, fonts, state, locked=False):
    p = state.get("params") or {}
    d.text((22, 67), "Drag lock", font=fonts["body"], fill=WHITE, anchor="lm")
    _pill(
        d,
        fonts,
        _SETUP_LOCK,
        "Locked" if locked else "Unlocked",
        GREEN if locked else ORANGE,
    )
    _stepper(d, fonts, "Filter · all games", _DZ_MINUS, _DZ_PLUS,
             f"{float(p.get('deadzone', 60)):.0f}")
    _stepper(
        d,
        fonts,
        "Hide distance",
        _DIST_MINUS,
        _DIST_PLUS,
        f"{state.get('_dist', DEFAULT_DIST):.2f}m",
    )
    _edit_actions(d, fonts, state)


def _render_calib(d, fonts, c):
    pcol = c["color"]
    _ctext(
        d, W / 2, 54, f"CALIBRATION   {c['idx']} / {c['total']}", fonts["label"], MUTED
    )
    _ctext(d, W / 2, 86, c["prompt"], fonts["h2"], WHITE)
    _ctext(d, W / 2, 130, c["sub"], fonts["label"], MUTED)
    _ctext(
        d, W / 2, 160, f"{c['phase']}   -   {int(c['rem']) + 1}s", fonts["badge"], pcol
    )
    bx0, bx1, by = 60, W - 60, 206  # remaining-time bar
    d.rounded_rectangle([bx0, by, bx1, by + 10], radius=5, fill=TRACK)
    if c["frac"] > 0:
        d.rounded_rectangle(
            [bx0, by, bx0 + (bx1 - bx0) * c["frac"], by + 10], radius=5, fill=pcol
        )
    _pill(d, fonts, _CALIB_CANCEL, "CANCEL", RED, filled=False)


def _draw_tabs(d, fonts, view, enabled):
    for i, (x0, y0, x1, y1) in enumerate(TABS):
        active = i == view
        d.rounded_rectangle(
            [x0, y0, x1, y1],
            radius=8,
            fill=_tint(ACCENT) if active else PANEL2,
            outline=ACCENT if active else GRID,
            width=2 if active else 1,
        )
        d.text(((x0 + x1) / 2, (y0 + y1) / 2), VIEWS[i].title(), font=fonts["title"],
               fill=ACCENT if active else WHITE, anchor="mm")
    x0, y0, x1, y1 = _RECENTER
    d.rounded_rectangle(_RECENTER, radius=8, fill=ACCENT if enabled else TRACK)
    d.text(((x0 + x1) / 2, (y0 + y1) / 2), "Recenter", font=fonts["nav"],
           fill=BG if enabled else MUTED, anchor="mm")


_BODIES = (_body_debug, _body_sensors, _body_setup, _body_profile)


def render(state, fonts, flash=False, view=0, locked=True, calib=None):
    from PIL import Image, ImageDraw

    im = Image.new(
        "RGBA", (W, H), (0, 0, 0, 0)
    )  # transparent outside the rounded panel
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([1, 1, W - 2, H - 2], radius=24, fill=BG, outline=EDGE, width=2)

    # header: brand · connection dot · active profile
    d.text((20, 21), "KAT Walk", font=fonts["nav"], fill=WHITE, anchor="lm")
    hr = state.get("hr")
    if hr:
        txt = f"{int(hr)} bpm"
        pw = d.textlength(txt, font=fonts["label"])
        d.text((W - 24 - pw, 21), txt, font=fonts["label"], fill=WHITE, anchor="lm")
        dotx = W - 24 - pw - 16
    else:
        dotx = W - 32
    d.ellipse([dotx, 16, dotx + 9, 25], fill=GREEN if state.get("connected") else RED)
    title = state.get("game_name") or state.get("profile_name") or f"v{VERSION}"
    title = " ".join(title.split())[:128]
    if d.textlength(title, font=fonts["title"]) > dotx - 136:
        title = title[:32]
        while d.textlength(title + "…", font=fonts["title"]) > dotx - 136:
            title = title[:-1]
        title += "…"
    d.text((122, 21), title, font=fonts["title"], fill=MUTED, anchor="lm")
    d.line([20, 39, W - 20, 39], fill=GRID)

    if calib is not None:  # guided calibration capture overrides everything
        _render_calib(d, fonts, calib)
        return im

    if flash:  # recenter confirmation toast - overrides the body
        tw = d.textlength("RECENTERED", font=fonts["h2"])
        d.rounded_rectangle(
            [(W - tw) / 2 - 28, 104, (W + tw) / 2 + 28, 158], radius=27, fill=GREEN
        )
        _ctext(d, W / 2, 112, "RECENTERED", fonts["h2"], (7, 18, 14, 255))
    elif state.get("_error"):
        _ctext(d, W / 2, 120, state["_error"], fonts["body"], RED)
    elif not state.get("connected"):
        _ctext(d, W / 2, 130, state.get("status", "disconnected"), fonts["body"], MUTED)
    else:
        _BODIES[view % len(_BODIES)](d, fonts, state, locked)

    _draw_tabs(d, fonts, view, state.get("connected") and not flash and not state.get("_error"))
    return im


DEFAULT_DIST = (
    0.65  # m: default visibility distance shown before the conf value arrives
)


def demo_state(t):
    """Synthetic animated locomotion state for --demo (no hardware needed). Loops every 22s:
    idle -> walk -> sprint -> ramp down -> idle, with the heading sweeping and a recenter
    toast firing ~every 10s, so the whole HUD can be previewed in VR with just SteamVR.
    """
    c = t % 22.0
    if c < 3:
        speed = 0.0
    elif c < 10:
        speed = (c - 3) / 7.0 * 7.8  # ramp up through walk into sprint
    elif c < 14:
        speed = 7.8  # hold sprint
    elif c < 20:
        speed = 7.8 * (1.0 - (c - 14) / 6.0)  # ramp back down
    else:
        speed = 0.0
    speed = max(0.0, speed)
    moving = speed > 0.1
    return {
        "connected": True,
        "status": "demo",
        "speed": round(speed, 2),
        "moving": moving,
        "sprinting": speed >= 6.0,
        "cadence_spm": round(40 + speed * 16) if moving else 0,
        "heading": round((t * 18.0) % 360.0, 1),
        "direction": round((t * 18.0) % 360.0, 1),
        "stick": [
            round(math.sin(t * 0.8) * speed / 8.0, 2),
            round(math.cos(t * 0.8) * speed / 8.0, 2),
        ],
        "footL": [round(320 * math.sin(t * 4)), round(700 * (speed / 8.0))],
        "footR": [round(-320 * math.sin(t * 4)), round(700 * (speed / 8.0))],
        "groundedL": moving and int(t * 2) % 2 == 0,
        "groundedR": moving and int(t * 2) % 2 == 1,
        "battery": 82,
        "fw": 5,
        "sensors": {
            "direction": {"battery": 82, "fw": 4},
            "left": {"battery": 90, "fw": 5},
            "right": {"battery": 85, "fw": 5},
        },
        "params": {"sprint_threshold": 6.0},
        "recenter_seq": int((t + 4.0) / 10.0),  # flips ~every 10s -> fires the toast
        "hr": round(72 + speed * 7),  # demo heart rate: rises with pace
    }


def _hud_signature(state, flash, view, locked, calib):
    """Only invalidate the frame when the visible view changes."""
    header = (bool(state.get("connected")), state.get("hr"), state.get("game_name"),
              state.get("profile_name"), state.get("_error"))
    if calib is not None:
        return header, "calib", tuple(calib.items())
    if flash:
        return header, view, "recenter"
    if not state.get("connected"):
        return header, view, state.get("status")
    if VIEWS[view] in ("SETUP", "PROFILE"):
        params = state.get("params") or {}
        changes = (state.get("dirty"), state.get("personal_dirty"),
                   state.get("profile_dirty"), state.get("game_customized"))
        if VIEWS[view] == "PROFILE":
            return (header, view, changes, params.get("speed_multiplier"),
                    params.get("sprint_enabled"), params.get("sprint_button"))
        return header, view, changes, locked, state.get("_dist"), params.get("deadzone")
    readings = (
        tuple(state.get("footL") or ()), tuple(state.get("footR") or ()),
        state.get("groundedL"), state.get("groundedR"), tuple(state.get("stick") or ()),
    )
    heading = state.get("heading")
    if VIEWS[view] == "SENSORS":
        return (header, view, readings, None if heading is None else round(heading),
                state.get("cadence_spm"), tuple(_sensor_rows(state)))
    return (header, view, readings, heading, state.get("direction"), state.get("hmd_yaw"),
            round(float(state.get("speed") or 0), 1), _accent(state))

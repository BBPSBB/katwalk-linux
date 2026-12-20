"""Drawing primitives for the independent, eye-level OpenXR room."""

from functools import lru_cache
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .overlay_xr import ROOM_SIZE

ACCENT, INK, MUTED = "#d9f85b", "#edf1e8", "#a9b0a5"
BG, LINE, ERROR, MARK = "#111410", "#3b4735", "#ffc0af", "#f1c48b"


@lru_cache(maxsize=32)
def _font(size, mono=False):
    family = "IBMPlexMono-Regular.ttf" if mono else "SpaceGrotesk[wght].ttf"
    font = ImageFont.truetype(str(Path(__file__).with_name("fonts") / family), size)
    if not mono:
        font.set_variation_by_axes([600])
    return font


def contains(box, point):
    return point is not None and box[0] <= point[0] <= box[2] and box[1] <= point[1] <= box[3]


@lru_cache(maxsize=2)
def _dial(radius):
    # Render the static graticule once with antialiasing. Keep the live vector
    # in stick coordinates, independent of the wearer's current heading.
    r = radius * 2
    c = r + 24
    image = Image.new("RGBA", (2 * c, 2 * c))
    d = ImageDraw.Draw(image)
    def circle(size):
        return c - size, c - size, c + size, c + size
    for level in range(r, 0, -2):
        # Echo the shallow illuminated deck in the desktop motion view.
        amount = (1 - level / r) ** 2
        shade = tuple(round(v + amount * delta) for v, delta in ((24, 44), (31, 51), (22, 23)))
        d.ellipse(circle(level), shade)
    d.ellipse(circle(r), outline="#819171", width=4)
    for level in (.25, .5, .75):
        d.ellipse(circle(int(level * r)), outline="#394733", width=3)
    for i in range(60):
        a = i * math.tau / 60
        x, y = math.sin(a), -math.cos(a)
        inset = r if not i % 15 else 22 if not i % 5 else 10
        d.line((c + x * (r - inset), c + y * (r - inset), c + x * r, c + y * r),
               "#4a5a41" if inset == r else "#849477", 3)
    d.polygon([(c - 18, 30), (c, 5), (c + 18, 30)], INK)
    return image.resize((c, c), Image.Resampling.LANCZOS)


def magnitude(state):
    value = math.hypot(*state.get("stick", (0, 0)))
    return min(1.0, value) if value >= .05 else 0


class Canvas:
    """Use one geometry for each painted control and its controller hit box."""

    def __init__(self, cursor):
        self.cursor = cursor
        self.targets = {}
        self.image = Image.new("RGBA", ROOM_SIZE)
        self.d = ImageDraw.Draw(self.image)
        w, h = ROOM_SIZE
        self.d.rounded_rectangle((0, 0, w - 1, h - 1), 36, BG, "#58674c", 3)
        self.d.line((32, 686, w - 32, 686), LINE, 2)

    def text(self, x, y, value, size=32, color=INK, *, mono=False, anchor="lm"):
        self.d.text((x, y), value, color, _font(size, mono), anchor=anchor)

    def paragraph(self, x, y, value, width, size=32, color=MUTED):
        line = ""
        for word in value.split():
            trial = (line + " " + word).strip()
            if line and self.d.textlength(trial, _font(size)) > width:
                self.text(x, y, line, size, color)
                y += size + 10
                line = word
            else:
                line = trial
        if line:
            self.text(x, y, line, size, color)
        return y + size + 10

    def button(self, key, label, box, *, enabled=True, active=False, primary=False, size=32):
        if enabled:
            self.targets[key] = box
        hover = enabled and contains(box, self.cursor)
        bg, fg, edge = "#252b22", INK, LINE
        if not enabled:
            bg, fg = "#1b2019", "#899385"
        elif primary:
            bg, fg, edge = "#e7ff8c" if hover else ACCENT, "#1b240a", ACCENT
        elif active:
            bg, fg, edge = "#304020", ACCENT, ACCENT
        elif hover:
            bg = "#34402a"
        self.d.rounded_rectangle(box, 18, bg, INK if hover else edge, 4 if hover else 2)
        x, y, r, b = box
        self.text((x + r) / 2, (y + b) / 2, label, size, fg, anchor="mm")

    def stage(self, left, y, width, label, progress, current):
        x = left + width / 2
        end = left + round(width * progress)
        self.d.line((left, y, left + width, y), LINE, 7)
        if progress > 0:
            self.d.line((left, y, end, y), ACCENT, 7)
        if current:
            self.d.ellipse((end - 11, y - 11, end + 11, y + 11), ACCENT, BG, 2)
        self.text(x, y + 48, label, 30, ACCENT if current else MUTED, anchor="mm")

    def meter(self, left, right, y, value, limit, threshold=None):
        def at(number):
            return left + round((right - left) * min(1., max(0., number / limit)))
        self.d.rounded_rectangle((left, y - 9, right, y + 9), 8, LINE)
        if at(value) > left:
            self.d.rounded_rectangle((left, y - 9, at(value), y + 9), 8, ACCENT)
        if threshold is not None:
            x = at(threshold)
            self.d.rectangle((x - 6, y - 16, x + 6, y + 16), BG)
            self.d.rectangle((x - 3, y - 16, x + 3, y + 16), MARK)

    def stick(self, cx, cy, r, state, *, compare=False, contact=False):
        face = _dial(r)
        self.image.paste(face, (cx - r - 12, cy - r - 12), face)
        if contact:
            for side, sign in (("L", -1), ("R", 1)):
                grounded = state.get("grounded" + side)
                sole = [(cx + sign * x, cy + y) for x, y in (
                    (40, 4), (54, 7), (63, 24), (61, 43), (47, 64),
                    (45, 80), (35, 86), (22, 82), (19, 70), (25, 50),
                    (23, 24), (29, 10), (40, 4))]
                color = ACCENT if grounded else "#849477"
                self.d.polygon(sole, "#506632" if grounded else "#1c281a", color, width=3)
                for y in (22, 33):
                    self.d.line((cx + sign * 32, cy + y, cx + sign * 52, cy + y + 5), color, 3)
                self.d.line((cx + sign * 25, cy + 61, cx + sign * 42, cy + 64), color, 3)
        for key, color, size in (("uncorrected_stick", MARK, 4), ("stick", ACCENT, 8)):
            if key != "stick" and not compare:
                continue
            x, y = state.get(key, (0, 0))
            if math.hypot(x, y) >= .05:
                tx, ty = cx + x * r, cy - y * r
                self.d.line((cx, cy, tx, ty), color, size)
                self.d.ellipse((tx - 11, ty - 11, tx + 11, ty + 11),
                               color if key == "stick" else BG, color, 4)
        self.d.ellipse((cx - 8, cy - 8, cx + 8, cy + 8), INK)

    def finish(self):
        if self.cursor:
            x, y = self.cursor
            # Keep the symbol under the laser legible while holding a stepper.
            self.d.ellipse((x - 21, y - 21, x + 21, y + 21), outline=BG, width=6)
            self.d.ellipse((x - 19, y - 19, x + 19, y + 19), outline=INK, width=3)
        return self.image

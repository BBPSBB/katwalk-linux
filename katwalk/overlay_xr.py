#!/usr/bin/env python3
"""katwalk-linux in-VR overlay - OpenXR backend (SteamVR-free).

The same HUD brain as katwalk.overlay (render(), tabs, steppers) but instead of a SteamVR
IVROverlay it talks to the katwalk OpenXR API layer over shared memory in /tmp/katwalk:

  hud    (we write): 76-byte header + RGBA frame; the layer uploads it into the in-game quad
  laser  (we read):  ray-cast hits, plus trigger clicks for older layers
  buttons-v1 (we read): ordered button changes, independent of cursor motion

The layer owns placement (hand anchor + facing gate, tuned via ~/.config/katwalk/hud.conf); we own
pixels + click handling. Struct layouts mirror openxr-driver/src/katwalk_shm.h - keep in sync.

Usage:
    .venv/bin/python -m katwalk.overlay_xr [--port 8770] [--demo]
"""

from __future__ import annotations

import argparse
import fcntl
import os
import struct
import time
import tempfile
from pathlib import Path

from katwalk import control, tuning
from katwalk.io import transport
from katwalk.overlay import (
    ACCENT,
    H,
    TABS,
    VIEWS,
    W,
    _BIND_NEXT,
    _BIND_PREV,
    _DIST_MINUS,
    _DIST_PLUS,
    _DZ_MINUS,
    _DZ_PLUS,
    _RECENTER,
    _REVERT,
    _SAVE,
    _SETUP_LOCK,
    _SPD_MINUS,
    _SPD_PLUS,
    _SPRINT_TOGGLE,
    _hud_signature,
    demo_state,
    load_fonts,
    render,
)

DIR = "/tmp/katwalk"  # ephemeral per-session shm pipes (hud frames, laser, poses) - NOT settings
CONF = os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
    "katwalk",
    "hud.conf",
)  # persistent host settings, shared with the layer through hud-settings-v1
DIST_MIN, DIST_MAX, DIST_STEP = 0.2, 1.5, 0.05

DEFAULT_CONF = """\
# katwalk wrist HUD - live-tunable while the game runs (reloaded ~1x/s on mtime change)
hand = 0                  # 0=left  1=right
offset = 0.0, 0.02, 0.10  # panel origin in grip space, meters (x,y,z) - drag in VR to adjust
rot = -90, 0, 0           # panel rotation in grip space, degrees (X,Y,Z)
width = 0.13              # panel width in meters
face_show = 0.50          # show when panel-normal . toward-face exceeds this
face_hide = 0.30          # hide when it falls below this
max_dist = 0.65           # hide when the hand is farther than this from the face (m)
hold = 6                  # frames a show/hide flip must persist
always = 0                # 1 = ignore the gate entirely (placement tuning aid)
drag_locked = 1           # 1 = refuse drag-to-move
"""


def ensure_conf() -> None:
    """Seed a commented default hud.conf on first run (never overwrites an existing one)."""
    if not os.path.exists(CONF):
        os.makedirs(os.path.dirname(CONF), exist_ok=True)
        with open(CONF, "x") as fh:
            fh.write(DEFAULT_CONF)
        print(f"[overlay-xr] wrote default {CONF}")


def read_conf(key: str, default: float) -> float:
    """Read one numeric key from hud.conf (the layer live-reloads the same file)."""
    try:
        with open(CONF) as fh:
            for line in fh:
                if line.split("=")[0].strip() == key:
                    return float(line.split("=")[1].split("#")[0].strip())
    except (OSError, ValueError, IndexError):
        pass
    return default


def write_conf(key: str, text: str) -> None:
    """Replace one host setting atomically and leave hand placement untouched."""
    ensure_conf()
    path = Path(CONF).resolve()
    lines = path.read_text().splitlines()
    out = [line for line in lines if line.partition("=")[0].strip() != key]
    out.append(f"{key} = {text}")
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as temp:
        source = Path(temp.name)
        try:
            temp.write("\n".join(out) + "\n")
            temp.close()
            source.replace(path)
        finally:
            source.unlink(missing_ok=True)


def read_max_dist() -> float:
    distance = read_conf("max_dist", 0.65)
    return distance if DIST_MIN <= distance <= DIST_MAX else 0.65


def write_max_dist(val: float) -> None:
    write_conf("max_dist", f"{val:.2f}")


SETTINGS = struct.Struct("<IIfI")


class WristSettings:
    """Host owns user choices. The game may have an entirely different XDG home."""

    def __init__(self):
        self.mm = transport.open_shared(Path(DIR) / "hud-settings-v1", SETTINGS.size, write=True)
        self.reload()

    def reload(self):
        # The old 'locked = 0' was also written automatically on first use.
        # Only an explicit choice after this upgrade may unlock the panel.
        self.locked = read_conf("drag_locked", 1) != 0
        self.distance = read_max_dist()
        seq = (SETTINGS.unpack(self.mm[:])[3] + 1) & UINT32_MASK or 1
        self.mm[:12] = struct.pack("<IIf", seq, self.locked, self.distance)
        self.mm[12:] = struct.pack("<I", seq)

    def toggle(self):
        write_conf("drag_locked", str(int(not self.locked)))
        self.reload()

    def adjust(self, increase):
        distance = self.distance + (DIST_STEP if increase else -DIST_STEP)
        write_max_dist(min(DIST_MAX, max(DIST_MIN, distance)))
        self.reload()


# struct KatHud: 5x u32 (seq_start,w,h,visible,anchor) + f32 width_m + 12x f32 + u32 seq_end
HUD_HDR = struct.Struct("<5If12fI")
# Fixed per-mode geometry, mirrored in katwalk_shm.h. Never size a mapping
# or accept coordinates based on untrusted values read from the frame.
ROOM_SIZE = (1280, 800)
LASER = struct.Struct("<3I2fI")  # seq,event,button,x,y,on_panel
RING = struct.Struct("<QII")  # session generation, head, capacity
CAPACITY = 32
RING_SIZE = RING.size + CAPACITY * LASER.size
UINT32_MASK = (1 << 32) - 1
EV_MOVE, EV_DOWN, EV_UP = 0, 1, 2
BTN_TRIGGER, BTN_GRIP = 0, 1
IDENTITY = (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0)


class HudWriter:
    """Publish a fixed-size wrist or private room frame with a torn-read guard."""

    def __init__(self, *, room=False):
        self.size = ROOM_SIZE if room else (W, H)
        self.placement = (3, 1.0) if room else (1, 0.13)
        self.room = room
        self.revision = 0
        self.scene = None
        self.frame_bytes = self.size[0] * self.size[1] * 4
        self.mm = transport.open_shared(Path(DIR) / "hud", HUD_HDR.size + self.frame_bytes, write=True)

    def publish(self, rgba: bytes | None, *, scene=(0.0, False, 0.0)):
        if rgba is None:
            if not self.room or not self.revision:
                raise ValueError("Missing panel pixels.")
            if scene == self.scene:
                return
        elif len(rgba) != self.frame_bytes:
            raise ValueError("Unexpected frame size.")
        transform = IDENTITY
        if self.room:
            # Room-only transform slots carry viewer motion independently
            # of the panel texture. All revision numbers fit exactly in f32.
            x, active, z = scene
            if not (abs(x) <= 100000 and abs(z) <= 100000 and active in (0, 1)):
                raise ValueError("Invalid practice position.")
            if rgba is not None:
                self.revision = self.revision % 0xffffff + 1
            transform = (self.revision, 0, 0, x, 0, 1, 0, active, 0, 0, 1, z)
            self.scene = scene
        # Use the previous committed value even when restarting the overlay mid-game.
        end = HUD_HDR.size - 4
        seq = (struct.unpack_from("<I", self.mm, end)[0] + 1) & UINT32_MASK
        header = HUD_HDR.pack(seq, *self.size, 1, *self.placement, *transform, seq)
        self.mm[:end] = header[:end]
        if rgba is not None:
            self.mm[HUD_HDR.size :] = rgba
        self.mm[end:HUD_HDR.size] = header[end:]


class LaserReader:
    """Keep the freshest cursor and drain button edges in publication order."""

    def __init__(self, *, room=False):
        self.width, self.height = ROOM_SIZE if room else (W, H)
        self.mm = None
        self.last_seq = None
        self.generation = None
        self.head = 0
        # Discard earlier clicks only for a session already running at startup.
        self._buttons(prime=True)

    def _pointer(self):
        if self.mm is not None and not self.mm.current():
            self.mm.close()
            self.mm = None
            self.last_seq = None
        if self.mm is None:
            try:
                self.mm = transport.open_shared(Path(DIR) / "laser", LASER.size)
            except OSError:
                return None
        snapshot = self.mm[:]
        seq, event, button, x, y, on_panel = LASER.unpack(snapshot)
        if seq == self.last_seq or self.mm[:] != snapshot:
            return None
        first = self.last_seq is None
        self.last_seq = seq
        if first:  # stale event from a previous run - swallow it
            return None
        return event, button, x, y, on_panel

    def _buttons(self, *, prime=False):
        path = Path(DIR) / "buttons-v1"
        try:
            with transport.shared_directory(path.parent) as (directory, private):
                fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                             dir_fd=directory)
                try:
                    info = os.fstat(fd)
                    transport.check_file(info, private, path)
                    if info.st_size != RING_SIZE:
                        return None
                    # The layer holds LOCK_EX throughout its session. A crashed
                    # game can leave an intact ring behind for a legacy game.
                    try:
                        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    except BlockingIOError:
                        return self._drain(fd, prime)
                finally:
                    os.close(fd)
        except OSError:
            return None
        return None

    def _drain(self, fd, prime):
        data = os.pread(fd, RING_SIZE, 0)
        if len(data) != RING_SIZE:
            return []
        generation, head, capacity = RING.unpack_from(data)
        if not generation or capacity != CAPACITY:
            return []
        previous = self.head if self.generation == generation else 0
        count = min((head - previous) & UINT32_MASK, capacity)
        events = []
        if not prime:
            for index in range(head - count + 1, head + 1):
                offset = RING.size + ((index - 1) % capacity) * LASER.size
                seq, event, button, x, y, on_panel = LASER.unpack_from(data, offset)
                if seq != (index & UINT32_MASK) or event not in (EV_DOWN, EV_UP):
                    return []  # Slot being reused. Retry without consuming this batch.
                events.append((event, button, x, y, on_panel))
        if os.pread(fd, RING.size, 0) != data[:RING.size]:
            return []
        self.generation, self.head = generation, head
        return events

    def poll(self):
        pointer = self._pointer()
        events = self._buttons()
        if events is None:
            events = [pointer] if pointer else []
        elif pointer and pointer[0] == EV_MOVE:
            events.append(pointer)
        # Both event sources are writable by the game. A nonfinite hit must
        # never reach the cursor's integer conversion or hit testing.
        return [e for e in events if not e[4] or (0 <= e[2] < self.width and 0 <= e[3] < self.height)]


def _edit(port, state, path, **changes):
    target = state.get("edit_target")
    if not target:
        return
    result = control.request(port, path, {"edit_target": target, **changes}, timeout=0.5)
    # Reflect the confirmed values before the next poll, even for rapid clicks.
    state.update(result)


def _adjust(port, state, key, increase):
    low, high, step = tuning.LIMITS[key]
    current = (state.get("params") or {}).get(key)
    if current is None:
        return
    value = current + (step if increase else -step)
    _edit(port, state, "/set", **{key: round(min(high, max(low, value)), 2)})


def _click(port, state, settings, view, x, y, blocked=False):
    def hit(r):
        return r[0] <= x <= r[2] and r[1] <= y <= r[3]

    for index, tab in enumerate(TABS):
        if hit(tab):
            return index
    if blocked or not state.get("connected"):
        return view
    if hit(_RECENTER):
        control.request(port, "/recenter", {"edit_target": state.get("edit_target")}, timeout=0.5)
    elif VIEWS[view] in ("PROFILE", "SETUP") and (hit(_SAVE) or hit(_REVERT)):
        if state.get("dirty"):
            _edit(port, state, "/save" if hit(_SAVE) else "/revert")
    elif VIEWS[view] == "PROFILE":
        params = state.get("params") or {}
        binding = params.get("sprint_button")
        if hit(_SPRINT_TOGGLE) and binding in tuning.SPRINT_BUTTONS and binding:
            _edit(port, state, "/set", sprint_enabled=int(not params.get("sprint_enabled")))
        elif hit(_BIND_PREV) or hit(_BIND_NEXT):
            choices = [code for code in tuning.SPRINT_BUTTONS if code]
            forward = hit(_BIND_NEXT)
            index = choices.index(binding) if binding in choices else (-1 if forward else 0)
            code = choices[(index + (1 if forward else -1)) % len(choices)]
            _edit(port, state, "/set", sprint_button=code)
        elif hit(_SPD_MINUS) or hit(_SPD_PLUS):
            _adjust(port, state, "speed_multiplier", hit(_SPD_PLUS))
    elif VIEWS[view] == "SETUP":
        if hit(_SETUP_LOCK):
            settings.toggle()
        elif hit(_DZ_MINUS) or hit(_DZ_PLUS):
            _adjust(port, state, "deadzone", hit(_DZ_PLUS))
        elif hit(_DIST_MINUS) or hit(_DIST_PLUS):
            settings.adjust(hit(_DIST_PLUS))
    return view


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--demo", action="store_true", help="synthetic data (no daemon)")
    args = ap.parse_args()

    fonts = load_fonts()
    ensure_conf()
    hud = HudWriter()
    laser = LaserReader()

    view = 0
    settings = WristSettings()
    check_settings = 0.0
    error_until = 0.0
    target = None
    last_sig = None
    last_seq = None
    last_pub = 0.0
    cursor = None  # last on-panel laser hit (image px)
    cursor_t = 0.0
    flash_until = 0.0
    state = {"connected": False, "status": "connecting…"}
    state_next = 0.0
    start = time.monotonic()
    print(
        f"katwalk overlay (OpenXR backend) up - frames -> {DIR}/hud, clicks <- {DIR}/laser"
    )

    while True:
        now = time.monotonic()
        if now >= check_settings:
            # The desktop can rescue a hidden panel by increasing its distance.
            if read_max_dist() != settings.distance:
                settings.reload()
            check_settings = now + 0.5
        if args.demo:
            state = demo_state(now - start)
        elif now >= state_next:
            try:
                state = control.request(args.port, "/state")
            except (OSError, ValueError):
                # ./run can launch the HUD before the daemon has bound its port.
                state = {"connected": False, "game_connected": False, "status": "Waiting for KAT Walk"}
            state_next = now + 0.07
        if not args.demo and not state.get("game_connected"):
            # Keep polling for a new game without rendering invisible telemetry.
            target = None
            if last_sig != ("idle", None):
                waiting = {"connected": False, "status": "Waiting for OpenXR"}
                hud.publish(render(waiting, fonts, view=view, locked=settings.locked).tobytes())
                last_sig = ("idle", None)
                cursor = None
            time.sleep(0.25)
            continue
        if state.get("edit_target") != target:
            # Never apply queued clicks from a previous game to the new title.
            target = state.get("edit_target")
            laser.poll()
            flash_until = error_until = 0.0
            last_seq = None
        seq = state.get("recenter_seq")
        if seq is not None and seq != last_seq:
            if last_seq is not None:
                flash_until = now + 1.6
            last_seq = seq
        flashing = now < flash_until
        for event, button, x, y, on_panel in laser.poll():
            if on_panel:
                cursor, cursor_t = (x, y), now
            if event == EV_DOWN and button == BTN_TRIGGER and on_panel:
                try:
                    previous_view = view
                    view = _click(args.port, state, settings, view, x, y, flashing or now < error_until)
                    if previous_view != view or state.get("edit_target") != target:
                        # The remaining hits belong to the previous controls.
                        break
                except (OSError, ValueError):
                    error_until = now + 1.6

        disp = dict(state, _dist=settings.distance)
        if now < error_until:
            disp["_error"] = "Could not apply. Try again."
        if state.get("heading") is not None:
            rel = float(state["heading"]) - (state.get("cal_offset") or 0.0)
            disp["heading"] = round((rel + 180.0) % 360.0 - 180.0, 1)
        # cursor: fresh laser hit -> draw a dot; quantized + throttled so hand jitter can't
        # spam GPU uploads (each publish costs the layer one bounded swapchain upload)
        cur_fresh = cursor is not None and (now - cursor_t) < 0.4
        cur_q = (int(cursor[0] // 5), int(cursor[1] // 5)) if cur_fresh else None
        sig = (_hud_signature(disp, flashing, view, settings.locked, None), cur_q)
        if sig != last_sig and (
            sig[0] != (last_sig or (None,))[0] or now - last_pub > 0.08
        ):
            im = render(disp, fonts, flash=flashing, view=view, locked=settings.locked)
            if cur_fresh:
                from PIL import ImageDraw

                d = ImageDraw.Draw(im)
                cx, cy = cursor
                d.ellipse(
                    [cx - 6, cy - 6, cx + 6, cy + 6],
                    outline=ACCENT,
                    width=2,
                )
                d.ellipse([cx - 2, cy - 2, cx + 2, cy + 2], fill=(255, 255, 255, 255))
            hud.publish(im.tobytes())
            last_sig, last_pub = sig, now
        time.sleep(1 / 60.0)


if __name__ == "__main__":
    raise SystemExit(main())

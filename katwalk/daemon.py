#!/usr/bin/env python3
"""Read treadmill sensors, publish locomotion and serve the session controls.

Use the desktop app for guided motion capture.
"""

from __future__ import annotations

import argparse
import errno
import fcntl
import glob
import os
import select
import signal
import struct
import subprocess
import sys
import threading
import time
from collections import deque
from contextlib import ExitStack, contextmanager
from dataclasses import asdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from katwalk.core.parser import HEADER, parse  # noqa: E402
from katwalk.core.locomotion import LocomotionModel  # noqa: E402
from katwalk.core.fusion import stick_from_state  # noqa: E402
from katwalk.io.gamepad import VirtualGamepad  # noqa: E402
from katwalk.io.xr_pose import HmdYaw  # noqa: E402
from katwalk import __version__, config, control  # noqa: E402
from katwalk.profile_edits import ProfileEdits  # noqa: E402
from katwalk.io.driverlink import StickWriter  # noqa: E402
from katwalk.io import devices, driverlink, reconnect, transport  # noqa: E402

FRAME = 32
INIT = (
    bytes((0x1F, 0x55, 0xAA, 0, 0, 0x31)),
    bytes((0x1F, 0x55, 0xAA, 0, 0, 0x05)),
    bytes((0x1F, 0x55, 0xAA, 0, 0, 0x21)),
    bytes((0x1F, 0x55, 0xAA, 0, 0, 0x31)),
)
POLL = bytes(
    (0x1F, 0x55, 0xAA, 0, 0, 0x30)
)  # kicks/keeps the receiver stream + body link
VIB_OFF = bytes((0x1F, 0x55, 0xAA, 0, 0, 0xA0, 0x00, 0x02, 0x00, 0x00))
# Short base-motor buzz to CONFIRM a recenter (KAT's app vibrates on recenter too). Uses the
# a1 vibration command, NOT the a0 form above - a0 is sleep/vib-stop and would risk sleeping
# the device mid-session. Intensity 0x00A6 = level 1 of 5 (protocol capture: intensity=level*166;
# level 5 = 0x0341 shook the whole floor) - a confirmation tick, not an earthquake. Off = 0x0000.
VIB_PULSE_ON = bytes((0x1F, 0x55, 0xAA, 0, 0, 0xA1, 0x00, 0x02, 0x00, 0xA6))
VIB_PULSE_OFF = bytes((0x1F, 0x55, 0xAA, 0, 0, 0xA1, 0x00, 0x02, 0x00, 0x00))
STOP = bytes((0x1F, 0x55, 0xAA, 0, 0, 0x31))
RECOVERY_ATTEMPTS = (
    3  # re-wake this many times if the rig comes up mis-moded (Receiver._assess)
)
REC_DIR = Path(__file__).resolve().parent.parent / "recordings"

SLEEPER = str(Path(__file__).resolve().parent / "io" / "sleeper.py")
# Each of the three motion channels normally reports at ~48 Hz. Allow 12
# missed reports for jitter, independently of slow battery/status messages.
STALL_S = 0.25
ASSESS_S = 1.5  # Also require a full assessment period to declare a live fault or recovery.
ARMBAND_TIMEOUT_S = 5.0
CHANNELS = {"body": "body", "foot_left": "left shoe", "foot_right": "right shoe"}
SENSOR_KEYS = {"body": "direction", "foot_left": "left", "foot_right": "right"}


def _valid_motion(frame):
    if frame.kind == "body":
        return bool(frame.quat) and 0.9**2 <= sum(v * v for v in frame.quat) <= 1.1**2
    return frame.foot is not None


class _Detached(Exception):
    """The HID descriptor can no longer produce reports."""


def _read_hid(fd):
    try:
        buf = os.read(fd, 64)
    except (BlockingIOError, InterruptedError):
        return None
    except OSError as exc:
        raise _Detached from exc
    if not buf:
        raise _Detached
    return parse(align(buf))


@contextmanager
def session_lock():
    """Reserve this user's treadmill even if another instance uses a different port."""
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR") or Path.home() / ".cache")
    runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(runtime / "katwalk-session.lock", os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def kill_sleeper() -> None:
    """Stop a background sleeper from a prior stop and WAIT for it to exit, so its
    usbfs handles close (kernel auto-reattaches usbhid)."""
    with ExitStack() as handles:
        pending = set()
        for name in glob.glob("/proc/[0-9]*/cmdline"):
            path = Path(name)
            try:
                if path.stat().st_uid != os.getuid():
                    continue
                # Bind the signal to the process identity, even if its PID is reused.
                fd = os.pidfd_open(int(path.parent.name))
                try:
                    if not os.path.samefile(path.parent / "exe", "/proc/self/exe"):
                        continue
                    argv = path.read_bytes().split(b"\0")
                    if len(argv) > 1 and argv[1] == os.fsencode(SLEEPER):
                        signal.pidfd_send_signal(fd, signal.SIGTERM)
                        pending.add(fd)
                        handles.callback(os.close, fd)
                finally:
                    if fd not in pending:
                        os.close(fd)
            except (OSError, ValueError):
                continue
        deadline = time.monotonic() + 2.0
        while pending:
            ready, _, _ = select.select(list(pending), [], [], max(0, deadline - time.monotonic()))
            if not ready:
                break
            pending.difference_update(ready)


def rebind_usbhid() -> None:
    """Ensure usbhid is bound to every c4f4 device (USBDEVFS_CONNECT via usbfs). An interrupted
    sleeper can leave them detached with no hidraw - this recovers the device without a replug or
    root. Works on any variant (all KATVR usb nodes). No-op (errors ignored) if already bound.
    """
    for node in devices.c4f4_usb_nodes():
        try:
            ufd = os.open(node, os.O_RDWR)
            try:
                fcntl.ioctl(
                    ufd, 0xC0105512, struct.pack("<iiQ", 0, 0x5517, 0)  # USBDEVFS_IOCTL
                )  # ifno 0, USBDEVFS_CONNECT
            except OSError:
                pass
            os.close(ufd)
        except OSError:
            pass


def rep(p: bytes) -> bytes:
    return b"\x00" + bytes(p).ljust(FRAME, b"\x00")


def wr(fd: int, d: bytes) -> int:
    for a in range(4):
        try:
            return os.write(fd, d)
        except OSError as e:
            if e.errno == 71 and a < 3:
                time.sleep(0.02)
                continue
            return -1
    return -1


def align(b: bytes) -> bytes:
    i = b.find(HEADER)
    return b[i:] if i >= 0 else b


class Receiver(threading.Thread):
    def __init__(self, model: LocomotionModel, output: str = "vr"):
        super().__init__(daemon=True)
        self.model = model
        self.edits = ProfileEdits(model.p)
        # output: "vr" (shmem -> the installed VR driver), "gamepad" (uinput), "none" (sensors only)
        self.output = output
        self.reconnect_enabled = output == "vr"
        self._stop_requested = threading.Event()
        self._reconnect_requested = threading.Event()
        self.reconnect_generation = 0
        self._reconnect_latched = False  # Survives USB re-enumeration and failed claims.
        self.sample_lock = threading.RLock()
        self.calibration_frames = None
        self._sample_after = 0.0
        self._manual_interface = None
        self._reconnect_error = ""
        self.latest = {"connected": False, "status": "starting", "receiver_state": "starting"}
        self._reset_receiver()
        self._clear_samples()
        self._pad = self._writer = self._hmd = None
        self.game_connected = False
        self.game_name = ""
        self.game_generation = 0
        self.game_customized = False
        self.edit_lock = threading.Lock()
        self.profiles_changed = threading.Event()
        self.edit_target = str(time.monotonic_ns())
        self.output_ready = False
        self.on_pulse = None  # Optional desktop listener, invoked once per pulse report.
        self._accessories = {}
        self._armband_time = 0.0
        self._hr_time = 0.0
        self.hmd_yaw = None
        self.cal_heading = 0.0  # body heading captured at recenter (defines "forward")
        self.cal_hmd = 0.0  # HMD yaw captured at recenter (head frame at that instant)
        self._recenter_req = False  # set by desktop; serviced on the reader thread
        self._recenter_seq = (
            0  # bumps on each recenter; the HUD watches it to flash a toast
        )
        self._vib_off_at = 0.0  # deadline to end the recenter confirm-buzz (0.0 = idle)
        self.recording = None  # Installed by the desktop, advanced on the reader thread.

    @property
    def stop_flag(self):
        return self._stop_requested.is_set()

    @stop_flag.setter
    def stop_flag(self, value):
        if value:
            self._stop_requested.set()
        else:
            self._stop_requested.clear()

    def _clear_samples(self):
        self._stable_since = None
        self._last_report = {}
        self._feet = {"foot_left": None, "foot_right": None}
        self._confidence = {"foot_left": 0.0, "foot_right": 0.0}

    def _reset_receiver(self):
        # A safety reset invalidates all motion samples. Only a physical
        # reconnect invalidates the other sensors' diagnostic information.
        if self.latest.get("can_reconnect"):
            self.reconnect_generation += 1
        self._reconnect_requested.clear()
        self._observed = {}
        self._recent = {kind: deque() for kind in CHANNELS}
        self._bad_since = {}
        self._untrusted = set()
        self._health = {key: "missing" for key in SENSOR_KEYS.values()}
        self.battery = self.fw = None
        self.sensors = {}

    def _waiting(self):
        issues = [CHANNELS[k] for k, key in SENSOR_KEYS.items() if self._health[key] != "ready"]
        if not issues and self.latest.get("can_reconnect"):
            # A fault can clear and recur between two UI refreshes.
            self.reconnect_generation += 1
            self._reconnect_requested.clear()
        self.latest = {
            **self.latest, "connected": False,
            "status": "Waiting for " + ", ".join(issues) if issues else "Waiting for fresh readings",
            "sensor_health": self._health.copy(), "sensors": self.sensors.copy(),
            "receiver_state": "error" if self._reconnect_error else "waiting",
            "reconnect_error": self._reconnect_error,
            "reconnect_generation": self.reconnect_generation,
            "can_reconnect": bool(issues) and self.reconnect_enabled and not self.stop_flag,
        }

    def request_reconnect(self, generation=None):
        with self.sample_lock:
            if (self.stop_flag or not self.latest.get("can_reconnect")
                    or (generation is not None and generation != self.reconnect_generation)
                    or self._reconnect_requested.is_set()):
                return False
            self._reconnect_requested.set()
            return True

    def share_input(self, frames):
        """Switch ownership between play and calibration under sample_lock."""
        self._send_stick(0.0, 0.0)
        self._recenter_req = False
        self.model.reset_tracking()
        self._clear_samples()
        if self.calibration_frames is not None:
            self.calibration_frames.clear()
        self.calibration_frames = frames
        self._sample_after = time.monotonic()
        self.latest = {**self.latest, "moving": False, "sprinting": False,
                       "stick": [0.0, 0.0], "speed": 0.0, "cadence_spm": 0}
        if frames is None and self.latest.get("connected"):
            self._waiting()

    def _service_reconnect(self, fd, frame=None):
        # Consume simultaneous automatic and manual attempts together. Publish
        # the new generation before a failed claim can offer a fresh retry.
        with self.sample_lock:
            if not self._reconnect_requested.is_set() and not self._needs_reconnect(frame):
                return
            self._reconnect_requested.clear()
            if (self.stop_flag or not self.latest.get("can_reconnect")
                    or self.latest.get("connected")):
                return
            self.reconnect_generation += 1
            self._reconnect_latched = True
            self._lost_tracking("Reconnecting receiver")
            self.latest = {**self.latest, "receiver_state": "reconnecting", "can_reconnect": False}
            self._reconnect_error = ""
        try:
            interface = reconnect.receiver_target(fd).interface
        except (OSError, ValueError):
            self._reconnect_error = "Cannot identify the receiver. Check its USB connection."
            self._waiting()
            return
        try:
            reconnect.reconnect_receiver(fd, self._stop_requested)
        except reconnect.ReconnectError as exc:
            self._reconnect_error = str(exc)
            if not exc.detached:
                self._waiting()
                return
        # The old HID descriptor is stale even when reattachment failed.
        # Keep looking on this interface only, without rebinding accessories.
        self._manual_interface = interface
        raise _Detached

    def recenter(self) -> float:
        """Capture the body + head reference for 'forward'. We store BOTH the body heading and the
        HMD yaw at this instant; the stick is then built relative to body-forward, and the head
        turn since recenter is removed so you can look around while walking. Stand facing your
        chosen forward with body and head aligned, then recenter."""
        self.cal_heading = self.model.heading
        self.cal_hmd = self.hmd_yaw or 0.0
        self._recenter_seq += 1
        return self.cal_heading

    def _observe_motion(self, kind, now, valid):
        # A mis-moded shoe can occasionally produce a plausible marker.
        # Require a sustained bad majority on one channel without silent gaps.
        recent = self._recent[kind]
        while recent and now - recent[0][0] >= STALL_S:
            recent.popleft()
        if not recent:
            self._bad_since.pop(kind, None)
        recent.append((now, valid))
        if not valid or kind in self._bad_since:
            if sum(ok for _, ok in recent) * 2 < len(recent):
                self._bad_since.setdefault(kind, now)
            else:
                self._bad_since.pop(kind, None)

    def _needs_reconnect(self, frame):
        # Called only by the USB owner, on a fresh bad report. The final
        # wake assessment contributes to the same window as live input.
        if self._reconnect_latched or not self.reconnect_enabled or frame is None:
            return False
        since = self._bad_since.get(frame.kind)
        if since is None or self._health[SENSOR_KEYS[frame.kind]] != "invalid":
            return False
        stamp, valid = self._recent[frame.kind][-1]
        return (not valid and stamp - since >= ASSESS_S
                and time.monotonic() - stamp < STALL_S)

    def _assess(self, fd) -> str:
        """Poll the freshly-woken rig for ~1.5 s and classify how it came up. Returns "ok", or a
        reason string if a sensor is mis-moded after an unclean prior stop: a shoe streaming its
        IMU orientation instead of optical position (the parser reports foot=None for those), or
        a waist quaternion that is not unit-length. An idle rig that isn't streaming reads "ok"
        (nothing broken to observe - the feet just wake on motion)."""
        end = time.monotonic() + ASSESS_S
        self._bad_since.clear()
        for samples in self._recent.values():
            samples.clear()
        last_poll = 0.0
        while not self.stop_flag and time.monotonic() < end:
            now = time.monotonic()
            if now - last_poll >= 0.3:
                wr(fd, rep(POLL))
                last_poll = now
            r, _, _ = select.select([fd], [], [], 0.05)
            if not r:
                continue
            f = _read_hid(fd)
            if f is None or f.kind not in CHANNELS:
                continue
            self._observe_motion(f.kind, time.monotonic(), _valid_motion(f))
        # A stray position marker can occur in an orientation stream.
        # Judge each channel's most recent burst, never an average quaternion.
        invalid = []
        self._untrusted.clear()
        now = time.monotonic()
        for kind, samples in self._recent.items():
            while samples and now - samples[0][0] >= STALL_S:
                samples.popleft()
            if samples and sum(valid for _, valid in samples) * 2 <= len(samples):
                invalid.append("Direction" if kind == "body" else CHANNELS[kind])
                self._untrusted.add(kind)
        return ", ".join(invalid) or "ok"

    def run(self):
        kill_sleeper()
        with ExitStack() as resources:
            self._open_output(resources)
            try:
                self._run()
            finally:
                self.output_ready = False
                if self.recording is not None:
                    self.recording.finish("Session stopped.")
                self.latest = {"connected": False, "status": "stopped (device asleep)"}

    def _open_output(self, resources):
        # Keep the output alive across USB re-enumeration. Never insert slow
        # initialization between the wake handshake and the first sensor poll.
        if self.output == "gamepad":
            try:
                self._pad = VirtualGamepad()
                resources.callback(self._pad.close)
            except OSError as exc:
                print("gamepad output disabled:", exc)
        elif self.output == "vr":
            self._writer = StickWriter()
            resources.callback(self._writer.close)
            self.output_ready = self._writer.write(0.0, 0.0)
        if self.output != "none":
            enabled, left, right = config.load_correction()
            self.model.correction = (left, right) if enabled else (0.0, 0.0)
            self._hmd = HmdYaw()
            self._hmd.start()
            resources.callback(self._hmd.stop)

    def _poll_pose(self):
        if self._hmd is None:
            return
        self.hmd_yaw = self._hmd.poll()
        connected = self._hmd.connected
        if self.output != "vr":
            self.game_connected = connected
            return
        name = self._hmd.game_name if connected else ""
        generation = self._hmd.game_generation if connected else 0
        if (connected, generation, name) == (self.game_connected, self.game_generation, self.game_name):
            return
        # A new game must never consume the previous game's held button.
        self._send_stick(0.0, 0.0)
        with self.edit_lock:
            self.game_connected = connected
            self.game_generation = generation
            self.game_name = name
            self._recenter_req = False
            self.model.reset_sprint()
            self.model.p = self.edits.select(name)
            self.game_customized = self.edits.customized
            self.change_target()
            self.latest = {**self.latest, **self.settings_state(), "sprinting": False,
                           "stick": [0.0, 0.0]}
            if generation and self.output_ready:
                self._hmd.acknowledge_game()

    def settings_state(self):
        """Snapshot under edit_lock so a request never sees a mixed target."""
        return dict(game_name=self.game_name, game_connected=self.game_connected,
                    game_customized=self.game_customized, edit_target=self.edit_target,
                    params=asdict(self.model.p), **self.edits.state())

    def change_target(self):
        self.edit_target = str(time.monotonic_ns())
        self.profiles_changed.set()

    def edit_settings(self, values, target):
        """Apply validated desktop or wrist edits under edit_lock."""
        if self.stop_flag or target != self.edit_target or self.calibration_frames is not None:
            raise ValueError("The active settings changed. Try again.")
        params = self.edits.update(values)
        if params != self.model.p:
            self.model.p = params
            self.profiles_changed.set()
        return params

    def finish_edit(self, action, target):
        if self.stop_flag or target != self.edit_target or self.calibration_frames is not None:
            raise ValueError("The active settings changed. Try again.")
        if action == "save":
            self.model.p = self.edits.save()
        elif action == "revert":
            self.model.p = self.edits.revert()
        else:
            raise ValueError("Unknown profile action.")
        self.game_customized = self.edits.customized
        self.change_target()

    def _send_stick(self, x, y, sprint=False, sprint_button=0):
        if self._pad is not None:
            self._pad.set_locomotion(x, y, sprint=sprint)
        if self._writer is not None:
            # A stalled game may still sync actions after its frame heartbeat
            # expires and the desktop returns to the manual profile.
            if sprint and self.game_generation:
                self.output_ready = self._writer.write(x, y, sprint=True, sprint_button=sprint_button)
            else:
                self.output_ready = self._writer.write(x, y, sprint=False)

    def _lost_tracking(self, reason):
        self._send_stick(0.0, 0.0)
        self._recenter_req = False
        if self.recording is not None and self.latest.get("connected"):
            self.recording.finish(f"Tracking lost. {reason}")
        self.model.reset_tracking()
        self._clear_samples()
        self.latest = {
            "connected": False, "status": reason, **self.settings_state(),
            "moving": False, "sprinting": False, "speed": 0.0, "stick": [0.0, 0.0],
            "accessories": self._accessories,
        }

    def _publish_accessory(self, role, reading):
        # A previous snapshot can still be in use by the desktop or HUD.
        if self._accessories.get(role) == reading:
            return
        current = self._accessories.copy()
        if reading is None:
            current.pop(role)
        else:
            current[role] = reading
        self._accessories = current
        hr = current.get("armband", {}).get("hr") if self.latest["connected"] else None
        self.latest = {**self.latest, "accessories": current, "hr": hr}

    def _accept_accessory(self, role, frame, now):
        if frame is None or frame.kind != role:
            return
        if role == "seat":
            # The seat sleeps between changes. Its wake event has a position
            # but no battery, so keep the last estimate until the status report.
            battery = frame.battery
            if battery is None:
                battery = self._accessories.get(role, {}).get("battery")
            reading = {"position": "up" if frame.contact else "down", "battery": battery}
        else:
            if not (frame.battery or frame.heart_rate):
                return
            self._armband_time = now
            hr = self._accessories.get(role, {}).get("hr")
            if frame.heart_rate:
                hr = frame.heart_rate
                self._hr_time = now
                with self.sample_lock:
                    if (self.on_pulse is not None and not self.stop_flag and self.calibration_frames is None
                            and now >= self._sample_after):
                        self.on_pulse(now, hr)
            reading = {"battery": frame.battery, "hr": hr}
        self._publish_accessory(role, reading)

    def _check_freshness(self, now):
        # Battery-only reports keep the band visible without renewing its pulse.
        band = self._accessories.get("armband")
        if band and now - self._armband_time >= ARMBAND_TIMEOUT_S:
            self._publish_accessory("armband", None)
        elif band and band["hr"] and now - self._hr_time >= ARMBAND_TIMEOUT_S:
            self._publish_accessory("armband", {**band, "hr": None})
        # A lone body frame following a gap must not revive the last foot or cruise.
        expired = [CHANNELS[key] for key, stamp in self._last_report.items()
                   if now - stamp >= STALL_S]
        if expired:
            self._lost_tracking("Waiting for " + ", ".join(expired))
        stale = [key for key, stamp in self._observed.items() if now - stamp >= STALL_S]
        for key in stale:
            self._health[key] = "missing"
            del self._observed[key]
        if stale:
            self._waiting()

    def _stick(self, state):
        # Missing yaw contributes zero rotation, even after a nonzero recenter.
        move_offset = state["direction"] - state["heading"]
        body_rot = state["heading"] - self.cal_heading
        head_rot = self.hmd_yaw - self.cal_hmd if self.hmd_yaw is not None else 0.0
        return stick_from_state(move_offset - body_rot + head_rot, state["speed"], 0.0)

    def _motion(self, *sample):
        return self.model.update(*sample)

    def _accept(self, frame, now):
        # A handoff can race a frame already read by select. Never let a
        # pre-handoff sample enter the next model, packet or history record.
        with self.sample_lock:
            if not self.stop_flag and now >= self._sample_after:
                self._accept_sample(frame, now)

    def _accept_sample(self, frame, now):
        kind = frame.kind
        if kind.startswith("status_"):
            sensor = kind.removeprefix("status_")
            self.sensors[sensor] = {"battery": frame.battery, "fw": frame.firmware}
            self.battery, self.fw = frame.battery, frame.firmware
            self.latest = {**self.latest, "sensors": self.sensors.copy()}
            return
        if kind not in SENSOR_KEYS:
            return
        if self.calibration_frames is not None and len(frame.raw) >= FRAME:
            # The room validates the same raw reports, including bad ones.
            self.calibration_frames.append((now, bytes(frame.raw[:FRAME])))
        key = SENSOR_KEYS[kind]
        valid = _valid_motion(frame)
        self._observe_motion(kind, now, valid)
        recent = self._recent[kind]
        if self.reconnect_enabled and not valid and len(recent) >= 2 and kind in self._bad_since:
            self._untrusted.add(kind)
        if kind in self._untrusted:
            # A single plausible packet cannot revive a confirmed bad stream.
            if valid and len(recent) >= 2 and sum(ok for _, ok in recent) * 2 > len(recent):
                self._untrusted.remove(kind)
            else:
                valid = False
        self._observed[key] = now
        previous = self._health[key]
        self._health[key] = "ready" if valid else "invalid"
        if not valid:
            if kind in self._last_report:
                self._lost_tracking("Waiting for valid " + CHANNELS[kind] + " data")
            if previous != "invalid":
                self._waiting()
            return
        if kind in self._feet:
            self._feet[kind] = frame.foot
            # The no-surface sentinel means a live shoe in the air.
            on_deck = frame.raw[9:11] != bytes((0x4E, 0x20))
            self._confidence[kind] += 0.2 * (on_deck - self._confidence[kind])
        self._last_report[kind] = now
        if previous != "ready":
            self._waiting()
        if len(self._last_report) < len(CHANNELS):
            return
        if kind != "body":
            return
        if self._reconnect_latched:
            if self._stable_since is None:
                self._stable_since = now
            elif now - self._stable_since >= ASSESS_S:
                self._reconnect_latched = False
        if self.calibration_frames is not None:
            # Only the room's draft model may integrate these strides.
            self._reconnect_error = ""
            self.latest = {**self.latest, "connected": True, "status": "Calibrating",
                           "receiver_state": "streaming", "sensor_health": self._health.copy(),
                           "reconnect_error": "", "can_reconnect": False}
            return
        left = self._confidence["foot_left"] > 0.65
        right = self._confidence["foot_right"] > 0.65
        state = self._motion(
            frame.quat, self._feet["foot_left"], self._feet["foot_right"], left, right
        )
        sx, sy = self._stick(state)
        self._send_stick(sx, sy, state["sprinting"], state["params"]["sprint_button"])
        self._reconnect_error = ""
        state.update(
            connected=True, status="streaming", groundedL=left, groundedR=right,
            receiver_state="streaming", sensor_health=self._health.copy(),
            can_reconnect=False, reconnect_error="",
            hmd_yaw=round(self.hmd_yaw, 1) if self.hmd_yaw is not None else None,
            # Rounding each axis here can move diagonal input across the 5% deadzone.
            game_connected=self.game_connected, game_name=self.game_name,
            game_customized=self.game_customized, edit_target=self.edit_target, stick=[sx, sy],
            battery=self.battery, fw=self.fw, sensors=self.sensors.copy(),
            accessories=self._accessories, hr=self._accessories.get("armband", {}).get("hr"),
            recenter_seq=self._recenter_seq, cal_offset=round(self.cal_heading, 1),
        )
        self.latest = state

    def _run(self):
        delay = 0.25
        rebind = True
        while not self.stop_flag:
            self._poll_pose()
            receiver = devices.resolve("receiver")
            if receiver is None:
                if self._manual_interface is not None:
                    self._reconnect_error = self._reconnect_error or (
                        "Receiver unavailable. Check the USB cable and base power."
                    )
                elif rebind:
                    rebind_usbhid()
                    rebind = False
            else:
                try:
                    self._connect(receiver.path)
                    return
                except _Detached:
                    rebind = True
            with self.sample_lock:
                self._reset_receiver()
            if self._manual_interface is None:
                self._reconnect_error = ""
                self._lost_tracking("Receiver disconnected. Reconnecting...")
                self.latest = {**self.latest, "receiver_state": "disconnected", "can_reconnect": False}
            else:
                self.latest = {**self.latest, "sensor_health": {}, "sensors": {},
                               "receiver_state": "error" if self._reconnect_error else "reconnecting",
                               "reconnect_error": self._reconnect_error, "can_reconnect": False}
            # Keep sampling the headset between increasingly sparse USB probes.
            if delay >= 2.0:
                if self._stop_requested.wait(delay / 2):
                    return
                self._poll_pose()
                self._stop_requested.wait(delay / 2)
            else:
                self._stop_requested.wait(delay)
            delay = min(delay * 2, 2.0)

    @staticmethod
    def _sleep_and_close(fd):
        # The quiet hold after a0 (sleep) and 31 (stop) must precede closing the handle.
        try:
            wr(fd, rep(bytes((0x1F, 0x55, 0xAA, 0, 0, 0xA0))))
            time.sleep(0.1)
            wr(fd, rep(STOP))
            time.sleep(5.0)
        finally:
            os.close(fd)

    def _connect(self, path):
        # Recover an incorrectly woken shoe or IMU by the original sleep/wake sequence.
        for attempt in range(1, RECOVERY_ATTEMPTS + 1):
            if self.stop_flag:
                return
            try:
                fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)
            except OSError as exc:
                if self._manual_interface is not None and exc.errno in (errno.EACCES, errno.EPERM):
                    self._reconnect_error = "Check receiver access in Setup."
                    raise _Detached from exc
                if exc.errno in (errno.ENOENT, errno.ENODEV, errno.ENXIO, errno.EIO):
                    raise _Detached from exc
                raise
            detached = False
            try:
                if self._manual_interface is not None:
                    try:
                        if reconnect.receiver_target(fd).interface != self._manual_interface:
                            raise ValueError
                    except (OSError, ValueError) as exc:
                        self._reconnect_error = "Reconnect the same receiver to its original USB port."
                        raise _Detached from exc
                    self._reconnect_error = ""
                progress = "reconnecting" if self._manual_interface is not None else "starting"
                if attempt == 1:
                    self.latest = {**self.latest, "status": "Waking receiver",
                                   "receiver_state": progress, "can_reconnect": False,
                                   "reconnect_error": ""}
                for command in INIT:
                    wr(fd, rep(command))
                    time.sleep(0.05)
                if self._stop_requested.wait(3.5):  # quiet until connected
                    return
                verdict = self._assess(fd)
                if self.stop_flag:
                    return
                if verdict == "ok" or attempt == RECOVERY_ATTEMPTS:
                    if verdict != "ok":
                        print(f"[init] {verdict} after {attempt} attempts")
                    for kind in self._untrusted:
                        key = SENSOR_KEYS[kind]
                        self._observed[key] = self._recent[kind][-1][0]
                        self._health[key] = "invalid"
                    self._manual_interface = None
                    self._waiting()
                    self._stream(fd)
                    return
                print(f"[init] {verdict} (attempt {attempt}) - sleeping and re-waking")
                self.latest = {**self.latest,
                               "status": f"Invalid data from {verdict}. Retrying {attempt + 1}/{RECOVERY_ATTEMPTS}."}
            except _Detached:
                detached = True
                raise
            finally:
                if detached:
                    os.close(fd)
                else:
                    try:
                        self._send_stick(0.0, 0.0)
                    finally:
                        self._sleep_and_close(fd)
            kill_sleeper()

    def _stream(self, fd):
        last_ka = last_poll = last_rc = last_probe = -float("inf")
        recenter_path = driverlink.OPENXR_INPUT.with_name("recenter")
        optional = {}
        try:
            while not self.stop_flag:
                now = time.monotonic()
                if now - last_rc >= 0.2:
                    last_rc = now
                    if self.output != "none" and transport.consume_recenter(recenter_path):
                        self._recenter_req = True
                    if self._recenter_req and self.latest["connected"] and self.calibration_frames is None:
                        self._recenter_req = False
                        self.recenter()
                        wr(fd, rep(VIB_PULSE_ON))
                        self._vib_off_at = now + 0.25
                if self._vib_off_at and now >= self._vib_off_at:
                    wr(fd, rep(VIB_PULSE_OFF))
                    self._vib_off_at = 0.0
                if now - last_poll >= 1.0:
                    wr(fd, rep(POLL))
                    last_poll = now
                if now - last_probe >= 2.0:
                    last_probe = now
                    for role in ("seat", "armband"):
                        if role in optional:
                            continue
                        device = devices.resolve(role)
                        if device:
                            try:
                                optional[role] = os.open(device.path, os.O_RDWR | os.O_NONBLOCK)
                            except OSError:
                                continue
                if "seat" in optional and now - last_ka >= 0.3:
                    if wr(optional["seat"], rep(b"")) < 0:
                        os.close(optional.pop("seat"))
                        self._publish_accessory("seat", None)
                    last_ka = now
                inputs = [fd, *optional.values()]
                ready, _, _ = select.select(inputs, [], [], 0.05)
                now = time.monotonic()
                with self.sample_lock:
                    self._check_freshness(now)
                self._poll_pose()
                for role, handle in optional.copy().items():
                    if handle not in ready:
                        continue
                    try:
                        frame = _read_hid(handle)
                    except _Detached:
                        os.close(optional.pop(role))
                        self._publish_accessory(role, None)
                    else:
                        self._accept_accessory(role, frame, now)
                frame = _read_hid(fd) if fd in ready else None
                if frame is not None:
                    self._accept(frame, now)
                if self.recording is not None and self.recording.status["active"]:
                    self.recording.tick(now, self.latest.get("connected"), frame)
                if self._reconnect_requested.is_set() or (self._bad_since and frame is not None):
                    self._service_reconnect(fd, frame)
        finally:
            if self.stop_flag and self.recording is not None:
                # Finalize before the receiver's quiet sleep interval.
                self.recording.finish("Session stopped.")
            for role, handle in optional.items():
                os.close(handle)
                if self._manual_interface is None:
                    self._publish_accessory(role, None)


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Read the KAT Walk C2+ and publish locomotion. By default it feeds "
        "the OpenXR layer (openxr-driver/) over shared memory."
    )
    ap.add_argument("--port", type=int, default=8770, help="local wrist HUD control port")
    ap.add_argument("--with-hud", action="store_true", help="run the OpenXR wrist HUD with this session")
    ap.add_argument(
        "--output",
        choices=("vr", "gamepad", "none"),
        default="vr",
        help="where locomotion goes: 'vr' (default) feeds the installed VR driver over "
        "shared memory; 'gamepad' drives a virtual Xbox pad; 'none' reads sensors only",
    )
    args = ap.parse_args()

    try:
        with session_lock():
            return _serve(args)
    except BlockingIOError:
        print("Another KAT Walk session is running. Stop it first.", file=sys.stderr)
        return 1


def _stop_hud(hud):
    if hud.poll() is not None:
        return
    hud.terminate()
    try:
        hud.wait(timeout=2)
    except subprocess.TimeoutExpired:
        hud.kill()
        hud.wait()


def _serve(args):
    receiver = Receiver(LocomotionModel(config.load_params()), output=args.output)
    if notice := config.recovery_notice():
        print(notice, file=sys.stderr)

    stop = threading.Event()
    with ExitStack() as session:
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous = signal.signal(signum, lambda *_: stop.set())
            session.callback(signal.signal, signum, previous)
        try:
            server = session.enter_context(control.server(args.port, receiver))
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                print(f"Port {args.port} is in use. Choose another --port.", file=sys.stderr)
            else:
                print(f"Could not start session controls. {exc}", file=sys.stderr)
            return 1

        # The server must own the port and publish local access before waking the rig.
        hud = None
        if args.with_hud:
            try:
                hud = subprocess.Popen(
                    [sys.executable, "-m", "katwalk.overlay_xr", "--port", str(server.server_port)],
                    cwd=Path(__file__).resolve().parents[1],
                    umask=0o077,
                )
            except OSError as exc:
                print(f"Could not start the wrist HUD. {exc}", file=sys.stderr)
                return 1
            session.callback(_stop_hud, hud)
        print(f"katwalk-linux v{__version__} ({args.output}). Press Ctrl-C to stop.", flush=True)
        receiver.start()
        try:
            while not stop.wait(0.25):
                if hud is not None and hud.poll() is not None:
                    print("Wrist HUD exited. Treadmill input is still running.", file=sys.stderr)
                    hud = None
                if not receiver.is_alive():
                    print("The receiver stopped unexpectedly.", file=sys.stderr)
                    return 1
        finally:
            receiver.stop_flag = True
            print("Stopping and putting the device to sleep...", flush=True)
            receiver.join()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

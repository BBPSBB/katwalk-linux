"""Read HMD yaw from the katwalk OpenXR layer via shared memory (SteamVR-free).

Drop-in replacement for the old OpenVR-based reader: the OpenXR API layer publishes the HMD
pose + yaw into /tmp/katwalk/poses every frame while an OpenXR game runs (any runtime - WiVRn,
Monado, SteamVR's OpenXR). Yaw uses the same atan2(R02, R22) convention the OpenVR reader had,
so joystick_angle = body_direction - hmd_yaw keeps working unchanged.

Only advancing, valid poses supply yaw. A fresh invalid pose still indicates a running game.
Struct layout mirrors openxr-driver/src/katwalk_shm.h (KatPoses) - keep in sync.
"""

from __future__ import annotations

import fcntl
import math
import os
import struct
import time
from pathlib import Path

from .transport import check_file, open_shared, shared_directory

PATH = "/tmp/katwalk/poses"
# struct KatPoses: seq, hmd_valid, hmd[12], lctrl_valid, lctrl[12], rctrl_valid, rctrl[12],
#                  hmd_yaw_deg, recenter_seq  (all 4-byte fields, no padding)
POSES = struct.Struct("<II12fI12fI12ffI")
GAME = struct.Struct("<QQQ128s")  # session generation, frame, receiver ack, applicationName
STALE_S = 2.0  # no seq change for this long -> treat the value as gone (game closed)
RETRY_S = 3.0  # throttle mmap (re)attach attempts


def _game_name(field):
    """Only unambiguous, printable OpenXR application names can own overrides."""
    raw, terminator, _ = field.partition(b"\0")
    if not terminator:
        return ""
    try:
        name = raw.decode("utf-8")
    except UnicodeDecodeError:
        return ""
    if not name.isprintable():
        return ""
    name = name.strip()
    if name.casefold() in {
        "application", "unknown", "unknown application", "unknown game", "openxr",
        "openxr application", "openxr app", "openvr", "openvr application", "openvr app",
        "xrizer", "opencomposite",
        "unity", "unity application", "unreal engine", "kat walk calibration",
    }:
        return ""
    return name


class HmdYaw:
    """Same interface as the retired OpenVR reader: start() -> bool, poll() -> deg|None."""

    def __init__(self, path=None):
        self.path = Path(path or PATH)
        self.game_name = ""
        self.game_generation = 0
        self._game_sample = None
        self._game_change = 0.0
        self._mm = None
        self._yaw = None
        self._last_seq = None
        self._last_change = 0.0
        self._last_poll = 0.0
        self._next_try = 0.0
        self._poses_live = False

    @property
    def connected(self):
        return self._poses_live or bool(self.game_generation)

    def _attach(self) -> bool:
        try:
            self._mm = open_shared(self.path, POSES.size)
        except OSError:
            self._next_try = time.monotonic() + RETRY_S
            return False
        # A previous game may have left valid-looking data in the mapping.
        self._last_seq = struct.unpack_from("<I", self._mm)[0]
        self._last_poll = time.monotonic()
        return True

    def start(self) -> bool:
        return self._attach()

    def _game_record(self, acknowledge=False):
        # A dead process can leave its record behind. The writer holds an
        # exclusive lock while alive. Recheck generation around each snapshot.
        path = self.path.with_name("game-v1")
        try:
            with shared_directory(path.parent) as (directory, private):
                mode = os.O_RDWR if acknowledge else os.O_RDONLY
                fd = os.open(path.name, mode | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
                try:
                    info = os.fstat(fd)
                    check_file(info, private, path)
                    if info.st_size != GAME.size:
                        return None
                    try:
                        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    except BlockingIOError:
                        data = os.pread(fd, GAME.size, 0)
                        if len(data) != GAME.size or data[:8] != os.pread(fd, 8, 0):
                            return None
                        generation, frame, _, raw = GAME.unpack(data)
                        if not generation or not frame:
                            return None
                        if acknowledge and generation == self.game_generation:
                            os.pwrite(fd, data[:8], 16)
                        return generation, frame, raw
                finally:
                    os.close(fd)
        except OSError:
            pass
        return None

    def acknowledge_game(self):
        """Allow sprint for this session after the receiver cleared prior input."""
        if self.game_generation:
            self._game_record(acknowledge=True)

    def _poll_game(self, now):
        sample = self._game_record()
        previous, self._game_sample = self._game_sample, sample
        if sample and previous and sample[0] == previous[0] and now - self._game_change < STALE_S:
            if sample[1] != previous[1]:
                if self.game_generation != sample[0]:
                    self.game_name = _game_name(sample[2])
                    self.game_generation = sample[0]
                self._game_change = now
            return
        self._game_change = now
        self.game_name = ""
        self.game_generation = 0

    def poll(self):
        """Return fresh HMD yaw in degrees, or None for body-only movement."""
        now = time.monotonic()
        previous_game = self.game_generation
        self._poll_game(now)
        if previous_game and previous_game != self.game_generation:
            # A game with the HUD disabled will not advance the old pose file.
            self._drop()
        if self._mm is not None and not self._mm.current():
            self._drop()
        if self._mm is None:
            if now >= self._next_try:
                self._attach()
            return None
        vals = POSES.unpack(self._mm[:])
        seq, hmd_valid, yaw = vals[0], vals[1], vals[-2]
        # A game may have ended while USB initialization paused polling.
        if now - self._last_poll >= STALE_S:
            self._last_seq = seq
            self._poses_live = False
            self._yaw = None
        elif seq != self._last_seq:
            self._last_seq = seq
            self._last_change = now
            self._poses_live = True
            self._yaw = yaw if hmd_valid and math.isfinite(yaw) else None
        elif now - self._last_change >= STALE_S:
            self._poses_live = False
            self._yaw = None
        self._last_poll = now
        return self._yaw

    def _drop(self) -> None:
        try:
            if self._mm is not None:
                self._mm.close()
        except (OSError, ValueError):
            pass
        self._mm = None
        self._poses_live = False
        self._yaw = None
        self._next_try = 0.0

    def stop(self) -> None:
        self._drop()
        self._game_sample = None
        self.game_generation = 0
        self.game_name = ""

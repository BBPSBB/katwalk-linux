"""Shared-memory stick I/O between katwalkd and the OpenVR driver / OpenXR layer.

Layout (little-endian, matches `struct KatInput` in openxr-driver/src/katwalk_shm.h):
    float x, float y, uint32 buttons, uint32 seq         # 16 bytes
buttons: bit 0 = sprint, bit 1 = jump. While sprinting, bits 2-4 hold the
profile's button code minus one, so a plain sprint bit remains left click.

We mirror the stick to TWO files so every consumer can read it:
  - $XDG_RUNTIME_DIR/katwalk/input  - the native OpenVR driver (runs in vrserver)
  - /tmp/katwalk/input              - the OpenXR layer inside Proton's pressure-vessel
    sandbox, where $XDG_RUNTIME_DIR and /run/user are NOT mounted but /tmp IS shared.
"""

from __future__ import annotations

import os
import struct
from pathlib import Path

from ..tuning import valid_sprint_button
from .transport import SharedMap, open_shared

SIZE = 16
OPENXR_INPUT = Path("/tmp/katwalk/input")


def input_path() -> Path:
    """Primary path (XDG runtime); kept for back-compat / native consumers."""
    base = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    return Path(base) / "katwalk" / "input"


def input_paths() -> list[Path]:
    """All paths the stick is mirrored to (deduplicated, order-preserving)."""
    paths = [input_path(), OPENXR_INPUT]
    seen: set[str] = set()
    out: list[Path] = []
    for p in paths:
        s = str(p)
        if s not in seen:
            seen.add(s)
            out.append(p)
    return out


class StickWriter:
    def __init__(self):
        self._maps: dict[Path, SharedMap] = {}
        for p in input_paths():
            try:
                self._maps[p] = open_shared(p, SIZE, write=True)
            except OSError:
                pass  # one path failing must not kill the rest
        self._seq = 0

    def write(
        self, x: float, y: float, sprint: bool = False, jump: bool = False,
        *, sprint_button: int = 1,
    ) -> bool:
        self._seq = (self._seq + 1) & 0xFFFFFFFF
        btn = 2 if jump else 0
        if sprint and valid_sprint_button(sprint_button) and sprint_button:
            btn |= 1 | ((int(sprint_button) - 1) << 2)
        data = struct.pack("<ffII", float(x), float(y), btn, self._seq)
        delivered = False
        for path, m in self._maps.items():
            try:
                if not m.current():
                    m.close()
                    m = open_shared(path, SIZE, write=True)
                    self._maps[path] = m
                m[:SIZE] = data
                if path == OPENXR_INPUT:
                    delivered = True
            except (OSError, ValueError):
                pass
        return delivered

    def close(self) -> None:
        for m in self._maps.values():
            try:
                m.close()
            except Exception:
                pass

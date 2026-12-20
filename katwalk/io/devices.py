"""Recognize KAT devices by name or product ID and remember unidentified parts."""

from __future__ import annotations

import glob
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

VID = "C4F4"  # KATVR, uppercase for HID_ID matching
VID_LOWER = "c4f4"  # sysfs idVendor is lowercase
# role -> the keyword that appears in HID_NAME for that device, on any variant
ROLE_KEYWORD = {"receiver": "receiver", "seat": "position", "armband": "armband"}
# last-resort fallback ids if a device has no recognisable HID_NAME (the author's C2+ plusE)
LEGACY_PID = {"receiver": "3F12", "seat": "BF12", "armband": "BF13"}
CONFIG = Path.home() / ".config" / "katwalk" / "device.json"


@dataclass
class HidDevice:
    path: str  # /dev/hidrawN
    pid: str  # 4-hex, uppercase (e.g. "3F37")
    name: str  # HID_NAME (e.g. "KATVR walk c2 core receiver")
    serial: str  # HID_UNIQ
    role: str | None  # "receiver" | "seat" | "armband" | None if unrecognised


def _uevent(hidraw_dir: Path) -> dict:
    out: dict[str, str] = {}
    try:
        for line in (hidraw_dir / "device" / "uevent").read_text().splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                out[k] = v
    except OSError:
        pass
    return out


def scan() -> list[HidDevice]:
    """Every connected KATVR HID device, with its decoded role (by HID_NAME keyword)."""
    devs: list[HidDevice] = []
    for n in sorted(Path("/sys/class/hidraw").glob("hidraw*")):
        ue = _uevent(n)
        hid_id = ue.get("HID_ID", "").upper()  # 0003:0000C4F4:00003F12
        fields = hid_id.split(":")
        if len(fields) != 3 or fields[1].lstrip("0") != VID:
            continue
        pid = fields[2][-4:]
        name = ue.get("HID_NAME", "")
        low = name.lower()
        role = next((r for r, kw in ROLE_KEYWORD.items() if kw in low), None)
        devs.append(
            HidDevice(f"/dev/{n.name}", pid, name, ue.get("HID_UNIQ", ""), role)
        )
    return devs


def c4f4_usb_nodes() -> list[str]:
    """/dev/bus/usb/BBB/DDD paths for ALL KATVR USB devices (any variant/pid). Used for the
    usbfs usbhid detach/rebind, which must not depend on specific product ids."""
    nodes = []
    for d in glob.glob("/sys/bus/usb/devices/*"):
        try:
            if open(d + "/idVendor").read().strip().lower() != VID_LOWER:
                continue
            nodes.append(
                "/dev/bus/usb/%03d/%03d"
                % (int(open(d + "/busnum").read()), int(open(d + "/devnum").read()))
            )
        except OSError:
            continue
    return nodes


def load_config(*, strict=False) -> dict:
    try:
        config = json.loads(CONFIG.read_text())
        if not isinstance(config, dict) or any(
            not isinstance(config.get(role, {}), dict) for role in ROLE_KEYWORD
        ):
            raise ValueError
        return config
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        if strict:
            raise ValueError(f"Could not read {CONFIG}. Check the file before saving.") from None
        return {}


def save_config(cfg: dict) -> None:
    target = CONFIG.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        staged = Path(temp) / "device.json"
        staged.write_text(json.dumps(cfg, indent=2) + "\n")
        os.replace(staged, target)


def unknown(device: HidDevice) -> bool:
    return device.role is None and device.pid not in LEGACY_PID.values()


def manual_match(entry: dict, devs: list[HidDevice]) -> HidDevice | None:
    """Only use a desktop assignment if the hardware still identifies one unknown part."""
    if entry.get("serial"):
        matches = [d for d in devs if d.serial == entry["serial"]]
    elif entry.get("pid") and entry.get("name"):
        matches = [d for d in devs if (d.pid, d.name) == (entry["pid"], entry["name"])]
    else:
        return None
    if len(matches) == 1 and unknown(matches[0]) and matches[0].serial == entry.get("serial"):
        return matches[0]
    return None


def resolve(
    role: str, devs: list[HidDevice] | None = None, cfg: dict | None = None
) -> HidDevice | None:
    """Preserve existing serial pins. Desktop choices fill gaps in automatic detection."""
    devs = scan() if devs is None else devs
    cfg = load_config() if cfg is None else cfg
    entry = cfg.get(role) or {}
    pinned = entry.get("serial")
    if pinned and not entry.get("manual"):
        for d in devs:
            if d.serial == pinned:
                return d
    for d in devs:
        if d.role == role:
            return d
    for d in devs:
        if d.pid == LEGACY_PID.get(role):
            return d
    if entry.get("manual"):
        return manual_match(entry, devs)
    return None

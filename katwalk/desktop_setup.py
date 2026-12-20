"""Desktop readiness checks and user-initiated KAT device and OpenXR setup."""

import fcntl
from functools import lru_cache
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import struct
import subprocess
import tempfile
from typing import NamedTuple

from katwalk.io import devices

ROOT = Path(__file__).resolve().parent.parent
RULE_FILE = Path("/etc/udev/rules.d/70-katvr.rules")
RULES = (
    'KERNEL=="hidraw*", ATTRS{idVendor}=="c4f4", MODE="0660", TAG+="uaccess"\n'
    'SUBSYSTEM=="usb", ATTR{idVendor}=="c4f4", MODE="0660", TAG+="uaccess"\n'
)
LAYER_DIR = Path("openxr/1/api_layers/implicit.d")
MANIFEST = "katwalk_locomotion.json"
LIBRARY = "libkatwalk_xr_layer.so"
_STOCK_MANIFEST = {
    "file_format_version": "1.0.0",
    "api_layer": {
        "name": "XR_APILAYER_KATWALK_locomotion",
        "library_path": f"./{LIBRARY}",
        "api_version": "1.0",
        "implementation_version": "1",
        "description": "katwalk-linux treadmill locomotion injection",
        "disable_environment": "DISABLE_KATWALK_XR_LAYER",
    },
}
_LAYER_SOURCES = tuple(
    ROOT / "openxr-driver" / name
    for name in (
        "src/layer.cpp", "src/katwalk_shm.h", "src/transport.h", "src/room.h", "src/practice.h", "Makefile",
        "../katwalk/__init__.py", "openxr/headers/openxr.h",
        "openxr/headers/openxr_loader_negotiation.h", "openxr/headers/openxr_platform.h",
        "openxr/headers/openxr_platform_defines.h",
    )
)
_BUILD_MARKER = re.compile(rb"KATWALK_SOURCE_SHA256=([0-9a-f]{64})\x00")
_LEGACY_MARKERS = (
    b"xrNegotiateLoaderApiLayerInterface\x00", b"/tmp/katwalk/input\x00", b"layer attached v",
)


class LayerStatus(NamedTuple):
    ready: bool
    detail: str
    action: str | None = None
    custom: bool = False


class DeviceChoices(NamedTuple):
    found: list[devices.HidDevice]
    saved: dict
    available: list[str]
    selected: dict[str, str]

    @property
    def unknown(self):
        return [d for d in self.found if devices.unknown(d)]


class ReceiverStatus(NamedTuple):
    ready: bool
    detail: str
    choices: DeviceChoices


def _data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")


def _rules_installed() -> bool:
    if RULE_FILE.is_symlink():
        return False
    try:
        lines = RULE_FILE.read_text().splitlines()
    except (OSError, UnicodeError):
        return False
    return [s.strip() for s in lines if s.strip() and not s.startswith("#")] == RULES.splitlines()


def _file_id(info: os.stat_result) -> tuple:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@lru_cache(maxsize=1)
def _source_hash(file_ids: tuple) -> bytes:
    # Keep this order identical to SOURCES in openxr-driver/Makefile.
    digest = hashlib.sha256()
    for path in _LAYER_SOURCES:
        digest.update(path.read_bytes())
    return digest.hexdigest().encode("ascii")


def _current_build() -> bytes:
    return _source_hash(tuple(_file_id(path.stat()) for path in _LAYER_SOURCES))


def _owner_controlled(info: os.stat_result) -> bool:
    if info.st_uid != os.getuid() or info.st_mode & stat.S_IWOTH:
        return False
    if not info.st_mode & stat.S_IWGRP:
        return True
    try:
        owner = pwd.getpwuid(info.st_uid).pw_name
        group = grp.getgrgid(info.st_gid)
        return (all(member == owner for member in group.gr_mem)
                and all(user.pw_uid == info.st_uid
                        for user in pwd.getpwall() if user.pw_gid == info.st_gid))
    except KeyError:
        return False


def _check_data_dir(directory: Path) -> None:
    base = _data_home()
    if not base.is_absolute():
        raise OSError("XDG_DATA_HOME must be an absolute path.")
    relative = directory.relative_to(base)
    for subdir in (*reversed(relative.parents), relative):
        path = base / subdir
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(info.st_mode) or not _owner_controlled(info):
            raise OSError(f"Check directory ownership and permissions at {path}.")


def _installed_id(path: Path) -> tuple | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    return _checked_id(path, info)


def _checked_id(path: Path, info: os.stat_result) -> tuple:
    if not stat.S_ISREG(info.st_mode) or not _owner_controlled(info):
        raise OSError(f"Check file type, ownership and permissions at {path}.")
    return _file_id(info)


@lru_cache(maxsize=8)
def _read_installed(path: Path, file_id: tuple, limit: int) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        if _checked_id(path, os.fstat(fd)) != file_id:
            raise OSError(f"{path} changed during the layer check. Try again.")
        if file_id[2] > limit:
            raise OSError(f"Review the unexpected file at {path}.")
        return stream.read(limit + 1)


def _layer_ids(directory: Path) -> tuple:
    _check_data_dir(directory)
    return _installed_id(directory / MANIFEST), _installed_id(directory / LIBRARY)


def _is_library(data: bytes) -> bool:
    if len(data) < 64 or data[:6] != b"\x7fELF\x02\x01" or data[16:18] != b"\x03\0":
        return False
    programs, sections = struct.unpack_from("<QQ", data, 32)
    ph_size, ph_count, sh_size, sh_count = struct.unpack_from("<4H", data, 54)
    return (ph_count > 0 and ph_size == 56 and programs >= 64
            and programs + ph_size * ph_count <= len(data)
            and sections + sh_size * sh_count <= len(data)
            and all(offset + size <= len(data)
                    for offset, size in (struct.unpack_from("<Q16xQ", data, start + 8)
                                         for start in range(programs, programs + ph_size * ph_count, ph_size))))


def _layer_status(directory: Path, originals=None) -> LayerStatus:
    try:
        manifest, library = _layer_ids(directory) if originals is None else originals
        if manifest is None and library is None:
            return LayerStatus(False, "Install the OpenXR layer to send movement to games.", "install")
        managed = True
        if manifest is not None:
            data = _read_installed(directory / MANIFEST, manifest, 64 * 1024)
            document = json.loads(data)
            managed = document == _STOCK_MANIFEST
            if not managed:
                layer = document.get("api_layer") if isinstance(document, dict) else None
                stock = _STOCK_MANIFEST["api_layer"]
                if (not isinstance(layer, dict) or layer.get("name") != stock["name"]
                        or layer.get("library_path") != stock["library_path"]
                        or library is None):
                    return LayerStatus(False, f"Review the existing manifest at {directory / MANIFEST}.")
        if library is None:
            return LayerStatus(False, "The OpenXR library is missing. Rebuild to repair the layer.", "repair")
        data = _read_installed(directory / LIBRARY, library, 64 * 1024 * 1024)
        marker = _BUILD_MARKER.search(data)
        legacy = all(item in data for item in _LEGACY_MARKERS)
        if not managed:
            return LayerStatus(_is_library(data), "Custom OpenXR manifest preserved. Maintain its layer manually.",
                               custom=True)
        if not (marker or legacy):
            return LayerStatus(False, f"Review the unrecognized library at {directory / LIBRARY}.")
        if not _is_library(data) or manifest is None:
            return LayerStatus(False, "The OpenXR layer is incomplete or damaged.", "repair")
        if not marker or marker[1] != _current_build():
            return LayerStatus(
                True, "An older layer is installed. Update it, then restart running OpenXR games.", "update",
            )
        return LayerStatus(True, "OpenXR layer is current.")
    except (UnicodeError, ValueError):
        return LayerStatus(False, f"Review the damaged manifest at {directory / MANIFEST}.")
    except OSError as error:
        return LayerStatus(False, str(error))


def device_choices(found, saved):
    available = [role for role in devices.ROLE_KEYWORD if not devices.resolve(role, found, {})]
    selected = {}
    for role in available:
        device = devices.resolve(role, found, saved)
        if device and devices.unknown(device):
            selected[device.path] = role
    return DeviceChoices(found, saved, available, selected)


def identify_devices(choices: DeviceChoices, selected: dict[str, str]) -> None:
    """Recheck the devices and settings the user saw before saving any changes."""
    found = devices.scan()
    saved = devices.load_config(strict=True)
    if ({d.path: d for d in found} != {d.path: d for d in choices.found}
            or saved != choices.saved):
        raise ValueError("The devices changed. Close this window and choose Identify device again.")
    if len(set(selected.values())) != len(selected):
        raise ValueError("Choose each part only once.")
    unknown = {d.path: d for d in choices.unknown}
    for path, role in selected.items():
        if path not in unknown or role not in choices.available:
            raise ValueError("Choose only parts that KAT Walk could not identify.")
    for path, role in choices.selected.items():
        if selected.get(path) != role:
            saved.pop(role, None)
    for path, role in selected.items():
        if choices.selected.get(path) == role:
            continue
        device = unknown[path]
        entry = dict(serial=device.serial, pid=device.pid, name=device.name, manual=True)
        if devices.manual_match(entry, found) != device:
            if not device.serial and not device.name:
                raise ValueError("This device has no name or serial number. KAT Walk can’t remember it.")
            raise ValueError("Two devices have the same ID. Disconnect the duplicate and try again.")
        # A newly recognized part can hide an older manual assignment. Moving
        # that device must not give it two roles when the known part goes away.
        for other in devices.ROLE_KEYWORD:
            previous = saved.get(other, {})
            if previous.get("manual") and devices.manual_match(previous, found) == device:
                del saved[other]
        saved[role] = entry
    devices.save_config(saved)


def status() -> dict[str, tuple[bool, str] | LayerStatus | ReceiverStatus]:
    found = devices.scan()
    saved = devices.load_config()
    receiver = devices.resolve("receiver", found, saved)
    usb = devices.c4f4_usb_nodes()
    if receiver:
        hardware = True, receiver.name or "KAT receiver detected"
    elif usb:
        # Receiver.run can rebind a detached usbhid device during Start.
        hardware = True, "KAT USB detected. Start will try to wake the receiver."
    else:
        hardware = False, "Connect the treadmill and switch on the base."
    if any(devices.unknown(d) for d in found):
        choices = device_choices(found, saved)
        if choices.available:
            if not receiver:
                hardware = False, "KAT Walk found a USB device but couldn’t identify the receiver."
            hardware = ReceiverStatus(*hardware, choices)
    paths = usb + [device.path for device in found]
    if paths and all(os.access(path, os.R_OK | os.W_OK) for path in paths):
        access = True, "USB and sensor access granted"
    elif _rules_installed():
        if paths:
            access = False, "Reconnect the USB cable to apply device permissions."
        else:
            access = True, "Device rules installed"
    else:
        access = False, "Allow access to KAT USB devices and sensors."
    return {
        "receiver": hardware,
        "access": access,
        "layer": _layer_status(_data_home() / LAYER_DIR),
    }


# The privileged process only receives constants. Never run checkout code or
# read the contents of a user-writable rules file with elevated permissions.
_INSTALL_ACCESS = f"""
from pathlib import Path
import os, subprocess, tempfile

path = Path({str(RULE_FILE)!r})
rules = {RULES!r}
try:
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent) as out:
        out.write(rules)
        out.flush()
        os.fchmod(out.fileno(), 0o644)
        os.link(out.name, path)
except FileExistsError:
    if path.is_symlink() or not path.is_file():
        raise SystemExit(2)
    lines = path.read_text().splitlines()
    if [s.strip() for s in lines if s.strip() and not s.startswith('#')] != rules.splitlines():
        raise SystemExit(2)
udev = '/usr/bin/udevadm'
subprocess.run([udev, 'control', '--reload-rules'], check=True)
for vendor in Path('/sys/bus/usb/devices').glob('*/idVendor'):
    if vendor.read_text().strip() == 'c4f4':
        subprocess.run([udev, 'trigger', '--settle', '--action=add',
                        '--parent-match=' + str(vendor.parent.resolve())], check=True)
"""


def install_access() -> None:
    """Request system authorization for the two KAT device permissions only."""
    if (RULE_FILE.exists() or RULE_FILE.is_symlink()) and not _rules_installed():
        raise RuntimeError(f"Existing rules at {RULE_FILE} differ. Review them before continuing.")
    try:
        result = subprocess.run(
            ["/usr/bin/pkexec", "/usr/bin/python3", "-IS", "-c", _INSTALL_ACCESS],
            cwd="/", stdin=subprocess.DEVNULL,
        )
    except FileNotFoundError as error:
        raise RuntimeError(
            "Install polkit's pkexec or ask an administrator to install 70-katvr.rules."
        ) from error
    if result.returncode == 126:
        raise RuntimeError("Authorization cancelled. Try again when ready.")
    if result.returncode:
        raise RuntimeError(
            "Could not apply device permissions. Check polkit, udev and existing rules."
        )


def _run(command: list[str], cwd: Path, *, stage: Path | None = None) -> None:
    # Keep Distrobox's normal data home so it can find the user's containers.
    env = None if stage is None else {**os.environ, "XDG_DATA_HOME": str(stage)}
    try:
        result = subprocess.run(
            command, cwd=cwd, env=env,
            stdin=subprocess.DEVNULL, capture_output=True,
        )
    except FileNotFoundError as error:
        raise RuntimeError(f"Install {command[0]} or select a build-ready Distrobox.") from error
    if result.returncode:
        if stage:
            raise RuntimeError(
                "The OpenXR layer could not be staged. Check disk space and permissions."
            )
        raise RuntimeError(
            "Layer setup failed. Check the build environment has make, g++, Vulkan headers "
            "and static libstdc++ and libgcc. For Distrobox, check the container name."
        )


def _backup_library(path: Path, file_id: tuple) -> Path:
    directory = _data_home() / "katwalk" / "layer-backups"
    _check_data_dir(directory)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    previous = _read_installed(path, file_id, 64 * 1024 * 1024)
    backup = directory / (hashlib.sha256(previous).hexdigest() + ".so")
    try:
        os.link(path, backup, follow_symlinks=False)
    except FileExistsError:
        saved = _installed_id(backup)
        if saved is None or _read_installed(backup, saved, 64 * 1024 * 1024) != previous:
            raise RuntimeError(f"Check the previous layer backup at {backup}.") from None
    return backup


def _publish_layer(source: Path, dest: Path, originals: tuple) -> None:
    manifest, library = originals
    if _layer_ids(dest) != originals:
        raise FileExistsError("The installed layer changed during the build. Check again.")
    library_path = dest / LIBRARY
    if library is None:
        os.link(source / LIBRARY, library_path)
    else:
        backup = _backup_library(library_path, library)
        # Replace the directory entry, leaving any mapped library inode intact.
        os.replace(source / LIBRARY, library_path)
    if manifest is not None:
        return  # the stock manifest still references the same library filename
    try:
        os.link(source / MANIFEST, dest / MANIFEST)
    except OSError:
        if library is None:
            if library_path.samefile(source / LIBRARY):
                library_path.unlink()
        else:
            rollback = source / LIBRARY
            os.link(backup, rollback)
            os.replace(rollback, library_path)
        raise


def install_layer(container: str = "") -> bool:
    """Build and stage the stock user layer before publishing either file."""
    container = container.strip()
    if container and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", container):
        raise ValueError("Enter the name of an existing Distrobox.")
    dest = _data_home() / LAYER_DIR
    originals = _layer_ids(dest)
    before = _layer_status(dest, originals)
    if not before.action:
        if before.ready:
            return False
        raise RuntimeError(before.detail)
    dest.mkdir(parents=True, exist_ok=True)
    # Build under a private shared home directory so Distrobox sees the same
    # files. The existing installer writes only into this staging directory.
    with tempfile.TemporaryDirectory(dir=dest) as tmp:
        staging = Path(tmp)
        build = staging / "openxr-driver"
        shutil.copytree(ROOT / "openxr-driver", build, ignore=shutil.ignore_patterns("bin"))
        (staging / "katwalk").mkdir()
        shutil.copyfile(ROOT / "katwalk/__init__.py", staging / "katwalk/__init__.py")
        command = ["make"]
        if container:
            command = ["distrobox", "enter", "--name", container, "--no-tty", "--", "make"]
        _run(command, build)
        _run(["bash", "install.sh"], build, stage=staging)
        source = staging / LAYER_DIR
        staged = _layer_status(source)
        if not staged.ready or staged.action:
            raise RuntimeError(f"Could not verify the staged layer. {staged.detail}")
        (source / MANIFEST).chmod(0o644)
        directory = os.open(dest, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(directory, fcntl.LOCK_EX)
            _publish_layer(source, dest, originals)
        finally:
            os.close(directory)
    return True

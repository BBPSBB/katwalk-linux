"""Manually cycle only the USB interface behind the open treadmill receiver."""

import errno
import fcntl
import os
from pathlib import Path
import stat
import struct
from typing import NamedTuple

from . import devices


# Linux usbdevice_fs.h, using the same usbfs ABI as sleeper and rebind_usbhid.
DISCONNECT_CLAIM = 0x8108551B
IF_DRIVER = 1
RELEASE_INTERFACE = 0x80045510
USB_IOCTL = 0xC0105512 if struct.calcsize("P") == 8 else 0xC00C5512
CONNECT = 0x5517
HIDRAW = Path("/sys/class/hidraw")
USB = Path("/dev/bus/usb")


class ReconnectError(OSError):
    def __init__(self, message, *, detached=False):
        super().__init__(message)
        self.detached = detached


class ReceiverTarget(NamedTuple):
    node: Path
    interface: Path
    number: int
    device: int


def _dev_number(path):
    major, minor = (path / "dev").read_text().strip().split(":")
    return os.makedev(int(major), int(minor))


def receiver_target(fd: int) -> ReceiverTarget:
    """Resolve the live hidraw descriptor without changing the driver."""
    receiver = devices.resolve("receiver")
    # A serial pin can point at an accessory. Require independent role evidence.
    if not receiver or not (
        receiver.role == "receiver"
        or (receiver.role is None and receiver.pid == devices.LEGACY_PID["receiver"])
    ):
        raise ReconnectError("Cannot identify the receiver. Check the KAT USB connection.")
    path = Path(receiver.path)
    raw = HIDRAW / path.name
    opened = os.fstat(fd)
    if (not stat.S_ISCHR(opened.st_mode) or not os.path.samestat(opened, path.stat())
            or opened.st_rdev != _dev_number(raw)):
        raise ReconnectError("The receiver changed. Wait for it to reconnect.")

    interface = (raw / "device").resolve(strict=True).parent
    usb = interface.parent
    if ((usb / "idVendor").read_text().strip().upper() != devices.VID
            or (usb / "idProduct").read_text().strip().upper() != receiver.pid
            or (interface / "driver").resolve(strict=True).name != "usbhid"):
        raise ReconnectError("Cannot verify the receiver. Check the KAT USB connection.")

    number = int((interface / "bInterfaceNumber").read_text(), 16)
    bus = int((usb / "busnum").read_text())
    address = int((usb / "devnum").read_text())
    return ReceiverTarget(USB / f"{bus:03d}" / f"{address:03d}", interface, number, _dev_number(usb))


def _reattach(usb_fd, target):
    driver = target.interface / "driver"
    if not driver.exists():
        try:
            fcntl.ioctl(usb_fd, USB_IOCTL, struct.pack("@iiP", target.number, CONNECT, 0))
        except OSError as exc:
            if exc.errno != errno.EBUSY:
                raise
    if driver.resolve(strict=True).name != "usbhid":
        raise ReconnectError("Unplug and reconnect the KAT USB cable.", detached=True)


def reconnect_receiver(fd: int, stop_event) -> None:
    """On success or a detached error, the caller must discard its old hidraw fd."""
    detached = False
    try:
        target = receiver_target(fd)
        usb_fd = os.open(target.node, os.O_RDWR | os.O_NOFOLLOW)
        try:
            opened = os.fstat(usb_fd)
            if (not stat.S_ISCHR(opened.st_mode) or opened.st_rdev != target.device
                    or receiver_target(fd) != target):
                raise ReconnectError("The receiver changed. Wait for it to reconnect.")
            if stop_event.is_set():
                raise ReconnectError("Reconnect cancelled.")
            claim = struct.pack("=II256s", target.number, IF_DRIVER, b"usbhid")
            fcntl.ioctl(usb_fd, DISCONNECT_CLAIM, claim)
            detached = True
            try:
                stop_event.wait(5.2)
            finally:
                try:
                    fcntl.ioctl(usb_fd, RELEASE_INTERFACE, struct.pack("=I", target.number))
                finally:
                    _reattach(usb_fd, target)
        finally:
            os.close(usb_fd)
    except ReconnectError:
        raise
    except (OSError, ValueError, OverflowError) as exc:
        if detached:
            message = "Could not restore the receiver. Unplug and reconnect the KAT USB cable."
        elif isinstance(exc, PermissionError):
            message = "Check device access in Setup, then try again."
        elif isinstance(exc, OSError) and exc.errno == errno.EBUSY:
            message = "Receiver busy. Close other treadmill apps and retry."
        else:
            message = "Receiver unavailable. Check the KAT USB cable and retry."
        raise ReconnectError(message, detached=detached) from exc

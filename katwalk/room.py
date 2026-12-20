"""Headset calibration with a private draft and an optional feed from Live."""

from collections import deque
from contextlib import ExitStack, nullcontext
from dataclasses import replace
import ctypes
import json
import math
import os
from pathlib import Path
import select
import signal
import sys
import tempfile
import threading
import time

from . import config, daemon, desktop_setup, overlay_xr
from .core.locomotion import LocomotionModel
from .core.pace import PacePreview
from .core.parser import parse
from .io.xr_pose import HmdYaw


class RoomReceiver(daemon.Receiver):
    def __init__(self, model, directory):
        super().__init__(model, output="none")
        self.reconnect_enabled = True
        self.directory = directory
        self.uncorrected = LocomotionModel(model.p)
        self._motion_queue = deque(maxlen=64)

    def request_recenter(self, sequence):
        with self.sample_lock:
            if (not self.latest.get("connected") or self.hmd_yaw is None
                    or self._recenter_seq != sequence):
                return False
            self._recenter_req = True
            return True

    def _poll_pose(self):
        super()._poll_pose()
        # A queued recenter must never capture the game's body-only fallback
        # or fire later when the wearer has turned to recover tracking.
        if self.hmd_yaw is None:
            with self.sample_lock:
                self._recenter_req = False

    def _accept_sample(self, frame, now):
        super()._accept_sample(frame, now)
        if frame.kind == "body" and self.latest.get("connected"):
            self._motion_queue.append((now, self.latest))

    def drain_motion(self, now):
        # A render tick can span multiple reports. Never count battery or
        # accessory snapshots as another motion reading.
        with self.sample_lock:
            samples = list(self._motion_queue)
            self._motion_queue.clear()
            latest = self.latest
        if samples and now - samples[0][0] >= daemon.STALL_S:
            samples = [(now, {"connected": False})] + [
                (stamp, state) for stamp, state in samples if now - stamp < daemon.STALL_S
            ]
        return samples, latest

    def _motion(self, *sample):
        # Compare the same physical stride in the same head frame with the
        # identical gains, smoothing and deadzone. Neither model emits input.
        self.uncorrected.p = self.model.p
        # A pipe read can contain multiple strides. Match their acquisition
        # times even if the desktop sent the frames together.
        stamp = self._last_report["body"]
        state = self.model.update(*sample, sample_time=stamp)
        before = self.uncorrected.update(*sample, sample_time=stamp)
        state["uncorrected_stick"] = self._stick(before)
        state["physical_moving"] = self.model.physical_moving
        return state

    def _lost_tracking(self, reason):
        with self.sample_lock:
            self.uncorrected.reset_tracking()
            super()._lost_tracking(reason)
            # Loss and recovery can both happen between renders.
            self._motion_queue.clear()
            self._motion_queue.append((time.monotonic(), self.latest))

    def _open_output(self, resources):
        # A normal sensor-only capture has no head tracking. Here the wearer
        # needs the same reference frame as a game, without an input writer.
        self._hmd = HmdYaw(path=self.directory / "poses")
        self._hmd.start()
        resources.callback(self._hmd.stop)


class SharedReceiver(RoomReceiver):
    """Consume only motion frames from the desktop's private pipe. Never open USB."""

    def run(self):
        with ExitStack() as stack:
            self._open_output(stack)
            pending = b""
            while not self.stop_flag:
                ready, _, _ = select.select([0], [], [], 0.05)
                self._poll_pose()
                if ready:
                    chunk = os.read(0, 65536)
                    if not chunk:
                        self._lost_tracking("Session ended")
                        return
                    pending += chunk
                    if len(pending) > 131072:
                        raise ValueError("Invalid calibration feed.")
                    while b"\n" in pending:
                        line, pending = pending.split(b"\n", 1)
                        self.consume(json.loads(line), time.monotonic())
                self._check_freshness(time.monotonic())
                if self._recenter_req and self.latest.get("connected") and self.hmd_yaw is not None:
                    self._recenter_req = False
                    self.recenter()

    def consume(self, packet, now):
        if now - packet["time"] >= daemon.STALL_S:
            self._check_freshness(now)
            return
        for stamp, raw in packet["frames"]:
            if now - stamp >= daemon.STALL_S:
                continue
            self._check_freshness(stamp)
            self._accept(parse(bytes.fromhex(raw)), stamp)
        if not packet["connected"]:
            if self.latest.get("connected"):
                self._lost_tracking("Waiting for receiver")
            self.latest = {**self.latest, **packet["health"], "connected": False,
                           "retry_id": packet["retry_id"]}

    def request_reconnect(self, token=None):
        state = self.latest
        token = token or state.get("retry_id")
        if token and token == state.get("retry_id") and state.get("can_reconnect"):
            print(f"KATWALK_RETRY {token}", flush=True)


class LiveFeed:
    """Bound the USB backlog even when OpenXR stalls or the child stops reading."""

    def __init__(self, session, frames):
        self.session = session
        self.frames = frames
        self.owner = session._run
        self.retry_id = None
        self.retry_generation = None

    def packet(self):
        now = time.monotonic()
        frames = []
        for _ in range(len(self.frames)):
            try:
                stamp, raw = self.frames.popleft()
            except IndexError:
                break
            if now - stamp < daemon.STALL_S:
                frames.append((stamp, raw.hex()))
        snapshot = self.owner.receiver.latest
        health = {k: snapshot[k] for k in (
            "status", "can_reconnect", "reconnect_error", "receiver_state", "sensor_health"
        ) if k in snapshot}
        generation = snapshot.get("reconnect_generation", 0)
        if not health.get("can_reconnect"):
            self.retry_id = None
        elif self.retry_id is None or self.retry_generation != generation:
            self.retry_generation = generation
            self.retry_id = str(time.monotonic_ns())
        packet = dict(time=now, frames=frames, connected=snapshot.get("connected", False),
                      health=health, retry_id=self.retry_id)
        return (json.dumps(packet, separators=(",", ":")) + "\n").encode()

    def current(self):
        return (self.session._run is self.owner and self.session.calibrating
                and self.session.phase == "running")

    def retry(self, token):
        snapshot = self.owner.receiver.latest
        if (self.current() and self.retry_id and token == self.retry_id
                and snapshot.get("can_reconnect")
                and self.retry_generation == snapshot.get("reconnect_generation", 0)):
            self.retry_id = None
            self.session.reconnect_receiver(generation=self.retry_generation)


def _library():
    setup = desktop_setup
    directory = setup._data_home() / setup.LAYER_DIR
    status = setup._layer_status(directory)
    if not status.ready or status.action:
        raise RuntimeError("Install or update the OpenXR layer in Setup before calibrating.")
    manifest, binary = setup._layer_ids(directory)
    content = setup._read_installed(directory / setup.MANIFEST, manifest, 64 * 1024)
    if json.loads(content) != setup._STOCK_MANIFEST:
        raise RuntimeError("VR calibration needs the KAT Walk OpenXR layer from Setup.")
    path = directory / setup.LIBRARY
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        data = setup._read_installed(path, binary, 64 * 1024 * 1024)
        marker = setup._BUILD_MARKER.search(data)
        if (setup._checked_id(path, os.fstat(fd)) != binary or not marker
                or marker[1] != setup._current_build()):
            raise RuntimeError("Update the OpenXR layer in Setup before calibrating.")
        try:
            return ctypes.CDLL(f"/proc/self/fd/{fd}").katwalkRunCalibration
        except (AttributeError, OSError):
            raise RuntimeError("Repair the OpenXR layer in Setup before calibrating.") from None
    finally:
        os.close(fd)


class _Practice:
    """Virtual viewer displacement from fresh, timestamped left-stick readings."""

    SPRINT_RAMP_S = 0.4

    def __init__(self):
        self.x = self.z = 0.0
        self.pause()

    def pause(self):
        self.last = self.center = None
        self.ramp = 0.0

    def move(self, stamp, motion):
        yaw = motion.get("hmd_yaw")
        stick = motion.get("stick")
        if (not motion.get("connected") or yaw is None or not stick or len(stick) != 2
                or not all(math.isfinite(v) for v in (stamp, yaw, *stick))):
            self.pause()
            return
        if self.last is not None and stamp <= self.last:
            return
        previous, center = self.last, self.center
        self.last, self.center = stamp, motion.get("recenter_seq")
        if (previous is None or center != self.center
                or stamp - previous >= daemon.STALL_S):
            self.ramp = 0.0
            return
        sx, sy = stick
        length = math.hypot(sx, sy)
        pace = motion.get("pace", {})
        if length < 0.05 or pace.get("previous") or not motion.get("physical_moving", True):
            self.ramp = 0.0
            return
        # Ease only the simulated sprint gain. Reversing mid-transition
        # retraces the same curve without a step in speed or steering.
        dt = stamp - previous
        step = (dt if pace.get("sprinting") else -dt) / self.SPRINT_RAMP_S
        t = self.ramp = min(1.0, max(0.0, self.ramp + step))
        gain = 1.0 + 0.5 * t * t * (3 - 2 * t)
        # The model maps 5 km/h to full stick. Rotate (right, 0, -forward)
        # from headset space into LOCAL once, including the initial recenter.
        distance = dt * (5.0 / 3.6) * gain / max(1.0, length)
        angle = math.radians(yaw)
        c, s = math.cos(angle), math.sin(angle)
        self.x += distance * (c * sx - s * sy)
        self.z -= distance * (s * sx + c * sy)


class Room:
    def __init__(self, directory, panel, *, shared=False):
        self.panel = panel
        self.pace = PacePreview(panel.params)
        reader = SharedReceiver if shared else RoomReceiver
        self.practice = _Practice()
        self.preview = panel.params
        # Never latch auto-walk in practice. Save the original preference.
        self.receiver = reader(LocomotionModel(replace(self.preview, cruise_enabled=0)), directory)
        self.receiver.model.correction = panel.correction
        self.worker = threading.Thread(target=self.receiver.run)
        self.hud = overlay_xr.HudWriter(room=True)
        self.laser = overlay_xr.LaserReader(room=True)
        self.cancelled = False
        self.saved = False
        self.unchanged = False
        self.cursor = None
        self.cursor_until = self.next_frame = 0.0
        self.held_stepper = None
        self.repeat_due = 0.0
        self.last_frame = self.last_state = None
        self.rendered_retry = None
        self.failure = None

    def tick(self):
        if self.cancelled or self.saved or self.unchanged:
            return 1
        try:
            if not self.worker.is_alive():
                raise RuntimeError("Treadmill input stopped. Check the receiver in Setup.")
            self._update(time.monotonic())
        except Exception as exc:
            # Exceptions must never escape a ctypes callback.
            self.failure = exc
            return 1
        return int(self.saved or self.cancelled or self.unchanged)

    def _update(self, now):
        previous_page = self.panel.page
        samples, state = self.receiver.drain_motion(now)
        if not state.get("connected") and state is not self.last_state:
            samples = [(now, state)]
        self.last_state = state
        for stamp, motion in samples:
            if not motion.get("connected") or motion.get("hmd_yaw") is None:
                self.pace = PacePreview(self.panel.params)
            else:
                motion = {**motion, "sample_time": stamp, "pace": self.pace.update(stamp, motion)}
            if (previous_page in ("trial", "adjust") and not self.panel.error
                    and self.panel._pending is None):
                self.practice.move(stamp, motion)
            else:
                self.practice.pause()
            self.panel.update(motion)
        width, height = overlay_xr.ROOM_SIZE
        if now >= self.cursor_until or not self.panel.tracked:
            self.held_stepper = None
        clicked = False
        for event, button, x, y, on_panel in self.laser.poll():
            if event == overlay_xr.EV_UP and button == overlay_xr.BTN_TRIGGER:
                self.held_stepper = None
            if not on_panel or not (0 <= x < width and 0 <= y < height):
                self.held_stepper = None
                continue
            self.cursor = (int(x), int(y))
            self.cursor_until = now + 0.25
            # Only fresh pointer samples on the same +/- button may repeat.
            if event == overlay_xr.EV_MOVE and self.held_stepper and not clicked:
                if self.panel.repeat_at(x, y) != self.held_stepper:
                    self.held_stepper = None
                elif now >= self.repeat_due:
                    self.panel.click(x, y)
                    self.repeat_due = now + 0.09
                    self.next_frame = 0.0
                continue
            if event != overlay_xr.EV_DOWN or button != overlay_xr.BTN_TRIGGER:
                continue
            # A pointer move can follow the button edge in the same poll.
            # Wait for the next render to repopulate the clickable targets.
            clicked = True
            self.held_stepper = self.panel.repeat_at(x, y)
            self.repeat_due = now + 0.45
            action = self.panel.click(x, y)
            self.next_frame = 0.0
            if action == "cancel":
                self.cancelled = True
                return
            if action == "done":
                self.unchanged = True
                return
            if action == "reconnect" and self.rendered_retry is not None:
                # Retry only the fault on screen when the trigger was pressed.
                self.receiver.request_reconnect(self.rendered_retry)
                self.rendered_retry = None
            if action == "recenter" and not self.receiver.request_recenter(self.panel._pending):
                self.panel._pending = None
            if action == "save":
                try:
                    config.save_calibration(self.panel.params, *self.panel.settings)
                except (ValueError, OSError):
                    self.panel.error = "Could not save. Check profile permissions."
                    break
                self.saved = True
                return
        if self.panel.page == "welcome" and previous_page != "welcome":
            self.receiver._recenter_req = False
            self.held_stepper = None
            self.practice = _Practice()
            self.pace = PacePreview(self.panel.params)
        if self.panel.params is not self.preview or self.panel.correction != self.receiver.model.correction:
            self.preview = self.panel.params
            with self.receiver.sample_lock:
                self.receiver.model.p = replace(self.preview, cruise_enabled=0)
                self.receiver.model.correction = self.panel.correction
        self.pace.retune(self.panel.params)
        # Freeze travel on tracking loss but keep the world anchored. Only
        # leaving practice should place the course in front of the user again.
        active = self.panel.page in ("trial", "adjust")
        scene = self.practice.x, active, self.practice.z
        changed = None
        if self.hud.scene is None or self.hud.scene[1] != active:
            self.next_frame = 0.0
        if now >= self.next_frame:
            self.next_frame = now + 1 / 24
            self.rendered_retry = state.get("retry_id", state.get("reconnect_generation"))
            pixels = self.panel.render(self.cursor if now < self.cursor_until else None).tobytes()
            if pixels != self.last_frame:
                changed = self.last_frame = pixels
        self.hud.publish(changed, scene=scene)

    def run(self, native):
        callback = ctypes.CFUNCTYPE(ctypes.c_int)
        native.argtypes = [callback, ctypes.c_char_p, ctypes.c_uint32]
        native.restype = ctypes.c_int
        error = ctypes.create_string_buffer(512)
        self.worker.start()
        try:
            result = native(callback(self.tick), error, len(error))
            if self.failure:
                raise self.failure
            if result and not self.cancelled:
                raise RuntimeError(error.value.decode(errors="replace") or "OpenXR calibration failed.")
        finally:
            self.receiver.stop_flag = True
            self.worker.join()
            self.hud.mm.close()
            if self.laser.mm is not None:
                self.laser.mm.close()
        return self.saved


def main():
    import argparse
    from .room_panel import RoomPanel
    from .tuning import LIMITS, validate

    runtime = Path(os.environ.get("XDG_RUNTIME_DIR") or Path.home() / ".cache")
    try:
        parser = argparse.ArgumentParser()
        parser.add_argument("--live", action="store_true")
        for key in LIMITS:
            parser.add_argument("--" + key, type=float)
        args = vars(parser.parse_args())
        shared = args.pop("live")
        preview = {k: validate(k, v) for k, v in args.items() if v is not None}
        lock = nullcontext() if shared else daemon.session_lock()
        with lock, tempfile.TemporaryDirectory(dir=runtime, prefix="katwalk-room-") as tmp:
            overlay_xr.DIR = os.environ["KATWALK_CALIBRATION_DIR"] = tmp
            native = _library()
            params = config.load_params()
            panel = RoomPanel(params, config.load_correction(), preview=replace(params, **preview))
            room = Room(Path(tmp), panel, shared=shared)

            def cancel(*_):
                room.cancelled = True

            signal.signal(signal.SIGTERM, cancel)
            signal.signal(signal.SIGINT, cancel)
            saved = room.run(native)
            result = "Saved" if saved else "Unchanged" if room.unchanged else "Cancelled"
            print("KATWALK_ROOM " + result, flush=True)
            return 0
    except BlockingIOError:
        message = "Stop the current KAT Walk session before calibrating."
    except (RuntimeError, ValueError, OSError) as exc:
        message = str(exc)
    print("KATWALK_ROOM " + message.splitlines()[0][:400], flush=True)
    return 1


def launch(window):
    """Run OpenXR outside Qt's event loop and isolate the room from gameplay."""
    from PySide6.QtCore import QProcess

    if window.room_process is not None:
        return
    session = window.session
    feed = None
    if session.active:
        try:
            feed = LiveFeed(session, session.begin_calibration())
        except (OSError, ValueError) as exc:
            window.room_finished(str(exc))
            return
    process = QProcess(window)
    process.setWorkingDirectory(str(desktop_setup.ROOT))
    process.setProgram(sys.executable)
    args = ["-m", "katwalk.room"] + (["--live"] if feed else [])
    for key, value in session.edits.calibration_values().items():
        args.extend(["--" + key, str(value)])
    process.setArguments(args)
    output = bytearray()

    def read_output():
        output.extend(process.readAllStandardOutput().data())
        while b"\n" in output:
            line, _, rest = output.partition(b"\n")
            output[:] = rest
            if line.startswith(b"KATWALK_ROOM "):
                process.setProperty("room_result", line[13:].decode(errors="replace")[:400])
            if (feed and window.room_process is process and not process.property("cancelling")
                    and line.startswith(b"KATWALK_RETRY ")):
                feed.retry(line[14:].decode(errors="replace"))
        if len(output) > 4096:
            output.clear()

    process.readyReadStandardOutput.connect(read_output)

    if feed:
        from PySide6.QtCore import QTimer

        timer = QTimer(process, interval=16)

        def pump():
            if window.room_process is not process or process.property("cancelling"):
                timer.stop()
            elif not feed.current():
                timer.stop()
                process.closeWriteChannel()
            elif process.bytesToWrite() == 0:
                process.write(feed.packet())

        timer.timeout.connect(pump)
        process.started.connect(lambda: timer.start())

    def finished(code, _status):
        if window.room_process is not process:
            return
        window.room_process = None
        read_output()
        if feed:
            timer.stop()
            if session._run is feed.owner:
                session.end_calibration(saved=not code and process.property("room_result") == "Saved")
        message = process.property("room_result") or "VR calibration stopped unexpectedly."
        if not code and message == "Saved":
            if not feed:
                session.reload_settings()
            message = "Calibration saved."
        elif not code and message == "Cancelled":
            message = "Calibration cancelled."
        elif not code and message == "Unchanged":
            message = "Settings unchanged."
        window.room_finished(message)
        process.deleteLater()

    def failed(error):
        if error == QProcess.ProcessError.FailedToStart:
            finished(1, None)

    process.finished.connect(finished)
    process.errorOccurred.connect(failed)
    window.room_process = process
    process.start()


if __name__ == "__main__":
    raise SystemExit(main())

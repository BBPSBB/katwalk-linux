"""Own one desktop play session or a sensor-only recording."""

from __future__ import annotations

import errno
import os
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from collections import deque
from contextlib import closing, nullcontext
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal

from katwalk import capture, config, control, daemon, tuning
from katwalk.core.locomotion import LocomotionModel, Params
from katwalk.desktop_history import SessionStats, unpack_timeline
from katwalk.desktop_setup import _owner_controlled
from katwalk.io import driverlink, transport
from katwalk.profile_edits import ProfileEdits

PORT = 8770


def _check_transport():
    """The layer and HUD share a fixed directory visible inside Proton."""
    for directory in {path.parent for path in driverlink.input_paths()}:
        with transport.shared_directory(directory, create=True) as (fd, private):
            for name in ("input", "hud", "laser", "buttons-v1", "hud-settings-v1",
                         "poses", "game-v1", "recenter", "xr-layer.log"):
                try:
                    entry = os.stat(name, dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                transport.check_file(entry, private, directory / name)


class _SessionModel(LocomotionModel):
    """Observe every frame, including when the window is hidden."""

    def __init__(self, params):
        super().__init__(params)
        self.active_seconds = 0.0
        self.session_steps = 0
        self.stats = None

    def reset_tracking(self):
        super().reset_tracking()
        self._previous_frame = None
        self._seen_ground = set()

    def update(self, body_quat, foot_left, foot_right, ground_left=False, ground_right=False):
        now = time.monotonic()
        previous = self._previous_frame
        self._previous_frame = now
        gap = previous is None or now - previous >= daemon.STALL_S
        if gap:
            self._seen_ground.clear()
        before = self.steps
        was_active = self.physical_moving
        state = super().update(body_quat, foot_left, foot_right, ground_left, ground_right)
        active_dt = now - previous if not gap and was_active and self.physical_moving else 0
        self.active_seconds += active_dt
        if self.stats is not None:
            # Grounded shoe motion before walking sensitivity, cruise and directional gains.
            kmh = self.amp * Params.speed_scale if self.physical_moving else 0.0
            self.stats.speed(now - self.started_mono, kmh, active_dt)
        # A previously unseen stationary shoe settling on the deck isn't a step.
        if self.steps > before and (self._last_foot in self._seen_ground or self.physical_moving):
            self.session_steps += 1
        if ground_left:
            self._seen_ground.add("L")
        if ground_right:
            self._seen_ground.add("R")
        return state


def _history_db(*, create=False, pulse=False):
    # XDG_DATA_HOME itself may point to a personal disk. SQLite reopens by
    # pathname, so guard both directories before checking the file.
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share").resolve()
    path = data / "katwalk" / "sessions.sqlite3"
    for folder in (data, path.parent):
        if create:
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = folder.lstat()
        if not stat.S_ISDIR(info.st_mode) or not _owner_controlled(info):
            raise PermissionError(f"Unsafe history directory at {folder}")
    # Pre-create privately, since SQLite otherwise inherits the process umask.
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(path, flags | (os.O_CREAT if create else 0), 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise PermissionError(f"Unsafe session history file at {path}")
        if pulse and info.st_mode & 0o077:
            if not create:
                raise PermissionError(f"Check private session history permissions at {path}")
            # A legacy summary database can predate private file creation.
            os.fchmod(fd, 0o600)
    finally:
        os.close(fd)
    if not pulse and info.st_mode & 0o077:
        # A legacy steps-only database can be readable by others. Check for
        # stored pulse data before loading its summaries or adding a session.
        with closing(sqlite3.connect(path, timeout=0.25)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                          "AND name IN ('pulse_summary', 'pulse_samples', 'session_stats')").fetchone():
                raise PermissionError(f"Check private session history permissions at {path}")
    return sqlite3.connect(path, timeout=0.25)


def _history_rows(db):
    db.row_factory = sqlite3.Row
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    fields = "s.rowid AS session_id, s.*"
    join = ""
    if "pulse_summary" in tables:
        fields += ", p.session_id AS pulse_id, p.hr_avg, p.hr_peak"
        join = "LEFT JOIN pulse_summary AS p ON s.rowid = p.session_id "
    if "session_stats" in tables:
        fields += ", t.session_id AS timeline_id, t.distance_m, t.avg_kmh, t.peak_kmh, t.hr_avg, t.hr_peak"
        join += "LEFT JOIN session_stats AS t ON s.rowid = t.session_id"
    rows = db.execute(f"SELECT {fields} FROM sessions AS s {join} ORDER BY s.rowid DESC")
    return [{k: v for k, v in zip(row.keys(), row) if v is not None} for row in rows]


def _history(summary=None, *, stats=None, elapsed=0):
    try:
        connection = _history_db(create=summary is not None, pulse=stats is not None)
    except FileNotFoundError:
        if summary is None:
            return []
        raise
    with closing(connection) as db:
        db.execute("CREATE TABLE IF NOT EXISTS sessions "
                   "(started_at TEXT, steps INTEGER, active_seconds REAL)")
        if summary is not None:
            with db:
                rowid = db.execute("INSERT INTO sessions VALUES (?, ?, ?)", summary).lastrowid
                if stats is not None and (stats.hr_peak is not None or stats.peak_kmh is not None):
                    # Preserve the three-column sessions table for old clients.
                    db.execute("CREATE TABLE IF NOT EXISTS session_stats "
                               "(session_id INTEGER PRIMARY KEY, distance_m REAL, avg_kmh REAL, "
                               "peak_kmh REAL, hr_avg REAL, hr_peak INTEGER, duration INTEGER, "
                               "speed BLOB, pulse BLOB)")
                    db.execute("INSERT INTO session_stats VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                               (rowid, *stats.packed(summary[2], elapsed)))
        return _history_rows(db)


class _Run(threading.Thread):
    """One start/stop cycle. Keep the port and ownership until cleanup finishes."""

    def __init__(self, model, recording=None):
        super().__init__()
        self.started_at = datetime.now().astimezone().isoformat()
        self.started_mono = time.monotonic()
        self.calibration_started = None
        self.elapsed = None
        self.sensor_only = recording is not None
        self.receiver = daemon.Receiver(model, output="none" if self.sensor_only else "vr")
        self.receiver.recording = recording
        if not self.sensor_only:
            model.started_mono = self.started_mono
            self.stats = model.stats = SessionStats()
            self.receiver.on_pulse = self._pulse
        self.hud = None
        self.error = ""
        self.edit_lock = self.receiver.edit_lock
        self.profiles_changed = self.receiver.profiles_changed

    def _pulse(self, timestamp, bpm):
        self.stats.pulse(timestamp - self.started_mono, bpm)

    def request_stop(self):
        # The receiver waits five seconds for device sleep after Stop.
        if self.elapsed is None:
            end = self.calibration_started if self.calibration_started is not None else time.monotonic()
            self.elapsed = end - self.started_mono
        self.receiver.stop_flag = True

    def run(self):
        try:
            if self.sensor_only:
                with daemon.session_lock():
                    if not self.receiver.stop_flag:
                        self.receiver.run()
                return
            with daemon.session_lock(), control.server(PORT, self.receiver):
                _check_transport()
                if self.receiver.stop_flag:
                    return
                try:
                    self.hud = subprocess.Popen(
                        [sys.executable, "-m", "katwalk.overlay_xr", "--port", str(PORT)],
                        cwd=Path(__file__).resolve().parents[1],
                        umask=0o077,
                    )
                    self.receiver.run()
                    if not self.receiver.stop_flag:
                        self.error = self.receiver.latest.get("status", "The receiver stopped.")
                finally:
                    self.request_stop()
                    if self.hud is not None:
                        self.hud.terminate()
                        try:
                            self.hud.wait(timeout=2)
                        except subprocess.TimeoutExpired:
                            self.hud.kill()
                            self.hud.wait()
        except BlockingIOError:
            self.error = "Another KAT Walk session is running. Stop it first."
        except Exception as exc:
            if isinstance(exc, OSError) and exc.errno == errno.EADDRINUSE:
                self.error = f"Port {PORT} is in use. Close the app using it and retry."
            else:
                self.error = f"Session failed. {exc}"


class Session(QObject):
    changed = Signal()

    def __init__(self):
        super().__init__()
        self._run = None
        self.phase = "idle"
        self.state = {}
        self.capture = capture.idle_status()
        self._model = _SessionModel(config.load_params())
        self.edits = ProfileEdits(self._model.p)
        self.edit_target = str(time.monotonic_ns())
        self._refresh_profiles()
        self.message = config.recovery_notice()
        self.history = []
        try:
            self.history = _history()
        except (sqlite3.Error, OSError) as exc:
            self.message = f"Could not read session history. {exc}"
        self._timer = QTimer(self)
        self._timer.setInterval(80)
        self._timer.timeout.connect(self._refresh)

    @property
    def active(self):
        return self._run is not None

    @property
    def sensor_only(self):
        return self.active and self._run.sensor_only

    @property
    def calibrating(self):
        return self.active and self._run.calibration_started is not None

    def begin_calibration(self):
        runtime = self._run
        if (runtime is None or self.phase != "running" or self.sensor_only or self.calibrating
                or self.capture["active"]):
            raise ValueError("Wait for the session to start and finish any motion capture.")
        receiver = runtime.receiver
        # Roughly one freshness window at the receiver's 250 reports/s.
        frames = deque(maxlen=64)
        with runtime.edit_lock, receiver.sample_lock:
            if receiver.game_connected:
                raise ValueError("Close the game before calibrating.")
            if receiver.stop_flag or not receiver.latest.get("connected"):
                raise ValueError("Check sensor tracking on Live.")
            receiver.share_input(frames)
            runtime.calibration_started = time.monotonic()
            receiver.change_target()
        self._refresh()
        return frames

    def end_calibration(self, *, saved=False):
        runtime = self._run
        if not self.calibrating:
            return
        receiver = runtime.receiver
        with runtime.edit_lock, receiver.sample_lock:
            runtime.started_mono += time.monotonic() - runtime.calibration_started
            self._model.started_mono = runtime.started_mono
            runtime.calibration_started = None
            if not receiver.stop_flag:
                if saved:
                    self.edits.calibration_saved()
                self._model.p = self.edits.select(receiver.game_name)
                receiver.game_customized = self.edits.customized
                enabled, left, right = config.load_correction()
                self._model.correction = (left, right) if enabled else (0.0, 0.0)
                receiver.share_input(None)
                receiver.change_target()
            else:
                receiver.calibration_frames.clear()
                receiver.calibration_frames = None
        self._refresh()

    @staticmethod
    def pulse_timeline(pulse_id):
        with closing(_history_db(pulse=True)) as db:
            return db.execute("SELECT elapsed, bpm FROM pulse_samples WHERE session_id = ? "
                              "ORDER BY ordinal", (pulse_id,)).fetchall()

    @staticmethod
    def timeline(timeline_id):
        with closing(_history_db(pulse=True)) as db:
            row = db.execute("SELECT duration, peak_kmh, speed, pulse FROM session_stats "
                             "WHERE session_id = ?", (timeline_id,)).fetchone()
            return unpack_timeline(*row) if row else ([], [])

    def delete_history(self, expected, record):
        """Delete one record or, for None, all sessions shown at confirmation."""
        with closing(_history_db()) as db, db:
            # Stop can save a new session while the confirmation dialog is open.
            db.execute("BEGIN IMMEDIATE")
            current = _history_rows(db)
            confirmed = current == expected and (record is None or record in current)
            if confirmed:
                tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                for table, key in (("pulse_samples", "session_id"), ("pulse_summary", "session_id"),
                                   ("session_stats", "session_id"), ("sessions", "rowid")):
                    if table in tables:
                        if record is None:
                            db.execute(f"DELETE FROM {table}")
                        else:
                            db.execute(f"DELETE FROM {table} WHERE {key} = ?", (record["session_id"],))
                current = _history_rows(db)
        self.history = current
        self.changed.emit()
        return confirmed

    def start(self):
        if self.active:
            return
        self._start()

    def _start(self, recording=None):
        self.state = {}
        self.phase = "starting"
        self._model = _SessionModel(self.edits.select())
        self.message = config.recovery_notice()
        self._run = _Run(self._model, recording)
        self._run.receiver.edits = self.edits
        self._refresh_profiles()
        self._run.start()
        self._timer.start()
        self.changed.emit()

    def start_capture(self, lead=45):
        if self.capture["active"] or self.sensor_only or self.phase == "stopping" or self.calibrating:
            return
        recording = capture.Recording(daemon.REC_DIR, max(5, min(600, int(lead))))
        self.capture = recording.status
        if self.active:
            self._run.receiver.recording = recording
            self.changed.emit()
        else:
            self._start(recording)

    def skip_capture(self):
        if self.active and self.capture["active"]:
            self._run.receiver.recording.skip(self.capture["phase"], self.capture["index"])

    def cancel_capture(self):
        if self.active and self.capture["active"]:
            recording = self._run.receiver.recording
            recording.cancel()
            self.capture = recording.status
            if self.sensor_only:
                self.stop()
            else:
                self.changed.emit()

    def stop(self):
        if self.active and self.phase != "stopping":
            self.phase = "stopping"
            self._run.request_stop()
            self.changed.emit()

    def shutdown(self):
        """Finish cleanup when Qt leaves its event loop before the next timer tick."""
        runtime = self._run
        if runtime is not None:
            self._timer.stop()
            runtime.request_stop()
            runtime.join()
            self._finish(runtime)

    def recenter(self):
        if not self.sensor_only and self.phase == "running" and self.state.get("connected"):
            self._run.receiver._recenter_req = True
        else:
            self.message = "Connect the sensors before recentering."
            self.changed.emit()

    def reconnect_receiver(self, *, generation=None):
        # The room can see a new fault before the next desktop refresh.
        # Each caller supplies the generation it saw. The reader checks it
        # against live health before accepting a request.
        if generation is None:
            if not self.state.get("can_reconnect"):
                return
            generation = self.state.get("reconnect_generation")
        if (self.active and not self.sensor_only and self.phase == "running"
                and self._run.receiver.request_reconnect(generation)):
            self.state = {**self.state, "can_reconnect": False, "receiver_state": "reconnecting",
                          "status": "Reconnecting receiver…", "reconnect_error": ""}
            self.changed.emit()

    def _refresh(self):
        runtime = self._run
        if runtime is None:
            return
        receiver = runtime.receiver
        if not runtime.is_alive():
            self._finish(runtime)
            return
        if receiver.recording is not None:
            self.capture = receiver.recording.status
            if runtime.sensor_only and not self.capture["active"] and not receiver.stop_flag:
                self.stop()
        if runtime.hud is not None and runtime.hud.poll() is not None and not receiver.stop_flag:
            runtime.error = "The wrist HUD exited. Check the installation and retry."
            self.stop()
        with runtime.edit_lock:
            if runtime.profiles_changed.is_set():
                runtime.profiles_changed.clear()
                self._refresh_profiles()
            state = receiver.latest
        if self.phase == "starting" and state.get("receiver_state", state.get("status")) != "starting":
            self.phase = "running"
        connected = state.get("connected", False) and self.phase == "running"
        self.state = {
            **(state if connected else {"connected": False, "status": state.get("status", "")}),
            "sensors": state.get("sensors", {}) if self.phase == "running" else {},
            "sensor_health": state.get("sensor_health", {}) if self.phase == "running" else {},
            "receiver_state": state.get("receiver_state", "starting"),
            "can_reconnect": bool(state.get("can_reconnect")) and self.phase == "running"
                             and not self.sensor_only,
            "reconnect_generation": state.get("reconnect_generation"),
            "reconnect_error": state.get("reconnect_error", ""),
            "accessories": state.get("accessories", {}) if self.phase == "running" else {},
            "recenter_seq": receiver._recenter_seq,
            "steps": self._model.session_steps,
            "active_seconds": self._model.active_seconds,
            "output_ready": receiver.output_ready and self.phase != "stopping",
            "game_connected": receiver.game_connected,
            "game_name": self.game_name,
            "game_customized": self.game_customized,
            "edit_target": self.edit_target,
            "params": self.params,
        }
        if receiver._reconnect_requested.is_set():
            self.state.update(can_reconnect=False, receiver_state="reconnecting",
                              status="Reconnecting receiver…", reconnect_error="")
        self.changed.emit()

    def _finish(self, runtime):
        self._timer.stop()
        runtime.receiver.on_pulse = None
        if runtime.receiver.calibration_frames is not None:
            runtime.receiver.calibration_frames.clear()
            runtime.receiver.calibration_frames = None
            runtime.calibration_started = None
        if runtime.receiver.recording is not None:
            # The reader closed its files before exit. A request may still be
            # waiting if startup failed or it arrived after the final tick.
            if runtime.receiver.recording.status["phase"] == "waiting":
                runtime.receiver.recording.finish(runtime.error or "Session stopped.")
            self.capture = runtime.receiver.recording.status
        self._run = None
        self.state = {}
        self.phase = "error" if runtime.error else "idle"
        self.message = runtime.error
        # A client may have committed an edit between the last timer tick and Stop.
        with runtime.edit_lock:
            self._model.p = self.edits.select()
            self.edit_target = str(time.monotonic_ns())
            self._refresh_profiles()
        self._model.stats = None
        if not runtime.sensor_only and (
            self._model.session_steps or self._model.active_seconds or runtime.stats.hr_peak
        ):
            try:
                summary = runtime.started_at, self._model.session_steps, self._model.active_seconds
                self.history = _history(summary, stats=runtime.stats, elapsed=runtime.elapsed or 0)
            except (sqlite3.Error, OSError) as exc:
                self.message = f"Could not save this session. {exc}"
        self.changed.emit()

    def _refresh_profiles(self):
        receiver = self._run.receiver if self.active else None
        if receiver:
            self.edits = receiver.edits
            self.edit_target = receiver.edit_target
        self.profile, self.profiles = config.list_profiles()
        self.selected_game = self.edits.game
        self.pending_games = {name for kind, name in self.edits.pending if kind == "game"}
        self.pending_profiles = {name for kind, name in self.edits.pending if kind == "profile"}
        self.games = sorted(set(config.list_games()) | self.pending_games
                            | ({self.selected_game} if self.selected_game else set()))
        self.personal_dirty = bool(self.edits.personal)
        self.profile_dirty = self.edits.key in self.edits.pending
        self.dirty = self.edits.dirty
        self.params = asdict(self._model.p)
        self.correction_enabled = config.load_correction()[0]
        self.game_name = receiver.game_name if receiver else ""
        self.game_customized = self.edits.customized

    def reload_settings(self):
        """Pick up a saved calibration without overwriting game trials."""
        if not self.active:
            self.edits.calibration_saved()
            self._model.p = self.edits.select(self.selected_game)
            self.edit_target = str(time.monotonic_ns())
            self._refresh_profiles()
            self.changed.emit()

    def _edit(self, action, *, target=None, switch=False):
        guard = self._run.edit_lock if self.active else nullcontext()
        try:
            with guard:
                if self.phase == "stopping":
                    raise ValueError("Wait for the session to stop.")
                if self.calibrating:
                    raise ValueError("Finish calibration before editing the play profile.")
                receiver = self._run.receiver if self.active else None
                current = receiver.edit_target if receiver else self.edit_target
                if self.edit_target != current or (target is not None and target != current):
                    raise ValueError("The active settings changed. Try again.")
                action()
                if switch:
                    self._model.reset_sprint()
                    if receiver:
                        receiver.game_customized = self.edits.customized
                        receiver.change_target()
                    else:
                        self.edit_target = str(time.monotonic_ns())
                self._refresh_profiles()
            self.message = ""
        except (OSError, ValueError) as exc:
            self.message = str(exc)
        self.changed.emit()

    def set_param(self, key, value, *, edit_target=None):
        def apply():
            values = {key: tuning.validate(key, value)}
            if self.active:
                self._run.receiver.edit_settings(values, self.edit_target)
            else:
                self._model.p = self.edits.update(values)
        self._edit(apply, target=edit_target)

    def save_changes(self, *, edit_target=None):
        def save():
            self._model.p = self.edits.save()
        self._edit(save, target=edit_target, switch=True)

    def revert_changes(self, *, edit_target=None):
        def revert():
            self._model.p = self.edits.revert()
        self._edit(revert, target=edit_target, switch=True)

    def use_shared_settings(self, *, edit_target=None):
        def reset():
            self._model.p = self.edits.use_shared()
            if not self.game_name:
                self._model.p = self.edits.select()
        self._edit(reset, target=edit_target, switch=True)

    def select_game(self, name, *, edit_target=None):
        def select():
            if self.active and self._run.receiver.game_connected:
                raise ValueError("The running game determines the game profile.")
            if not name or name not in self.games:
                raise ValueError("Game unavailable.")
            self._model.p = self.edits.select(name)
        self._edit(select, target=edit_target, switch=True)

    def load_profile(self, name, *, edit_target=None):
        def load():
            if self.game_name:
                self._model.p = self.edits.preview(name)
                return
            if config.load_profile(name, strict=True) is None:
                raise ValueError("Profile unavailable.")
            self._model.p = self.edits.select()
        self._edit(load, target=edit_target, switch=True)

    def save_profile(self, name, *, edit_target=None):
        def save():
            if not name.strip():
                raise ValueError("Enter a profile name.")
            if self.game_name or name.strip() in config.list_profiles()[1]:
                raise ValueError("Choose a new profile name outside a game.")
            config.save_profile(name.strip(), self._model.p, strict=True)
            if not self.edits.game:
                self.edits.pending.pop(self.edits.key, None)
            self._model.p = self.edits.select()
        self._edit(save, target=edit_target, switch=True)

    def delete_profile(self, name, *, edit_target=None):
        def delete():
            if self.selected_game or name == config.DEFAULT:
                raise ValueError("The default profile cannot be deleted.")
            if not config.delete_profile(name, strict=True):
                raise ValueError("Keep at least one profile.")
            self.edits.pending.pop(("profile", name), None)
            self._model.p = self.edits.select()
        self._edit(delete, target=edit_target, switch=True)

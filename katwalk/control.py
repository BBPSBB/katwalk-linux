"""Loopback wrist HUD controls, scoped to one running KAT Walk session and desktop user."""

from __future__ import annotations

import json
import os
import secrets
import stat
import tempfile
import threading
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__, tuning

HOST = "127.0.0.1"


def _directory() -> Path:
    # Keep authorization separate from the shared directory mounted in games.
    root = Path(os.environ.get("XDG_RUNTIME_DIR") or Path.home() / ".cache")
    path = root / "katwalk-control"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("KAT Walk needs a private control directory.")
    return path


def request(port: int, path: str, data: dict | None = None, *, timeout=1.0) -> dict:
    """Local Python client. Connect directly, bypassing proxies and HTTP redirects."""
    fd = os.open(_directory() / f"{port}.key", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError("Unsafe KAT Walk session file.")
        key = stream.read(64).decode("ascii")
    conn = HTTPConnection(HOST, port, timeout=timeout)
    try:
        headers = {"Authorization": f"Bearer {key}"}
        body = None
        if data is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(data, allow_nan=False).encode()
        conn.request("GET" if data is None else "POST", path, body, headers)
        response = conn.getresponse()
        if response.status != 200:
            raise OSError(f"KAT Walk request failed ({response.status}).")
        return json.load(response)
    except HTTPException as error:
        raise OSError("KAT Walk session unavailable.") from error
    finally:
        conn.close()


class _Server(ThreadingHTTPServer):
    def __init__(self, port, receiver):
        super().__init__((HOST, port), Handler)
        self.host = f"{HOST}:{self.server_port}"
        self.receiver = receiver
        self.edit_lock = receiver.edit_lock
        self.profiles_changed = receiver.profiles_changed
        self.closed = threading.Event()
        self.key = secrets.token_urlsafe(32)


@contextmanager
def server(port, receiver):
    """Bind first. Publish access only for the lifetime of this server."""
    with _Server(port, receiver) as srv:
        root = _directory()
        with tempfile.TemporaryDirectory(dir=root) as directory:
            keyfile = root / f"{srv.server_port}.key"
            private = Path(directory) / "session"
            private.write_text(srv.key, encoding="ascii")
            private.chmod(0o600)
            private.replace(keyfile)
            worker = threading.Thread(target=srv.serve_forever, args=(0.1,), daemon=True)
            try:
                worker.start()
                yield srv
            finally:
                srv.closed.set()
                keyfile.unlink(missing_ok=True)
                if worker.ident is not None:
                    srv.shutdown()
                    worker.join()


class Handler(BaseHTTPRequestHandler):
    server: _Server

    def log_message(self, *args):
        pass

    def _json(self, data, code=200):
        body = json.dumps(data, allow_nan=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorize(self):
        srv = self.server
        if (self.headers.get_all("Host") != [srv.host]
                or self.headers.get_all("Origin", []) not in ([], ["http://" + srv.host])):
            self._json({"error": "Invalid origin."}, 403)
            return False
        bearer = self.headers.get("Authorization", "")
        authenticated = secrets.compare_digest(bearer.encode(), f"Bearer {srv.key}".encode())
        if srv.closed.is_set() or srv.receiver.stop_flag or not authenticated:
            self._json({"error": "KAT Walk session unavailable."}, 401)
            return False
        return True

    def do_GET(self):
        if not self._authorize():
            return
        if self.path == "/state":
            receiver = self.server.receiver
            with self.server.edit_lock:
                state = {**receiver.latest, **receiver.settings_state(), "version": __version__}
            self._json(state)
        elif self.path.split("?", 1)[0] in ("/set", "/recenter", "/save", "/revert"):
            self._json({"error": "Use POST."}, 405)
        else:
            self._json({"error": "Unknown resource."}, 404)

    def do_POST(self):
        if not self._authorize():
            return
        if self.path not in ("/set", "/recenter", "/save", "/revert"):
            self._json({"error": "Unknown resource."}, 404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 65536 or self.headers.get_content_type() != "application/json":
                raise ValueError
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError
            receiver = self.server.receiver
            target = data.pop("edit_target", None)
            if self.path == "/set" and not data:
                raise ValueError
            values = {k: tuning.validate(k, v) for k, v in data.items()}
            with self.server.edit_lock:
                if self.server.closed.is_set() or receiver.stop_flag:
                    raise ValueError
                if self.path == "/recenter":
                    if (values or receiver.output == "none" or not receiver.latest.get("connected")
                            or (target is not None and target != receiver.edit_target)):
                        raise ValueError
                    receiver._recenter_req = True
                    response = {"ok": True}
                elif self.path in ("/save", "/revert"):
                    if values or not target:
                        raise ValueError
                    receiver.finish_edit(self.path[1:], target)
                    response = {"ok": True, **receiver.settings_state()}
                else:
                    if target is None and not receiver.game_connected:
                        target = receiver.edit_target
                    receiver.edit_settings(values, target)
                    response = {"ok": True, **receiver.settings_state()}
        except (ValueError, TypeError, OverflowError):
            self._json({"error": "Invalid request. Check the settings and try again."}, 400)
            return
        except OSError:
            self._json({"error": "Could not save changes. Check file permissions."}, 500)
            return
        self._json(response)

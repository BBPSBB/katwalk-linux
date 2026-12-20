"""Persist locomotion params + named profiles to ~/.config/katwalk/config.json.

The active named profile is shared. Optional "games" entries override its
multiplier and sprint binding by OpenXR name. "personal" and "correction"
apply to all profiles and games.
Legacy {"params": {...}} is migrated to a single "default" profile.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import stat
import tempfile
from dataclasses import asdict, replace
from pathlib import Path

from .core.calibration import MAX_CORRECTION
from .core.locomotion import Params
from .tuning import validate, valid_sprint_button

CONFIG_DIR = (
    Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "katwalk"
)
CONFIG_FILE = CONFIG_DIR / "config.json"
DEFAULT = "default"
GAME_FIELDS = frozenset(("speed_multiplier", "sprint_button", "sprint_enabled"))
_PERSONAL_FIELDS = Params.__dataclass_fields__.keys() - GAME_FIELDS
_notice = ""


def recovery_notice() -> str:
    return _notice


def _defaults() -> dict:
    return {"active": DEFAULT, "profiles": {DEFAULT: _game_values(Params())}, "personal": {}}


def _game_values(params: Params) -> dict:
    return {key: getattr(params, key) for key in sorted(GAME_FIELDS)}


def _params_from(d: dict) -> Params:
    if not isinstance(d, dict):
        raise ValueError("Invalid walking profile.")
    p = Params()
    valid_sprint = True
    for k, v in d.items():
        if k == "sprint_button":
            # Only a missing binding inherits left click. A bad one must not press it.
            p.sprint_button = int(v) if valid_sprint_button(v) else 0
        elif k in ("sprint_enabled", "sprint_cadence", "sprint_threshold"):
            try:
                if type(v) not in (int, float):
                    raise ValueError
                setattr(p, k, validate(k, v))
            except ValueError:
                valid_sprint = False
        elif k in Params.__dataclass_fields__:
            try:
                value = float(v)
            except (OverflowError, TypeError, ValueError):
                raise ValueError(f"Invalid value in profile for {k}.") from None
            if not math.isfinite(value):
                raise ValueError(f"Invalid value in profile for {k}.")
            setattr(p, k, value)
    if not valid_sprint or not p.sprint_button:
        p.sprint_enabled = 0
    return p


def _decode(raw: bytes) -> dict:
    data = json.loads(raw)
    if not isinstance(data, dict) or not ("profiles" in data or "params" in data):
        raise ValueError("Missing walking profiles.")
    store = data
    if "profiles" not in store:
        store.update(active=DEFAULT, profiles={DEFAULT: store.pop("params")})
    store.setdefault("active", DEFAULT)
    profiles = store["profiles"]
    if not isinstance(profiles, dict) or not profiles or not isinstance(store["active"], str):
        raise ValueError("Invalid profile list.")
    games = store.get("games", {})
    if not isinstance(games, dict):
        raise ValueError("Invalid game settings.")
    for values in (*profiles.values(), *games.values()):
        _params_from(values)
    if store["active"] not in store["profiles"]:
        store["active"] = next(iter(store["profiles"]))
    # Older files included a separate calibration snapshot in every entry.
    # Resolve the shared one before any profile selection changes the active name.
    if "personal" not in store:
        active = profiles[store["active"]]
        store["personal"] = {k: v for k, v in active.items() if k in _PERSONAL_FIELDS}
    _params_from(store["personal"])
    return store


def _replace(target: Path, data: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
        path = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.close()
            path.replace(target)
        finally:
            path.unlink(missing_ok=True)


def _backup_path(target: Path) -> Path:
    # Symlinked profiles can live beside unrelated user-maintained backups.
    directory = CONFIG_FILE.parent / "profile-backups"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError(f"Unsafe profile backup directory at {directory}")
    digest = hashlib.sha256(os.fsencode(target)).hexdigest()
    backup = directory / f"{digest}.json"
    try:
        info = backup.lstat()
    except FileNotFoundError:
        return backup
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_nlink != 1 or info.st_mode & 0o077):
        raise PermissionError(f"Unsafe profile backup at {backup}")
    return backup


def _load_store(*, editing=False) -> dict:
    global _notice
    try:
        target = CONFIG_FILE.resolve()
        try:
            raw = target.read_bytes()
        except FileNotFoundError:
            return _defaults()
        try:
            return _decode(raw)
        except ValueError:
            backup = _backup_path(target)
            try:
                store = _decode(backup.read_bytes())
                source = "the last good backup"
            except FileNotFoundError:
                store = _defaults()
                source = "default settings"
            # Keep the original bytes intact even when the file is truncated or not UTF-8.
            with tempfile.NamedTemporaryFile(dir=target.parent, prefix=target.name + ".damaged-",
                                             delete=False) as damaged:
                damaged.write(raw)
            _replace(target, json.dumps(store, indent=2, allow_nan=False).encode())
            _notice = f"Loaded {source}. The damaged profiles are saved in {damaged.name}."
            return store
    except (OSError, ValueError, RuntimeError) as exc:
        _notice = f"Cannot recover profiles at {CONFIG_FILE}. Check the file and permissions."
        if editing:
            raise OSError(_notice) from exc
        return _defaults()


def _save_store(store: dict, *, strict=False) -> None:
    try:
        # A symlinked profile store may be on another filesystem.
        target = CONFIG_FILE.resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        data = json.dumps(store, indent=2, allow_nan=False).encode()
        try:
            previous = target.read_bytes()
        except FileNotFoundError:
            previous = data
        _decode(previous)
        _replace(_backup_path(target), previous)
        _replace(target, data)
    except OSError:
        if strict:
            raise


def _effective(store, entry):
    personal = {k: v for k, v in store["personal"].items() if k in _PERSONAL_FIELDS}
    return _params_from({**personal, **_game_values(_params_from(entry))})


def _shared(store):
    return _effective(store, store["profiles"][store["active"]])


def load_params() -> Params:
    return _shared(_load_store())


def read_profile(name: str) -> Params | None:
    """Preview a named preset without changing the active profile."""
    store = _load_store()
    if name in store["profiles"]:
        return _effective(store, store["profiles"][name])
    return None


def list_games() -> list[str]:
    return sorted(_load_store().get("games", {}))


def _game(store, name):
    if name and name in store.get("games", {}):
        return _effective(store, store["games"][name]), True
    shared = _shared(store)
    return (replace(shared, sprint_enabled=0) if name else shared), False


def load_game(name: str) -> tuple[Params, bool]:
    """Looking up a title never changes the active manual profile."""
    return _game(_load_store(), name)


def use_shared_settings(name: str) -> Params:
    store = _load_store(editing=True)
    if name in store.get("games", {}):
        del store["games"][name]
        _save_store(store, strict=True)
    return replace(_shared(store), sprint_enabled=0)


def _save_local(store, params, game_name="", profile_name=""):
    if game_name:
        target = store.setdefault("games", {}).setdefault(game_name, {})
    else:
        target = store["profiles"][profile_name or store["active"]]
    # Only compact the entry being intentionally saved. Keep extension keys.
    for key in _PERSONAL_FIELDS:
        target.pop(key, None)
    target.update(_game_values(params))


def save_edits(profile_name: str, game_name: str, local: dict, personal: dict) -> None:
    """Commit only changed fields from one edit target in a single replacement."""
    if not local.keys() <= GAME_FIELDS or not personal.keys() <= _PERSONAL_FIELDS:
        raise ValueError("Invalid setting for this profile.")
    if not (local or personal):
        return
    store = _load_store(editing=True)
    if profile_name != store["active"]:
        raise ValueError("The active profile changed. Try again.")
    if local:
        base, _ = _game(store, game_name)
        params = replace(base, **{k: validate(k, v) for k, v in local.items()})
        _save_local(store, params, game_name)
    store["personal"].update({k: validate(k, v) for k, v in personal.items()})
    _save_store(store, strict=True)


def _save_shared(store, params):
    store["personal"].update({k: v for k, v in asdict(params).items() if k in _PERSONAL_FIELDS})
    _save_local(store, params)


def save_params(params: Params, *, strict=False, game_name="", profile_name="") -> None:
    """Save shared settings, or only local fields for a specific game or preset."""
    store = _load_store(editing=True)
    if game_name and profile_name:
        raise ValueError("Choose one save destination.")
    if profile_name and profile_name not in store["profiles"]:
        raise ValueError("Profile unavailable.")
    if game_name or profile_name:
        _save_local(store, params, game_name, profile_name)
    else:
        _save_shared(store, params)
    _save_store(store, strict=strict)


def _correction(enabled, left_deg, right_deg):
    if type(enabled) is not bool or not all(
        type(angle) in (float, int) and -MAX_CORRECTION <= angle <= MAX_CORRECTION
        for angle in (left_deg, right_deg)
    ):
        raise ValueError("Invalid shoe correction.")
    return enabled, float(left_deg), float(right_deg)


def load_correction() -> tuple[bool, float, float]:
    value = _load_store().get("correction")
    if isinstance(value, dict):
        try:
            return _correction(value.get("enabled"), value.get("left_deg"), value.get("right_deg"))
        except ValueError:
            pass
    return False, 0.0, 0.0


def save_calibration(params: Params, enabled: bool, left_deg: float, right_deg: float) -> None:
    """Commit a room draft in one replacement, preserving game overrides."""
    enabled, left, right = _correction(enabled, left_deg, right_deg)
    store = _load_store(editing=True)
    _save_shared(store, params)
    store["correction"] = {"enabled": enabled, "left_deg": left, "right_deg": right}
    _save_store(store, strict=True)


def list_profiles():
    store = _load_store()
    return store["active"], sorted(store["profiles"].keys())


def save_profile(name: str, params: Params, *, strict=False) -> None:
    store = _load_store(editing=True)
    store["profiles"].setdefault(name, {})
    _save_local(store, replace(params, sprint_enabled=0), profile_name=name)
    store["active"] = name
    _save_store(store, strict=strict)


def load_profile(name: str, *, strict=False):
    store = _load_store(editing=True)
    if name in store["profiles"]:
        store["active"] = name
        _save_store(store, strict=strict)
        return _shared(store)
    return None


def delete_profile(name: str, *, strict=False) -> bool:
    if name == DEFAULT:
        return False
    store = _load_store(editing=True)
    if name in store["profiles"] and len(store["profiles"]) > 1:
        del store["profiles"][name]
        if store["active"] not in store["profiles"]:
            store["active"] = next(iter(store["profiles"]))
        _save_store(store, strict=strict)
        return True
    return False

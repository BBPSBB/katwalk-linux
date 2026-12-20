"""Descriptor-based access to the fixed-size OpenXR shared files."""

import mmap
import os
import stat
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def shared_directory(directory: Path, *, create=False):
    if create:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        info = os.fstat(fd)
        parent = os.stat("..", dir_fd=fd)
        private_root = parent.st_uid == os.getuid() and not parent.st_mode & 0o077
        if info.st_uid != os.getuid() or (not private_root and info.st_mode & 0o022):
            raise PermissionError(f"Unsafe owner or permissions on {directory}")
        # Older installs can have 0755 folders or group-writable files inside a
        # private runtime directory. No other user can reach the latter.
        yield fd, private_root or not info.st_mode & 0o077
    finally:
        os.close(fd)


def check_file(info, private: bool, path: Path):
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_nlink != 1 or (not private and info.st_mode & 0o022)):
        raise PermissionError(f"Unsafe shared file at {path}")


class SharedMap(mmap.mmap):
    """Track replacement or removal of a live mapping without reopening it."""

    def current(self):
        try:
            info = self.path.lstat()
        except OSError:
            return False
        return (info.st_dev, info.st_ino, info.st_size) == self.identity


def open_shared(path, size: int, *, write=False) -> SharedMap:
    """Map a verified file. Only a new, exclusively created file may be resized."""
    path = Path(path)
    with shared_directory(path.parent, create=write) as (directory, private):
        flags = os.O_NOFOLLOW | os.O_NONBLOCK | (os.O_RDWR if write else os.O_RDONLY)
        created = False
        try:
            fd = os.open(path.name, flags, dir_fd=directory)
        except FileNotFoundError:
            if not write:
                raise
            fd = os.open(path.name, flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
            created = True
        try:
            info = os.fstat(fd)
            check_file(info, private, path)
            if created:
                os.ftruncate(fd, size)
            elif info.st_size != size:
                raise OSError(f"Unexpected shared file size at {path}")
            access = mmap.ACCESS_WRITE if write else mmap.ACCESS_READ
            try:
                region = SharedMap(fd, size, access=access)
            except ValueError as exc:
                raise OSError(f"Could not map {path}") from exc
            region.path = path
            region.identity = info.st_dev, info.st_ino, size
            return region
        finally:
            os.close(fd)


def consume_recenter(path: Path) -> bool:
    """Consume only a marker belonging to this user in the shared directory."""
    try:
        with shared_directory(path.parent) as (directory, private):
            info = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
            check_file(info, private, path)
            os.unlink(path.name, dir_fd=directory)
            return True
    except OSError:
        return False

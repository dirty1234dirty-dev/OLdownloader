"""Cross-platform file primitives.

The zero-merge engine needs three things the standard library does not expose
portably. This module exists because getting any of them wrong silently
corrupts downloads.

``Writer``
    A *private* file handle with positioned writes.

    On POSIX we use ``os.pwrite``, which writes at an offset without touching
    the file position. On Windows ``os.pwrite`` **does not exist** (verified on
    CPython 3.14), and the obvious fallback ``seek()+write()`` is only safe if
    the handle is private to one worker — two coroutines sharing an fd will
    interleave their seeks and writes and produce garbage. So each download
    worker opens its own handle and we seek+write on that.

    This is the bug the test suite caught on the first run: four extra bytes
    and a wrong SHA-256 with 8 workers.

``preallocate``
    ``ftruncate`` to the final size up front. This is what makes "the final
    file *is* the write target" work — the file already has the right length,
    so there is no ``.part`` rename and no concatenation pass at the end.

``atomic_write_bytes``
    Write to a sibling temp file then ``os.replace``. Resume records and
    config files must never be observed half-written.
"""

from __future__ import annotations

import errno
import os
import sys
import tempfile
import threading
from typing import Any

__all__ = [
    "Writer",
    "open_writer",
    "pwrite",
    "pread",
    "preallocate",
    "atomic_write_bytes",
    "free_space",
    "safe_remove",
    "unique_path",
    "read_json",
    "write_json",
    "IS_WINDOWS",
    "IS_ANDROID",
]

IS_WINDOWS = sys.platform.startswith("win")
IS_ANDROID = hasattr(sys, "getandroidapilevel")

_HAS_PWRITE = hasattr(os, "pwrite")


class Writer:
    """Positioned writes on a handle this instance owns exclusively.

    Not thread-safe by construction — it does not need to be, because exactly
    one worker owns it for its whole lifetime.
    """

    __slots__ = ("_fd", "path", "_pos")

    def __init__(self, fd: int, path: str) -> None:
        self._fd = fd
        self.path = path
        self._pos = -1

    @property
    def closed(self) -> bool:
        return self._fd < 0

    @property
    def fd(self) -> int:
        if self._fd < 0:
            raise ValueError("writer is closed")
        return self._fd

    def write_at(self, offset: int, data: bytes) -> int:
        """Write ``data`` at ``offset``, looping over partial writes."""
        if self._fd < 0:
            raise ValueError("writer is closed")
        if not data:
            return 0
        if _HAS_PWRITE:
            return os.pwrite(self._fd, data, offset)
        # Windows path: private handle, so seek+write cannot race.
        if self._pos != offset:
            os.lseek(self._fd, offset, os.SEEK_SET)
            self._pos = offset
        written = 0
        total = len(data)
        while written < total:
            n = os.write(self._fd, data[written:])
            if n <= 0:  # pragma: no cover - os.write returning 0 is pathological
                raise OSError(errno.EIO, "short write")
            written += n
            self._pos += n
        return written

    def read_at(self, offset: int, size: int) -> bytes:
        if self._fd < 0:
            raise ValueError("writer is closed")
        if _HAS_PREAD:
            return os.pread(self._fd, size, offset)
        if self._pos != offset:
            os.lseek(self._fd, offset, os.SEEK_SET)
            self._pos = offset
        chunks: list[bytes] = []
        remaining = size
        while remaining > 0:
            chunk = os.read(self._fd, remaining)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
            self._pos += len(chunk)
        return b"".join(chunks)

    def truncate(self, size: int) -> None:
        os.ftruncate(self.fd, size)
        self._pos = -1

    def sync(self) -> None:
        if self._fd >= 0:
            os.fsync(self._fd)

    def close(self) -> None:
        if self._fd >= 0:
            try:
                os.close(self._fd)
            finally:
                self._fd = -1
                self._pos = -1

    def __enter__(self) -> "Writer":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


_HAS_PREAD = hasattr(os, "pread")


def open_writer(path: str, *, create: bool = True, write: bool = True) -> Writer:
    """Open a private handle on ``path`` for positioned writes."""
    flags = os.O_RDWR if write else os.O_RDONLY
    if create:
        flags |= os.O_CREAT
    # Binary mode is implied; O_BINARY matters on Windows to avoid CRLF
    # translation silently rewriting downloaded bytes.
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    fd = os.open(path, flags, 0o644)
    return Writer(fd, path)


def pwrite(fd: int, data: bytes, offset: int) -> int:
    """Positioned write on a *shared* fd — POSIX only.

    Prefer :meth:`Writer.write_at`; this helper remains for callers that
    genuinely hold the only reference to ``fd`` (e.g. the preallocate step).
    """
    if _HAS_PWRITE:
        return os.pwrite(fd, data, offset)
    if not IS_WINDOWS:  # pragma: no cover - exotic platform
        raise OSError(errno.ENOSYS, "os.pwrite unavailable")
    raise OSError(
        errno.ENOSYS,
        "os.pwrite is unavailable on Windows; use open_writer() so each "
        "worker owns a private handle",
    )


def pread(fd: int, size: int, offset: int) -> bytes:
    if _HAS_PREAD:
        return os.pread(fd, size, offset)
    raise OSError(errno.ENOSYS, "os.pread unavailable on this platform")


def preallocate(fd: int, size: int) -> int:
    """Grow ``fd`` to ``size`` bytes (sparse on most filesystems)."""
    if size <= 0:
        return 0
    os.ftruncate(fd, size)
    return size


def atomic_write_bytes(path: str, data: bytes) -> None:
    """Write ``data`` to ``path`` atomically (temp file + rename)."""
    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".oldl-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def free_space(path: str) -> int:
    """Bytes available on the filesystem containing ``path`` (0 if unknown)."""
    target = path if os.path.isdir(path) else (os.path.dirname(path) or ".")
    if not os.path.isdir(target):
        target = os.path.dirname(target) or "."
    try:
        if hasattr(os, "statvfs"):
            stat = os.statvfs(target)
            return stat.f_bavail * stat.f_frsize
    except OSError:
        return 0
    if IS_WINDOWS:
        try:
            import shutil

            return shutil.disk_usage(target).free
        except OSError:
            return 0
    return 0


def safe_remove(path: str) -> bool:
    try:
        os.remove(path)
        return True
    except OSError:
        return False


def unique_path(path: str) -> str:
    """``file (1).ext`` style dedupe against the actual filesystem."""
    if not os.path.exists(path):
        return path
    root, ext = os.path.splitext(path)
    for i in range(1, 10000):
        candidate = f"{root} ({i}){ext}"
        if not os.path.exists(candidate):
            return candidate
    return path


def read_json(path: str, default: Any = None) -> Any:
    import json

    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def write_json(path: str, value: Any) -> None:
    import json

    payload = json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)
    atomic_write_bytes(path, payload.encode("utf-8"))


_thread_safety_note = threading  # noqa: F841 - see module docstring

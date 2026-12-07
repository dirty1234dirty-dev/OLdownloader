"""``TaskStore`` — persistence for tasks.

Format: ``tasks.jsonl`` (one JSON object per line), which is what
Ghost-Downloader-3 uses. Advantages over a single JSON blob:

* a crash mid-write can never destroy more than one record;
* appending is cheap;
* the file stays diffable / greppable.

Writes are debounced (200 ms) and flushed atomically via
``atomic_write_bytes`` so a power cut cannot leave a truncated file.
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Iterable, Iterator

from ..model.task import Task
from ..signal import Signal

__all__ = ["TaskStore"]


class TaskStore:
    """Load and save the task list.

    Owns nothing but bytes on disk: the queue and the service hold the live
    objects and call :meth:`save` (debounced) after every mutation.
    """

    taskPersisted = Signal()

    def __init__(self, path: str | os.PathLike[str], *, debounce: float = 0.2) -> None:
        self.path = str(path)
        self.debounce = debounce
        self._lock = threading.RLock()
        self._dirty = False
        self._timer: threading.Timer | None = None
        self._last_save = 0.0

    # -- loading ------------------------------------------------------------ #

    def load(self) -> list[Task]:
        """Read every record, skipping lines that fail to parse.

        One corrupt line (e.g. a hand-edited file) must not cost the user
        every other task.
        """
        tasks: list[Task] = []
        if not os.path.exists(self.path):
            return tasks
        seen: set[str] = set()
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        data = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(data, dict):
                        continue
                    try:
                        task = Task.from_dict(data)
                    except Exception:  # noqa: BLE001 - keep the rest of the file
                        continue
                    if task.task_id in seen:
                        continue  # last-write-wins duplicates from a crash
                    seen.add(task.task_id)
                    tasks.append(task)
        except OSError:
            return tasks
        return tasks

    def iter_lines(self) -> Iterator[str]:
        if not os.path.exists(self.path):
            return
        with open(self.path, "r", encoding="utf-8") as fh:
            yield from fh

    # -- saving ------------------------------------------------------------- #

    def save(self, tasks: Iterable[Task], *, immediate: bool = False) -> None:
        with self._lock:
            self._pending = list(tasks)
            self._dirty = True
            if immediate:
                self._flush()
                return
            if self._timer is not None:
                return
            delay = 0.0 if self.debounce <= 0 else self.debounce
            timer = threading.Timer(delay, self._on_timer)
            timer.daemon = True
            self._timer = timer
            timer.start()

    _pending: list[Task] = []

    def _on_timer(self) -> None:
        with self._lock:
            self._timer = None
            if self._dirty:
                self._flush()

    def _flush(self) -> None:
        with self._lock:
            self._dirty = False
            tasks = list(self._pending)
            self._last_save = time.time()
        payload = "".join(
            json.dumps(task.to_dict(), ensure_ascii=False, separators=(",", ":")) + "\n"
            for task in tasks
        )
        try:
            # Write to a temp file in the same directory, then rename. This is
            # atomic on both POSIX and NTFS.
            tmp = f"{self.path}.tmp"
            os.makedirs(os.path.dirname(os.path.abspath(self.path)) or ".", exist_ok=True)
            with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except OSError:
            return
        self.taskPersisted.emit(len(tasks))

    def flush_now(self) -> None:
        """Force an immediate write (called on shutdown)."""
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
        if self._dirty or not os.path.exists(self.path):
            self._flush()

    def close(self) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
        self.flush_now()

    def delete(self) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
        try:
            os.remove(self.path)
        except OSError:
            pass

    # -- housekeeping ------------------------------------------------------- #

    def compact(self, tasks: Iterable[Task]) -> None:
        """Rewrite the file dropping dead tasks (called on app start)."""
        self.save(tasks, immediate=True)


def append_task(path: str, task: Task) -> None:
    """Append a single record without rewriting the file (import/IPC path)."""
    line = json.dumps(task.to_dict(), ensure_ascii=False, separators=(",", ":"))
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")
        fh.flush()


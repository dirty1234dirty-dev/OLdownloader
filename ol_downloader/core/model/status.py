"""Task state machine.

Exactly five *persisted* states, identical in meaning to Ghost-Downloader-3's
``app/models/task.py`` so that task records stay conceptually portable:

    WAITING -> RUNNING -> COMPLETED
                 |  ^
                 v  |
                PAUSED
                 |
                 v
                FAILED -> (start) -> WAITING

``Task.status`` is always **derived** from the status of its selected steps —
never assigned directly — which removes a whole class of stale-state bugs.
"""

from __future__ import annotations

from enum import IntEnum, StrEnum


class TaskStatus(IntEnum):
    """Persisted task state. Keep the order stable: it is part of the file format."""

    WAITING = 1
    RUNNING = 2
    PAUSED = 3
    COMPLETED = 4
    FAILED = 5

    @property
    def is_terminal(self) -> bool:
        return self in (TaskStatus.COMPLETED, TaskStatus.FAILED)

    @property
    def is_active(self) -> bool:
        return self in (TaskStatus.RUNNING, TaskStatus.PAUSED)


class Phase(StrEnum):
    """Display-only label. Never persisted as state.

    Exists because five states are not enough to explain *why* a task is in
    that state (Bili23-Downloader keeps a parallel ``DownloadStatus`` for the
    same reason: ``FFMPEG_QUEUED``/``MERGING``/``INVALID``).
    """

    PARSING = "parsing"
    QUEUED = "queued"
    DOWNLOADING = "downloading"
    MERGING = "merging"
    CONVERTING = "converting"
    ADDITIONAL = "additional"
    FAILED = "failed"
    # Completed on disk but the output file has since vanished.
    INVALID = "invalid"

    @classmethod
    def from_status(cls, status: TaskStatus, *, has_steps: bool = True) -> "Phase":
        if status is TaskStatus.COMPLETED:
            return cls.DOWNLOADING
        if status is TaskStatus.FAILED:
            return cls.FAILED
        if status is TaskStatus.RUNNING:
            return cls.DOWNLOADING
        if status is TaskStatus.PAUSED:
            return cls.DOWNLOADING
        return cls.QUEUED if has_steps else cls.PARSING

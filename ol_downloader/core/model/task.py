"""Domain model: ``Task``, ``TaskStep``, ``TaskFile``, ``TaskOptions``, ``TaskError``.

Design notes
------------
* ``Task.status`` is *derived* from its steps (Ghost-Downloader-3
  ``app/models/task.py::Task.updateStatus``). Persisting a status separately
  from step statuses is what produces "stuck at 99%" bugs after a crash.
* ``TaskOptions`` is a frozen snapshot taken at ``add()`` time
  (Bili23-Downloader ``TaskInfo``): changing global settings must never mutate
  a task that is already queued.
* Steps carry their own resume cursor so a crash mid-write can resume.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field, replace
from typing import Any, Optional, Sequence

from .status import Phase, TaskStatus

__all__ = [
    "TaskError",
    "TaskOptions",
    "TaskFile",
    "TaskStep",
    "Task",
]


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #

#: HTTP statuses that will never succeed on retry (bezzad/Downloader matrix +
#: Ghost-Downloader-3's permanent list). Retrying 404 forever is wasted work.
PERMANENT_HTTP_STATUSES = frozenset({400, 401, 403, 404, 405, 410, 451})

#: Statuses that are transient by definition even though they are 4xx.
#: 429 is the one that always ships a ``Retry-After``; 408/425 are "try again"
#: and 503 is the canonical "Service Unavailable".
RETRYABLE_HTTP_STATUSES = frozenset({408, 425, 429, 503})

#: Disk errors where retrying cannot help (Ghost-Downloader-3 ``sysio`` list).
FATAL_DISK_ERRNOS = frozenset({"ENOSPC", "EDQUOT", "EROFS", "EIO"})


class TaskError(Exception):
    """Single error boundary for a task.

    ``retryable`` decides whether the engine keeps retrying or fails the task.
    ``params`` carries machine-readable context for the UI (status code, url…).
    """

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = True,
        code: str = "error",
        params: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.retryable = retryable
        self.code = code
        self.params: dict[str, Any] = params or {}

    @classmethod
    def from_http_status(cls, status: int, url: str) -> "TaskError":
        return cls(
            f"HTTP {status} for {url}",
            retryable=status in RETRYABLE_HTTP_STATUSES
            or (status >= 500 and status not in PERMANENT_HTTP_STATUSES),
            code=f"http_{status}",
            params={"status": status, "url": url},
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "message": self.message,
            "retryable": self.retryable,
            "code": self.code,
            "params": dict(self.params),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TaskError":
        return cls(
            data.get("message", ""),
            retryable=bool(data.get("retryable", False)),
            code=data.get("code", "error"),
            params=dict(data.get("params") or {}),
        )


class RangeNotSupportedError(TaskError):
    """Server ignored ``Range`` and replied 200. Engine degrades to one stream."""

    def __init__(self, url: str) -> None:
        super().__init__(
            f"Server does not support range requests: {url}",
            retryable=True,
            code="range_not_supported",
            params={"url": url},
        )


# --------------------------------------------------------------------------- #
# Options — frozen at add() time
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class TaskOptions:
    """Immutable per-task settings snapshot.

    Frozen so that editing Settings while 40 tasks are queued cannot change
    their headers, thread counts or destinations halfway through.
    """

    url: str
    output_folder: str
    file_name: str = ""
    headers: tuple[tuple[str, str], ...] = ()
    user_agent: str = ""
    proxy: str = ""
    referer: str = ""
    subworker_count: int = 64
    max_retries: int = 8
    timeout: float = 15.0
    verify_ssl: bool = True
    category: str = "other"
    #: Resume semantics: ``preallocate`` writes into the final file directly
    #: (zero-merge, Ghost-Downloader-3); ``parts`` uses ``.part`` files.
    strategy: str = "preallocate"
    #: Download immediately instead of queueing.
    start_immediately: bool = True
    checksum_algo: str = ""
    #: Read-buffer size per subworker attempt (0 = built-in default).
    chunk_size: int = 0
    #: ``{title}``/``{ext}``/``{id}``/``{index}``/``{date}`` template, rendered
    #: **once** here so a later Settings edit cannot rename a file on disk.
    name_template: str = "{title}.{ext}"
    #: ``rename`` | ``overwrite`` | ``ask`` — ``ask`` is resolved by the GUI
    #: before the task is queued and never reaches the engine.
    conflict_policy: str = "rename"
    #: Drop downloads into ``<folder>/<Video|Audio|...>/`` by extension.
    category_by_extension: bool = False
    #: ``os.utime`` the finished file from the response's ``Last-Modified``.
    keep_original_time: bool = False
    #: Reuse a ``.oldl`` sidecar left by an interrupted run.
    resume_enabled: bool = True
    #: Audio-only stream to mux into the finished file (YouTube-style DASH).
    #: Empty means "nothing to merge"; the engine then leaves the video alone,
    #: so a machine without ffmpeg still produces a (silent) download.
    merge_audio_url: str = ""

    def with_(self, **changes: Any) -> "TaskOptions":
        return replace(self, **changes)

    def header_dict(self) -> dict[str, str]:
        return {k: v for k, v in self.headers}

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "output_folder": self.output_folder,
            "file_name": self.file_name,
            "headers": [list(h) for h in self.headers],
            "user_agent": self.user_agent,
            "proxy": self.proxy,
            "referer": self.referer,
            "subworker_count": self.subworker_count,
            "max_retries": self.max_retries,
            "timeout": self.timeout,
            "verify_ssl": self.verify_ssl,
            "category": self.category,
            "strategy": self.strategy,
            "start_immediately": self.start_immediately,
            "checksum_algo": self.checksum_algo,
            "chunk_size": self.chunk_size,
            "name_template": self.name_template,
            "conflict_policy": self.conflict_policy,
            "category_by_extension": self.category_by_extension,
            "keep_original_time": self.keep_original_time,
            "resume_enabled": self.resume_enabled,
            "merge_audio_url": self.merge_audio_url,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TaskOptions":
        return cls(
            url=data.get("url", ""),
            output_folder=data.get("output_folder", ""),
            file_name=data.get("file_name", ""),
            headers=tuple(tuple(h) for h in data.get("headers") or ()),
            user_agent=data.get("user_agent", ""),
            proxy=data.get("proxy", ""),
            referer=data.get("referer", ""),
            subworker_count=int(data.get("subworker_count", 64)),
            max_retries=int(data.get("max_retries", 8)),
            timeout=float(data.get("timeout", 15.0)),
            verify_ssl=bool(data.get("verify_ssl", True)),
            category=data.get("category", "other"),
            strategy=data.get("strategy", "preallocate"),
            start_immediately=bool(data.get("start_immediately", True)),
            checksum_algo=data.get("checksum_algo", ""),
            chunk_size=int(data.get("chunk_size", 0) or 0),
            name_template=str(data.get("name_template", "{title}.{ext}")),
            conflict_policy=str(data.get("conflict_policy", "rename")),
            category_by_extension=bool(data.get("category_by_extension", False)),
            keep_original_time=bool(data.get("keep_original_time", False)),
            resume_enabled=bool(data.get("resume_enabled", True)),
            merge_audio_url=str(data.get("merge_audio_url", "")),
        )


# --------------------------------------------------------------------------- #
# Files & steps
# --------------------------------------------------------------------------- #


@dataclass(slots=True)
class TaskFile:
    """One produced file (tasks may be multi-file: playlists, archives…)."""

    file_index: int
    path: str
    size: int = 0
    received: int = 0
    checksum: str = ""
    complete: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "file_index": self.file_index,
            "path": self.path,
            "size": self.size,
            "received": self.received,
            "checksum": self.checksum,
            "complete": self.complete,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TaskFile":
        return cls(
            file_index=int(data.get("file_index", 0)),
            path=data.get("path", ""),
            size=int(data.get("size", 0)),
            received=int(data.get("received", 0)),
            checksum=data.get("checksum", ""),
            complete=bool(data.get("complete", False)),
        )


class TaskStep:
    """Base class for one unit of work inside a task.

    A step is *pokable*: it exposes ``progress``/``received``/``speed`` for the
    UI and implements ``run()``/``pause()``/``cancel()`` for the engine.

    ``canPause`` is a class attribute so the queue knows whether a step may be
    interrupted cheaply (an FFmpeg merge cannot be paused, an HTTP range can).
    """

    canPause: bool = True

    def __init__(self, *, step_id: str = "", step_index: int = 0, file_index: int = 0) -> None:
        self.step_id = step_id or uuid.uuid4().hex[:12]
        self.step_index = step_index
        self.file_index = file_index
        self.status: TaskStatus = TaskStatus.WAITING
        self.progress: float = 0.0
        self.received: int = 0
        self.speed: float = 0.0
        self.error: Optional[TaskError] = None
        self.phase: Phase = Phase.QUEUED

    # -- lifecycle ---------------------------------------------------------- #

    async def run(self) -> None:  # pragma: no cover - overridden
        raise NotImplementedError

    def cancel(self) -> None:
        """Request cancellation. Must be safe to call from any thread."""

    # -- derivation --------------------------------------------------------- #

    def set_status(self, status: TaskStatus) -> None:
        """Normalise side effects, exactly like ``TaskStep.setStatus`` in gd3."""
        self.status = status
        if status is TaskStatus.COMPLETED:
            self.progress = 100.0
            self.speed = 0.0
            self.error = None
        elif status is TaskStatus.FAILED:
            self.speed = 0.0
        elif status in (TaskStatus.PAUSED, TaskStatus.WAITING):
            self.speed = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": f"{type(self).__module__}.{type(self).__qualname__}",
            "step_id": self.step_id,
            "step_index": self.step_index,
            "file_index": self.file_index,
            "status": int(self.status),
            "progress": self.progress,
            "received": self.received,
            "error": self.error.to_dict() if self.error else None,
            "phase": str(self.phase),
        }


# --------------------------------------------------------------------------- #
# Task
# --------------------------------------------------------------------------- #


@dataclass(slots=True)
class _TaskCore:
    """Plain data half of a Task (keeps ``Task`` itself readable)."""

    task_id: str
    name: str
    options: TaskOptions
    created_at: float = field(default_factory=time.time)
    completed_at: float = 0.0
    files: list[TaskFile] = field(default_factory=list)
    steps: list[TaskStep] = field(default_factory=list)
    # Steps excluded from status derivation (e.g. a paused-then-hidden step).
    selected_steps: list[str] = field(default_factory=list)
    should_seed: bool = False
    invalid: bool = False


#: Concrete task classes, keyed by their dotted path. Populated automatically
#: by :meth:`Task.__init_subclass__`, following Ghost-Downloader-3's
#: ``__init_subclass__`` registry for polymorphic ``tasks.jsonl`` records.
_TASK_REGISTRY: dict[str, type["Task"]] = {}


class Task:
    """A download job.

    Public surface is intentionally tiny — the service layer is the only thing
    allowed to transition status (gd3's closed verb table).

    Subclasses (``HttpTask``, ``M3U8Task``) register themselves so that
    :meth:`from_dict` can rebuild the *concrete* type. Without that, loading a
    saved task silently demotes it to the base class, which has no
    ``prepare()``/``run()`` — the task then looks resumable but cannot run.
    """

    __slots__ = ("_core", "_phase", "_last_error")

    #: True only while a task is running a post-download step (the ffmpeg
    #: merge) whose completion the step list cannot express. While set,
    #: :meth:`update_status` reports RUNNING instead of COMPLETED, so a store
    #: save (``to_dict`` calls ``update_status``) cannot announce the task
    #: finished before the post-step has actually finished.
    _post_processing: bool = False

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        _TASK_REGISTRY[f"{cls.__module__}.{cls.__qualname__}"] = cls
        _TASK_REGISTRY.setdefault(cls.__qualname__, cls)

    def __init__(self, name: str, options: TaskOptions, *, task_id: str = "") -> None:
        self._core = _TaskCore(
            task_id=task_id or uuid.uuid4().hex,
            name=name,
            options=options,
        )
        self._phase: Phase = Phase.PARSING
        self._last_error: Optional[TaskError] = None

    # -- identity ----------------------------------------------------------- #

    @property
    def task_id(self) -> str:
        return self._core.task_id

    @property
    def name(self) -> str:
        return self._core.name

    @name.setter
    def name(self, value: str) -> None:
        self._core.name = value

    @property
    def options(self) -> TaskOptions:
        return self._core.options

    @property
    def created_at(self) -> float:
        return self._core.created_at

    @property
    def completed_at(self) -> float:
        return self._core.completed_at

    @property
    def files(self) -> list[TaskFile]:
        return self._core.files

    @property
    def steps(self) -> list[TaskStep]:
        return self._core.steps

    @property
    def invalid(self) -> bool:
        return self._core.invalid

    @invalid.setter
    def invalid(self, value: bool) -> None:
        self._core.invalid = value

    # -- steps -------------------------------------------------------------- #

    @property
    def selected(self) -> list[TaskStep]:
        """Steps that participate in status derivation (gd3 "selected steps")."""
        chosen = self._core.selected_steps
        if not chosen:
            return self._core.steps
        wanted = set(chosen)
        return [s for s in self._core.steps if s.step_id in wanted]

    def add_step(self, step: TaskStep) -> TaskStep:
        step.step_index = len(self._core.steps)
        self._core.steps.append(step)
        self.update_status()
        return step

    def clear_steps(self) -> None:
        self._core.steps.clear()
        self._core.selected_steps.clear()

    # -- derived status ----------------------------------------------------- #

    def update_status(self) -> TaskStatus:
        """Recompute task status from its selected steps.

        Rule (gd3 ``Task.updateStatus``), in order:
        any FAILED -> FAILED; all COMPLETED -> COMPLETED;
        any RUNNING -> RUNNING; all PAUSED -> PAUSED; else WAITING.
        """
        if self._core.invalid:
            self._phase = Phase.INVALID
            return TaskStatus.COMPLETED

        if self._post_processing:
            # A finished step list plus a running post-step is still RUNNING.
            self._phase = Phase.DOWNLOADING
            return TaskStatus.RUNNING

        selected = self.selected
        if not selected:
            self._phase = Phase.PARSING
            return TaskStatus.WAITING

        statuses = [s.status for s in selected]

        if any(s is TaskStatus.FAILED for s in statuses):
            result = TaskStatus.FAILED
            self._phase = Phase.FAILED
        elif all(s is TaskStatus.COMPLETED for s in statuses):
            result = TaskStatus.COMPLETED
            self._phase = Phase.DOWNLOADING
        elif any(s is TaskStatus.RUNNING for s in statuses):
            result = TaskStatus.RUNNING
            self._phase = Phase.DOWNLOADING
        elif all(s is TaskStatus.PAUSED for s in statuses):
            result = TaskStatus.PAUSED
            self._phase = Phase.DOWNLOADING
        else:
            result = TaskStatus.WAITING
            self._phase = Phase.QUEUED

        if result is TaskStatus.COMPLETED and not self._core.completed_at:
            self._core.completed_at = time.time()
            # Back-fill the size from what we actually wrote.
            total = sum(s.received for s in selected)
            if total:
                for f in self._core.files:
                    if not f.size:
                        f.size = total
                        break
        return result

    @property
    def status(self) -> TaskStatus:
        return self.update_status()

    @property
    def phase(self) -> Phase:
        self.update_status()
        if self._last_error and self.status is TaskStatus.FAILED:
            return Phase.FAILED
        return self._phase

    # -- aggregates --------------------------------------------------------- #

    @property
    def file_size(self) -> int:
        """Total expected bytes, falling back to what we know from probing."""
        declared = sum(f.size for f in self._core.files)
        if declared:
            return declared
        total = 0
        for step in self.selected:
            size = getattr(step, "total", 0)
            if size:
                total += int(size)
        return total

    @property
    def received(self) -> int:
        declared = sum(f.received for f in self._core.files)
        if declared:
            return declared
        return sum(s.received for s in self.selected)

    @property
    def progress(self) -> float:
        total = self.file_size
        if total <= 0:
            done = [s.progress for s in self.selected]
            return (sum(done) / len(done)) if done else 0.0
        return min(100.0, self.received * 100.0 / total)

    @property
    def speed(self) -> float:
        return sum(s.speed for s in self.selected)

    @property
    def error(self) -> Optional[TaskError]:
        if self._last_error:
            return self._last_error
        for step in self.selected:
            if step.error is not None:
                return step.error
        return None

    @error.setter
    def error(self, value: Optional[TaskError]) -> None:
        self._last_error = value

    @property
    def can_pause(self) -> bool:
        running = [s for s in self.selected if s.status is TaskStatus.RUNNING]
        return bool(running) and all(s.canPause for s in running)

    # -- reset -------------------------------------------------------------- #

    def reset(self) -> None:
        """Prepare for a full redownload (gd3 ``Task.reset``)."""
        for step in self._core.steps:
            step.set_status(TaskStatus.WAITING)
            step.progress = 0.0
            step.received = 0
            step.error = None
        for f in self._core.files:
            f.received = 0
            f.complete = False
            f.checksum = ""
        self._core.completed_at = 0.0
        self._core.invalid = False
        self._last_error = None
        self._phase = Phase.QUEUED

    def mark_running(self) -> None:
        """WAITING -> RUNNING, reviving previously FAILED steps (gd3 fan-out)."""
        for step in self._core.steps:
            if step.status is TaskStatus.FAILED:
                step.set_status(TaskStatus.WAITING)
                step.error = None
            if step.status is TaskStatus.WAITING:
                step.set_status(TaskStatus.RUNNING)
        self.update_status()

    # -- serialization ------------------------------------------------------ #

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": f"{type(self).__module__}.{type(self).__qualname__}",
            "task_id": self._core.task_id,
            "name": self._core.name,
            "options": self._core.options.to_dict(),
            "created_at": self._core.created_at,
            "completed_at": self._core.completed_at,
            "files": [f.to_dict() for f in self._core.files],
            "steps": [s.to_dict() for s in self._core.steps],
            "selected_steps": list(self._core.selected_steps),
            "should_seed": self._core.should_seed,
            "invalid": self._core.invalid,
            "status": int(self.update_status()),
            **self._extra_state(),
        }

    def _extra_state(self) -> dict[str, Any]:
        """Subclass payload merged into the record (see ``_post_load_hook``)."""
        return {}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Task":
        # Rebuild the CONCRETE subclass when the record names one. Called as
        # ``Task.from_dict`` (the common case) this dispatch is what keeps a
        # persisted HttpTask runnable; ``cls`` stays authoritative when a
        # subclass deliberately calls ``Sub.from_dict`` on its own record.
        if cls is Task:
            concrete = _resolve_task_type(data.get("type", ""))
            if concrete is not None and concrete is not Task:
                return concrete.from_dict(data)

        options = TaskOptions.from_dict(data.get("options") or {})
        task = cls(data.get("name", ""), options, task_id=data.get("task_id", ""))
        task._core.created_at = float(data.get("created_at", time.time()))
        task._core.completed_at = float(data.get("completed_at", 0.0))
        task._core.files = [TaskFile.from_dict(f) for f in data.get("files") or []]
        task._core.selected_steps = list(data.get("selected_steps") or [])
        task._core.should_seed = bool(data.get("should_seed", False))
        task._core.invalid = bool(data.get("invalid", False))

        # Steps are polymorphic; the concrete classes register themselves.
        from .serialization import step_from_dict

        for raw in data.get("steps") or []:
            task._core.steps.append(step_from_dict(raw))
        task._post_load_hook(data)
        task.update_status()
        return task

    def _post_load_hook(self, data: dict[str, Any]) -> None:
        """Extension point for subclasses that persist extra fields.

        Base implementation is a no-op; ``HttpTask`` restores ``output_path``
        so that ``delete --remove-files`` works in a fresh process instead of
        silently deleting nothing.
        """

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Task {self.name!r} {self.status.name} {self.progress:.1f}%>"


def _resolve_task_type(dotted: str) -> type[Task] | None:
    """Look up a task class from its ``module.Class`` record key.

    Falls back to importing the module, then to the bare class name, so a
    record stays readable after a package refactor. Unknown types resolve to
    ``None`` and the caller keeps the base class rather than raising — one
    unloadable record must not make the whole task list unreadable.
    """
    if not dotted:
        return None
    cls = _TASK_REGISTRY.get(dotted)
    if cls is not None:
        return cls
    cls = _TASK_REGISTRY.get(dotted.rsplit(".", 1)[-1])
    if cls is not None:
        return cls
    if "." not in dotted:
        return None
    module, _, qualname = dotted.rpartition(".")
    try:
        import importlib

        obj: Any = importlib.import_module(module)
        for part in qualname.split("."):
            obj = getattr(obj, part)
    except Exception:  # noqa: BLE001 - a missing pack must not kill loading
        return None
    if isinstance(obj, type) and issubclass(obj, Task):
        _TASK_REGISTRY[dotted] = obj
        return obj
    return None


def derive_status(steps: Sequence[TaskStep]) -> TaskStatus:
    """Free function form of the derivation rule (handy in tests)."""
    if not steps:
        return TaskStatus.WAITING
    statuses = [s.status for s in steps]
    if any(s is TaskStatus.FAILED for s in statuses):
        return TaskStatus.FAILED
    if all(s is TaskStatus.COMPLETED for s in statuses):
        return TaskStatus.COMPLETED
    if any(s is TaskStatus.RUNNING for s in statuses):
        return TaskStatus.RUNNING
    if all(s is TaskStatus.PAUSED for s in statuses):
        return TaskStatus.PAUSED
    return TaskStatus.WAITING

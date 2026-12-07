"""Polymorphic dataclass <-> dict conversion.

Ghost-Downloader-3 stores every record in ``tasks.jsonl`` with a
``"type": "module.Class"`` key and dispatches through a registry built with
``__init_subclass__``. We use the same trick for ``TaskStep`` subclasses so
adding a new protocol never changes the persistence code.
"""

from __future__ import annotations

from typing import Any, Callable, TypeVar

from .task import Task, TaskStep

__all__ = ["register_step", "step_from_dict", "to_dict", "from_dict"]

_STEP_REGISTRY: dict[str, type[TaskStep]] = {}
T = TypeVar("T", bound=type)


def register_step(cls: T) -> T:
    """Class decorator: make ``cls`` deserializable from its dotted path."""
    key = f"{cls.__module__}.{cls.__qualname__}"
    _STEP_REGISTRY[key] = cls
    # Also index by bare name so records survive package refactors.
    _STEP_REGISTRY.setdefault(cls.__qualname__, cls)
    return cls


def step_from_dict(data: dict[str, Any]) -> TaskStep:
    """Rebuild a step, falling back to a placeholder for unknown types.

    A record written by a newer version must not make the whole task file
    unreadable — we keep an inert ``UnknownStep`` instead.
    """
    raw_type = data.get("type", "")
    cls = _STEP_REGISTRY.get(raw_type) or _STEP_REGISTRY.get(raw_type.rsplit(".", 1)[-1])
    if cls is None:
        cls = _load_by_import(raw_type) or UnknownStep
    step = cls.__new__(cls)
    # Every step understands the base fields; subclasses fill the rest in
    # their own ``_from_dict`` hook.
    step.step_id = data.get("step_id", "")
    step.step_index = int(data.get("step_index", 0))
    step.file_index = int(data.get("file_index", 0))
    from .status import TaskStatus

    step.status = TaskStatus(int(data.get("status", TaskStatus.WAITING)))
    step.progress = float(data.get("progress", 0.0))
    step.received = int(data.get("received", 0))
    step.speed = 0.0
    step.error = None
    err = data.get("error")
    if err:
        from .task import TaskError

        step.error = TaskError.from_dict(err)
    from .status import Phase

    step.phase = Phase(data.get("phase", "queued"))
    if hasattr(cls, "_from_dict"):
        cls._from_dict(step, data)  # type: ignore[attr-defined]
    return step


def _load_by_import(dotted: str) -> type[TaskStep] | None:
    if "." not in dotted:
        return None
    module, _, qualname = dotted.rpartition(".")
    try:
        import importlib

        mod = importlib.import_module(module)
        obj: Any = mod
        for part in qualname.split("."):
            obj = getattr(obj, part)
    except Exception:
        return None
    return obj if isinstance(obj, type) and issubclass(obj, TaskStep) else None


class UnknownStep(TaskStep):
    """Placeholder preserving a record written by an incompatible version."""

    canPause = False

    async def run(self) -> None:
        from .task import TaskError

        self.set_status(self.status.FAILED)
        self.error = TaskError("Unsupported step type", retryable=False, code="unknown_step")


def to_dict(obj: Any) -> dict[str, Any]:
    if hasattr(obj, "to_dict"):
        return obj.to_dict()
    raise TypeError(f"{type(obj).__name__} has no to_dict()")


def from_dict(data: dict[str, Any]) -> Any:
    raw_type = data.get("type", "")
    if raw_type.endswith(".Task") or raw_type == "Task":
        return Task.from_dict(data)
    return step_from_dict(data)


def register_task_types() -> None:
    """Idempotent hook used by ``Task.from_dict`` import cycles."""
    _STEP_REGISTRY.setdefault(f"{Task.__module__}.{Task.__qualname__}", Task)  # type: ignore[arg-type]


_ = Callable  # keep the import meaningful for type checkers

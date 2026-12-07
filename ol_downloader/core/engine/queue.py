"""``TaskQueue`` — the scheduling half of the engine.

Split out of ``TaskService`` so the concurrency policy is testable without a
file store or a UI.

Policy (all three come from the references):

* At most ``max_task_num`` tasks run at once; the rest wait (gd3 ``_pump``).
* When ``max_task_num`` *shrinks*, running tasks beyond the new limit are
  demoted back to WAITING rather than killed (gd3 ``_rebalance``).
* Dispatch is fair FIFO, but a task whose steps are already COMPLETED is
  skipped so a resume loop cannot spin.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Iterable

from ..model.status import TaskStatus
from ..model.task import Task
from ..signal import Signal

__all__ = ["TaskQueue"]


class TaskQueue:
    """FIFO waiting list + running map, independent of I/O."""

    taskStarted = Signal()   # (task)
    taskQueued = Signal()    # (task)
    queueChanged = Signal()  # ()

    def __init__(self, *, max_task_num: int = 3) -> None:
        self._lock = threading.RLock()
        self._max = max(1, int(max_task_num))
        self._waiting: list[str] = []                      # task ids, FIFO
        self._running: "OrderedDict[str, str]" = OrderedDict()  # taskId -> workId
        self._tasks: dict[str, Task] = {}

    # -- configuration ------------------------------------------------------ #

    @property
    def max_task_num(self) -> int:
        return self._max

    @max_task_num.setter
    def max_task_num(self, value: int) -> None:
        with self._lock:
            self._max = max(1, int(value))
        self.rebalance()

    # -- registration ------------------------------------------------------- #

    def add(self, task: Task) -> bool:
        """Register a task and place it in the waiting list."""
        with self._lock:
            if task.task_id in self._tasks:
                return False
            self._tasks[task.task_id] = task
            if task.task_id not in self._running:
                self._waiting.append(task.task_id)
        self.queueChanged.emit()
        return True

    def remove(self, task_id: str) -> Task | None:
        with self._lock:
            self._waiting = [t for t in self._waiting if t != task_id]
            self._running.pop(task_id, None)
            task = self._tasks.pop(task_id, None)
        self.queueChanged.emit()
        return task

    def get(self, task_id: str) -> Task | None:
        with self._lock:
            return self._tasks.get(task_id)

    def all(self) -> list[Task]:
        with self._lock:
            return list(self._tasks.values())

    # -- inspection --------------------------------------------------------- #

    @property
    def running_count(self) -> int:
        with self._lock:
            return len(self._running)

    @property
    def waiting_count(self) -> int:
        with self._lock:
            return len(self._waiting)

    def is_running(self, task_id: str) -> bool:
        with self._lock:
            return task_id in self._running

    def running_ids(self) -> list[str]:
        with self._lock:
            return list(self._running)

    # -- scheduling --------------------------------------------------------- #

    def pump(self) -> list[Task]:
        """Return tasks that should be started right now.

        The caller is responsible for actually running them — this class
        performs no I/O, which keeps it trivially unit-testable.
        """
        to_start: list[Task] = []
        with self._lock:
            while len(self._running) < self._max and self._waiting:
                task_id = self._waiting.pop(0)
                task = self._tasks.get(task_id)
                if task is None:
                    continue
                status = task.status
                # Already finished or failed: do not spin on it.
                if status is TaskStatus.COMPLETED:
                    continue
                if status is TaskStatus.FAILED and task.error and not task.error.retryable:
                    continue
                self._running[task_id] = ""
                to_start.append(task)
        for task in to_start:
            self.taskStarted.emit(task)
        if to_start:
            self.queueChanged.emit()
        return to_start

    def rebalance(self) -> list[Task]:
        """Demote surplus RUNNING tasks back to WAITING (gd3 ``_rebalance``)."""
        demoted: list[Task] = []
        with self._lock:
            while len(self._running) > self._max:
                task_id, _work_id = self._running.popitem()
                task = self._tasks.get(task_id)
                if task is not None:
                    self._waiting.append(task_id)
                    demoted.append(task)
        if demoted:
            self.queueChanged.emit()
        return demoted

    def finish(self, task_id: str, *, requeue: bool = False) -> None:
        """Mark a dispatched task as no longer running."""
        with self._lock:
            if self._running.pop(task_id, None) is None:
                return
            if requeue and task_id not in self._waiting:
                self._waiting.append(task_id)
        self.queueChanged.emit()

    def pause(self, task_id: str) -> bool:
        with self._lock:
            if task_id in self._running:
                del self._running[task_id]
            if task_id in self._waiting:
                self._waiting.remove(task_id)
        self.queueChanged.emit()
        return True

    def resume(self, task_id: str) -> bool:
        with self._lock:
            if task_id not in self._tasks:
                return False
            if task_id in self._running or task_id in self._waiting:
                return True
            self._waiting.append(task_id)
        self.queueChanged.emit()
        return True

    def clear(self) -> None:
        with self._lock:
            self._waiting.clear()
            self._running.clear()
            self._tasks.clear()
        self.queueChanged.emit()

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "total": len(self._tasks),
                "running": len(self._running),
                "waiting": len(self._waiting),
                "max": self._max,
            }

    def __len__(self) -> int:
        with self._lock:
            return len(self._tasks)

    def __iter__(self) -> Iterable[Task]:  # type: ignore[override]
        return iter(self.all())

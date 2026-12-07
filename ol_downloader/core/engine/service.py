"""``TaskService`` — the only public verb surface of the engine.

Ghost-Downloader-3 concentrates every mutation behind ``TaskService``
(``add/start/pause/delete/redownload/edit/...``) and keeps the queue outside
the model. We do the same, because "who is allowed to change task state" is
the question a downloader answers badly most often.

Threading contract (gd3 ADR 0012):

* The engine's loop thread owns all task state.
* Public methods may be called from any thread; they marshal work onto the
  loop via :class:`LoopRunner`.
* Signals are emitted on the *host* thread through ``runner.post`` so a Qt
  slot can touch widgets directly.
"""

from __future__ import annotations

import os
import time
import traceback
from typing import Any, Callable, Iterable, Optional

from ..model.task import Task
from ..signal import Signal
from ...platform import turbo
from .queue import TaskQueue
from .runner import LoopRunner
from .speed import SpeedMeter, global_meter
from .store import TaskStore

__all__ = ["TaskService"]


class TaskService:
    """Add / start / pause / delete / redownload / edit tasks."""

    # -- signals (Qt-free, gd3 naming: {noun}{PastParticiple}) -------------- #
    taskAdded = Signal()       # (task)
    taskStarted = Signal()     # (task)
    taskPaused = Signal()      # (task)
    taskCompleted = Signal()   # (task)
    taskFailed = Signal()      # (task, error)
    taskRemoved = Signal()     # (taskId)
    taskProgressed = Signal()  # (task)
    tasksChanged = Signal()    # ()

    def __init__(
        self,
        store: TaskStore,
        *,
        runner: LoopRunner | None = None,
        meter: SpeedMeter | None = None,
        max_task_num: int = 3,
        guard: Callable[[Any], tuple[bool, str]] | None = None,
    ) -> None:
        self.store = store
        self.runner = runner or LoopRunner()
        self.meter = meter or global_meter
        self.queue = TaskQueue(max_task_num=max_task_num)
        self.queue.taskStarted.connect(self._dispatch)
        self._work: dict[str, Any] = {}       # taskId -> future
        self._closing = False
        self._progress_timer: Any = None
        self._drafts: dict[str, Any] = {}
        #: Optional admission check (return ``(ok, message)``). Wired to the
        #: card-key license so every add path — GUI, CLI and the browser
        #: bridge — is gated in one place instead of three.
        self._guard = guard

    # -- lifecycle ---------------------------------------------------------- #

    def startup(self) -> None:
        """Bring the engine online: loop thread, speed meter, restore tasks.

        (Named ``startup`` rather than ``start`` because ``start(task_id)`` is
        the task verb — Python has no overloads.)
        """
        self.runner.start()
        self.meter.start()
        self.load()

    def load(self) -> None:
        """Restore persisted tasks. RUNNING becomes WAITING on boot (gd3)."""
        tasks = self.store.load()
        for task in tasks:
            if task.status.name == "RUNNING":
                for step in task.steps:
                    if step.status.name == "RUNNING":
                        step.set_status(step.status.WAITING)  # type: ignore[attr-defined]
                task.update_status()
            self.queue.add(task)
        if tasks:
            self.store.compact(self.queue.all())
            self._emit(self.tasksChanged)
        self._pump()

    def close(self) -> None:
        """Persist everything and stop cleanly (called on app exit)."""
        self._closing = True
        for task_id in list(self._work):
            self.runner.cancel(task_id)
        try:
            self.store.save(self.queue.all(), immediate=True)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        self.meter.stop()
        self.runner.stop()

    # -- queries ------------------------------------------------------------ #

    def tasks(self) -> list[Task]:
        return self.queue.all()

    def get(self, task_id: str) -> Optional[Any]:
        return self.queue.get(task_id)

    def find(self, predicate: Callable[[Any], bool]) -> list[Any]:
        return [t for t in self.queue.all() if predicate(t)]

    def stats(self) -> dict[str, int]:
        return self.queue.stats()

    # -- verbs -------------------------------------------------------------- #

    def add(self, task: Any) -> Any:
        """Register a task and (optionally) schedule it immediately."""
        if self._guard is not None:
            ok, message = self._guard(task)
            if not ok:
                from ..model.task import TaskError

                raise TaskError(message or "尚未啟用", retryable=False, code="license")
        if task.options.start_immediately:
            task.mark_running()
            self.queue.add(task)
        else:
            from ..model.status import TaskStatus

            for step in task.steps:
                step.set_status(TaskStatus.WAITING)
            task.update_status()
            self.queue.add(task)
        self._persist()
        self._emit(self.taskAdded, task)
        self._emit(self.tasksChanged)
        self._pump()
        return task

    def add_many(self, tasks: Iterable[Any]) -> list[Any]:
        return [self.add(t) for t in tasks]

    def start(self, task_id: str) -> None:  # noqa: F811 - verb overload is intentional
        task = self.queue.get(task_id)
        if task is None:
            return
        from ..model.status import TaskStatus

        if task.status is TaskStatus.FAILED or task.invalid:
            task.reset()
        task.mark_running()
        self.queue.resume(task_id)
        self._persist()
        self._emit(self.tasksChanged)
        self._pump()

    def pause(self, task_id: str) -> None:
        task = self.queue.get(task_id)
        if task is None:
            return
        from ..model.status import TaskStatus

        self.queue.pause(task_id)
        future = self._work.pop(task_id, None)
        if future is not None:
            future.cancel()
        for step in task.steps:
            if step.status is TaskStatus.RUNNING:
                step.set_status(TaskStatus.PAUSED)
                step.cancel()
            elif step.status is TaskStatus.WAITING:
                step.set_status(TaskStatus.PAUSED)
        task.update_status()
        # Give in-flight pwrite calls a moment to land before closing the fd.
        self.runner.post(self._finalize_pause, task_id)
        self._persist()
        self._emit(self.taskPaused, task)
        self._emit(self.tasksChanged)

    def _finalize_pause(self, task_id: str) -> None:
        task = self.queue.get(task_id)
        if task is None:
            return
        closer = getattr(task, "close", None)
        if callable(closer):
            closer()

    def resume(self, task_id: str) -> None:
        self.start(task_id)

    def delete(self, task_id: str, *, remove_files: bool = False) -> None:
        task = self.queue.remove(task_id)
        if task is None:
            return
        future = self._work.pop(task_id, None)
        if future is not None:
            future.cancel()
        closer = getattr(task, "close", None)
        if callable(closer):
            closer()
        if remove_files:
            self._delete_outputs(task)
        self._persist()
        self._emit(self.taskRemoved, task_id)
        self._emit(self.tasksChanged)
        self._pump()

    def redownload(self, task_id: str) -> None:
        task = self.queue.get(task_id)
        if task is None:
            return
        future = self._work.pop(task_id, None)
        if future is not None:
            future.cancel()
        closer = getattr(task, "close", None)
        if callable(closer):
            closer()
        self._delete_outputs(task, keep_record=True)
        task.reset()
        self.queue.resume(task_id)
        self._persist()
        self._emit(self.tasksChanged)
        self._pump()

    def clear_completed(self) -> int:
        from ..model.status import TaskStatus

        done = [t for t in self.queue.all() if t.status is TaskStatus.COMPLETED]
        for task in done:
            self.queue.remove(task.task_id)
        if done:
            self._persist()
            self._emit(self.tasksChanged)
        return len(done)

    def set_max_concurrent(self, value: int) -> None:
        self.queue.max_task_num = value
        self._persist()
        self._emit(self.tasksChanged)

    # -- internals ---------------------------------------------------------- #

    def _pump(self) -> None:
        """Ask the queue for runnable tasks.

        ``queue.pump()`` emits ``taskStarted``, which is wired to
        ``_dispatch`` — so this method only needs to trigger the pump.
        """
        if self._closing:
            return
        self.queue.pump()

    def _dispatch(self, task: Any) -> None:
        if self._closing or task.task_id in self._work:
            return
        if task.status.name not in ("WAITING", "RUNNING"):
            return
        try:
            task.mark_running()
        except Exception:  # noqa: BLE001
            traceback.print_exc()

        def _on_done(result: Any, exc: BaseException | None) -> None:
            self._work.pop(task.task_id, None)
            if self._closing:
                return
            if exc is not None and not isinstance(exc, __import__("asyncio").CancelledError):
                from ..model.task import TaskError

                if isinstance(exc, TaskError):
                    task.error = exc
                else:
                    task.error = TaskError(str(exc), retryable=False, code="unhandled")
                for step in task.steps:
                    if step.status.name == "RUNNING":
                        from ..model.status import TaskStatus

                        step.set_status(TaskStatus.FAILED)
                task.update_status()
                self.queue.finish(task.task_id, requeue=False)
                self._persist()
                self._emit(self.taskFailed, task, task.error)
                self._emit(self.tasksChanged)
                return
            task.update_status()
            from ..model.status import TaskStatus

            if task.status is TaskStatus.COMPLETED:
                self.queue.finish(task.task_id)
                self._persist()
                self._emit(self.taskCompleted, task)
            elif task.status is TaskStatus.PAUSED:
                self.queue.finish(task.task_id)
                self._persist()
            else:
                # Failed but retryable / interrupted: let the queue re-run it.
                self.queue.finish(task.task_id, requeue=True)
                self._persist()
                self._emit(self.tasksChanged)
            self._pump()

        future = self.runner.submit(self._run_task(task), key=task.task_id, on_done=_on_done)
        self._work[task.task_id] = future
        self._emit(self.taskStarted, task)
        self._emit(self.tasksChanged)

    async def _run_task(self, task: Any) -> None:
        turbo.begin()          # 下載期間：提高優先序、關閉 EcoQoS、1ms 計時器
        turbo.boost_thread()   # 事件迴圈執行緒（asyncio 的 socket I/O 跑在這裡）
        try:
            prepare = getattr(task, "prepare", None)
            if callable(prepare) and not task.steps:
                await prepare(meter=self.meter)
            await task.run()
        finally:
            turbo.end()

    def _delete_outputs(self, task: Any, *, keep_record: bool = False) -> None:
        paths: list[str] = []
        for f in task.files:
            if f.path:
                paths.append(f.path)
        output = getattr(task, "output_path", "")
        if output:
            paths.append(output)
        if not keep_record:
            paths.extend(p + ".oldl" for p in list(paths))
        for path in dict.fromkeys(paths):
            try:
                if os.path.isdir(path):
                    continue
                os.remove(path)
            except OSError:
                pass
        if not keep_record:
            record = getattr(task, "_record_path", "")
            if record:
                try:
                    os.remove(record)
                except OSError:
                    pass

    def _persist(self) -> None:
        try:
            self.store.save(self.queue.all())
        except Exception:  # noqa: BLE001
            traceback.print_exc()

    def _emit(self, signal: Any, *args: Any) -> None:
        if self.runner.running:
            self.runner.post(lambda: signal.emit(*args))
        else:
            signal.emit(*args)

    # -- progress reporting ------------------------------------------------- #

    def emit_progress(self) -> None:
        """Push a progress tick for every running task (driven by the UI timer)."""
        for task in self.queue.all():
            if task.status.name in ("RUNNING", "PAUSED"):
                self._emit(self.taskProgressed, task)


_ = (time, SpeedMeter)  # referenced for type-checkers / future use

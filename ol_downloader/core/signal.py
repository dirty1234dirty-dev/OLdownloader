"""Minimal, Qt-free signal implementation.

Ghost-Downloader-3 ships ``app/signal.py``: a descriptor-based signal that
keeps weak references to bound methods so a long-lived service never keeps a
dead widget alive. We mirror that design because the core must run without Qt
(the Android build and the CLI both use it).

Usage::

    class TaskService:
        taskAdded = Signal()

    svc = TaskService()
    svc.taskAdded.connect(lambda task: ...)
    svc.taskAdded.emit(task)
"""

from __future__ import annotations

import inspect
import threading
import weakref
from typing import Any, Callable

__all__ = ["Signal"]

Slot = Callable[..., None]


class _BoundSignal:
    """One signal instance per (owner, name) — created lazily by the descriptor."""

    def __init__(self, name: str) -> None:
        self.name = name
        self._slots: list[Any] = []  # weakref.WeakMethod | ref to a plain callable
        self._lock = threading.RLock()

    # -- connection --------------------------------------------------------- #

    def connect(self, slot: Slot, *, weak: bool | None = None) -> Slot:
        """Attach ``slot``.

        Ownership follows Qt's rules, which is what callers expect:

        * **bound methods** are held weakly, so connecting a widget method to
          a long-lived service does not keep a destroyed widget alive (this is
          the leak ``WeakMethod`` exists to prevent);
        * **plain functions, lambdas and partials** are held strongly, because
          nothing else references a callback written inline — a weak ref there
          would let it be collected before it ever fires, and the failure is
          silent.

        Pass ``weak=True`` to force a weak reference to a function you keep
        alive yourself.
        """
        with self._lock:
            if weak is None:
                weak = inspect.ismethod(slot)
            if weak:
                if inspect.ismethod(slot):
                    ref: Any = weakref.WeakMethod(slot, self._on_dead)
                else:
                    try:
                        ref = weakref.ref(slot, self._on_dead)
                    except TypeError:
                        ref = slot
            else:
                ref = slot
            if ref not in self._slots:
                self._slots.append(ref)
        return slot

    def disconnect(self, slot: Slot | None = None) -> None:
        with self._lock:
            if slot is None:
                self._slots.clear()
                return
            self._slots = [s for s in self._slots if self._resolve(s) is not slot]

    def __contains__(self, slot: object) -> bool:
        with self._lock:
            return any(self._resolve(s) is slot for s in self._slots)

    def _on_dead(self, _ref: Any) -> None:
        """Weakref callback: drop the corpse.

        Runs in whatever thread dropped the last reference, so only touch the
        list under the lock. Strongly-held slots (plain functions) must be
        filtered through :meth:`_resolve` — calling them directly would invoke
        the user's callback with no arguments.
        """
        with self._lock:
            self._slots = [s for s in self._slots if self._resolve(s) is not None]

    def _resolve(self, ref: Any) -> Slot | None:
        if isinstance(ref, (weakref.WeakMethod, weakref.ReferenceType)):
            return ref()
        return ref  # strong reference (functions, lambdas, partials)

    # -- emission ----------------------------------------------------------- #

    def emit(self, *args: Any, **kwargs: Any) -> None:
        with self._lock:
            targets = [t for t in (self._resolve(r) for r in self._slots) if t is not None]
        for target in targets:
            try:
                target(*args, **kwargs)
            except Exception:  # noqa: BLE001 - a bad slot must not kill the emitter
                import traceback

                traceback.print_exc()

    __call__ = emit

    @property
    def connections(self) -> int:
        with self._lock:
            return sum(1 for r in self._slots if self._resolve(r) is not None)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Signal {self.name} slots={self.connections}>"


class Signal:
    """Descriptor. Declare as a class attribute; instances get their own copy."""

    def __init__(self, name: str = "") -> None:
        self._name = name

    def __set_name__(self, owner: type, name: str) -> None:
        self._name = name

    def __get__(self, instance: Any, owner: type | None = None) -> _BoundSignal:
        if instance is None:
            return _BoundSignal(self._name)  # type: ignore[return-value]
        storage = instance.__dict__.setdefault("_signal_store", {})
        key = self._name
        if key not in storage:
            storage[key] = _BoundSignal(f"{type(instance).__name__}.{key}")
        return storage[key]

    def __set__(self, instance: Any, value: Any) -> None:  # pragma: no cover
        raise AttributeError("Signal attributes are read-only")

"""UI-free download core.

Import rules (mirrors Ghost-Downloader-3's constitution):

* ``core`` may only depend on the standard library plus ``aiohttp``.
* ``core`` must never import Qt, tkinter or any view module.
* Services own private state and talk to the outside world through signals.
"""

from .model.status import Phase, TaskStatus
from .model.task import Task, TaskError, TaskOptions, TaskStep

__all__ = [
    "TaskStatus",
    "Phase",
    "Task",
    "TaskStep",
    "TaskOptions",
    "TaskError",
]

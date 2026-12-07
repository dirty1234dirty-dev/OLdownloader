"""Per-task cards (the gd3 ``view/cards`` layer).

Cards are the only place that knows how to *render* one ``Task``; the pages
own the list and the filtering, the service owns the state.
"""

from __future__ import annotations

from .task_card import TaskCard

__all__ = ["TaskCard"]

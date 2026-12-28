"""A partial task failure remains visible while independent work continues."""

from contextvars import ContextVar
from dataclasses import dataclass


@dataclass
class TaskRun:
    failed: bool = False


# The mutable result is inherited by wait_for's child, without sharing state
# with other concurrently running periodic tasks.
current_run: ContextVar[TaskRun | None] = ContextVar("periodic_task_run", default=None)


def note_failure() -> None:
    if (run := current_run.get()) is not None:
        run.failed = True

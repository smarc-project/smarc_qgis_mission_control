from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from ..compat import StrEnum
from .missionplan import MissionPlan
from .schema import Column, SchemaMixin
from .tasks import CustomTask, Task


class TaskSignal(StrEnum):
    """The WARA-PS signals a signal-task can carry to one executing task."""
    PAUSE = "$pause"
    CONTINUE = "$continue"
    # Ends the task as finished. A leaf of a mission counts as finished, and its mission carries on as if it had.
    ENOUGH = "$enough"
    # Ends the task as failed. A leaf of a mission fails its whole mission with it.
    ABORT = "$abort"

# The operator's word for each signal: its menu entry starts with it, its refusal names it.
SIGNAL_WORDS = {
    TaskSignal.PAUSE: "Pause",
    TaskSignal.CONTINUE: "Continue",
    TaskSignal.ENOUGH: "Enough",
    TaskSignal.ABORT: "Abort",
}

# The officer's status of a task held by $pause; only such a task takes $continue.
PAUSED_STATUS = "paused"
# The officer's statuses of a task it is stopping. It stays in tasks-executing until its
# server answers the cancel, and a signal then would undo the stop ($pause) or repeat it.
STOPPING_STATUSES = ("aborted", "enough")

@dataclass
class WaraPsAvailableTask:
    name: str
    # The signals this task's server takes, as tasks-available lists them.
    signals: list[TaskSignal]

@dataclass
class WaraPsExecutingTask(SchemaMixin):
    description: Annotated[str, Column('Description')]
    type: Annotated[str, Column('Type')]
    status: Annotated[str, Column('Status')]

    uuid: UUID


def signalsFor(
    task: WaraPsExecutingTask,
    available: list[WaraPsAvailableTask],
) -> list[TaskSignal]:
    """The signals tasks-available lists for the executing task's name; none if it is not listed."""
    for row in available:
        if row.name == task.type:
            return row.signals
    return []


def actionServerName(task: Task) -> str:
    """The name the officer looks a task's action server up by.

    A custom-task runs the action named in its params; the officer resolves that
    name before it checks whether the server is busy.
    """
    if isinstance(task, CustomTask):
        return task.action_name
    return task.type


def tasksBlockingPlan(
    plan: MissionPlan,
    executing: list[WaraPsExecutingTask],
) -> list[WaraPsExecutingTask]:
    """The executing tasks whose action server the plan also needs.

    The officer refuses a start-tst while any of these runs
    ("task already executing on ...").
    """
    needed = {actionServerName(task) for task in plan.leaves()}
    return [task for task in executing if task.type in needed]

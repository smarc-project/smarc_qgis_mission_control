"""Opening a mission that is already open replaces its document with a fresh one."""

import json
from pathlib import Path

from src.domain.missionplan import GroupKind, MissionPlan
from src.domain.tasks import MovePathTask
from src.mission.MissionContext import MissionContext


def test_reloading_the_active_mission_forwards_the_new_documents_signals(
    qgis_app,
    tmp_path: Path,
) -> None:
    plan = MissionPlan(
        name=GroupKind.SEQ.value,
        description="survey",
        tasks=[MovePathTask(description="go out")],
    )
    path = tmp_path / "mission.json"
    path.write_text(json.dumps(plan.toJson()))
    context = MissionContext()
    context.loadMissionFromFile(path)
    context.changeActiveMission(plan.uuid)
    replaced = context.activeDocument()

    # The same file again, as the dock does when it is opened twice: same plan uuid.
    context.loadMissionFromFile(path)
    context.changeActiveMission(plan.uuid)
    reloaded = context.activeDocument()
    assert reloaded is not replaced

    editModes: list[bool] = []
    context.editModeChanged.connect(editModes.append)
    reloaded.editModeChanged.emit(True)
    replaced.editModeChanged.emit(True)
    assert editModes == [True]
    context.cleanup()

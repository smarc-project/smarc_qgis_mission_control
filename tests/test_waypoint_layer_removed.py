"""A loaded mission outlives its layers: Project > New or Open, or a removed layer (#36)."""

import json
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

import pytest
from qgis.core import QgsApplication, QgsProject
from qgis.PyQt import sip

from src.domain.missionplan import GroupKind, MissionPlan
from src.domain.tasks import MoveToTask
from src.domain.waypoints import GeoPoint
from src.mission.MissionContext import MissionContext


def _openMission(tmp_path: Path) -> tuple[MissionContext, MissionPlan]:
    plan = MissionPlan(
        name=GroupKind.SEQ.value,
        description="out and back",
        tasks=[
            MoveToTask(description="out", uuid=uuid4(), waypoint=GeoPoint(latitude=58.25, longitude=11.45)),
            MoveToTask(description="back", uuid=uuid4(), waypoint=GeoPoint(latitude=58.26, longitude=11.46)),
        ],
    )
    path = tmp_path / "mission.json"
    path.write_text(json.dumps(plan.toJson()))
    context = MissionContext()
    context.loadMissionFromFile(path)
    context.changeActiveMission(plan.uuid)
    # The document's plan is the one read back from the file, not `plan`.
    return context, context.activeDocument().plan


def _clearProject(context: MissionContext) -> None:
    # What Project > New and Project > Open do to every layer first.
    QgsProject.instance().clear()


def _removeWaypointLayer(context: MissionContext) -> None:
    layer = context.activeDocument().layerBridge.waypointLayer
    QgsProject.instance().removeMapLayer(layer.id())


@pytest.mark.parametrize("dropLayers", [_clearProject, _removeWaypointLayer])
def test_the_mission_comes_back_on_the_map_by_itself(
    qgis_app: QgsApplication,
    tmp_path: Path,
    dropLayers: Callable[[MissionContext], None],
) -> None:
    context, plan = _openMission(tmp_path)
    doc = context.activeDocument()
    QgsProject.instance().setDirty(False)
    dropLayers(context)
    # The rebuild waits for the next event-loop turn, when Project > New or Open is done.
    qgis_app.processEvents()

    # Read the field: the waypointLayer property would rebuild it itself.
    layer = doc.layerBridge._waypointLayer
    assert not sip.isdeleted(layer)
    assert QgsProject.instance().mapLayer(layer.id()) is layer
    assert layer.featureCount() == 2
    assert doc.layerBridge.tracks._layer.featureCount() == 1
    # Our layers are not the user's work: no save prompt for them.
    assert not QgsProject.instance().isDirty()

    context.cleanup()


@pytest.mark.parametrize("dropLayers", [_clearProject, _removeWaypointLayer])
def test_the_mission_is_drawn_again_when_its_layers_are_gone(
    qgis_app: QgsApplication,
    tmp_path: Path,
    dropLayers: Callable[[MissionContext], None],
) -> None:
    context, plan = _openMission(tmp_path)
    doc = context.activeDocument()
    dropLayers(context)
    qgis_app.processEvents()

    context.onTaskSelectionChanged([plan.tasks[0].uuid])
    context.changeActiveMission(plan.uuid)
    assert not doc.isModified()

    layer = doc.layerBridge.waypointLayer
    assert QgsProject.instance().mapLayer(layer.id()) is layer
    assert layer.featureCount() == 2
    assert doc.layerBridge.tracks._layer.featureCount() == 1

    doc.startEditing()
    task = plan.tasks[1]
    doc.deleteTask(task)
    assert layer.featureCount() == 1
    assert doc.layerBridge.tracks._layer.featureCount() == 0
    assert doc.isModified()
    doc.stopEditing(commit=False)
    assert plan.tasks[1] is task
    assert layer.featureCount() == 2

    context.cleanup()


def test_the_mission_leaves_edit_mode_when_its_layer_is_deleted(qgis_app: QgsApplication, tmp_path: Path) -> None:
    # Edit mode and its undo steps go with the layer. The new one is not editing either.
    context, _ = _openMission(tmp_path)
    doc = context.activeDocument()
    doc.startEditing()
    editModes = []
    doc.editModeChanged.connect(editModes.append)
    _clearProject(context)

    assert editModes == [False]
    assert not doc.layerBridge.waypointLayer.isEditable()

    context.cleanup()


def test_cleanup_after_the_layers_are_gone_does_not_draw_them_again(
    qgis_app: QgsApplication,
    tmp_path: Path,
) -> None:
    context, plan = _openMission(tmp_path)
    bridge = context.activeDocument().layerBridge
    _clearProject(context)

    context.cleanup()
    # Nor does the rebuild QGIS queued when it deleted them.
    qgis_app.processEvents()

    # Missions other tests left open do come back; this one was closed.
    assert sip.isdeleted(bridge._waypointLayer)
    assert QgsProject.instance().layerTreeRoot().findGroup(str(plan.uuid)) is None

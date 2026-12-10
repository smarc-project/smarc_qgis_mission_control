"""Project > New or Open deletes a mission's layers. The mission closes (#36)."""

import json
from pathlib import Path
from uuid import uuid4

from qgis.core import QgsApplication, QgsProject

from qgis.PyQt import sip

from src.domain.missionplan import GroupKind, MissionPlan
from src.domain.tasks import MoveToTask
from src.domain.waypoints import GeoPoint
from src.mission.MissionContext import MissionContext


def _openMission(tmp_path: Path) -> tuple[MissionContext, MissionPlan, Path]:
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
    return context, context.activeDocument().plan, path


def test_a_new_project_closes_the_mission_and_keeps_the_file(qgis_app: QgsApplication, tmp_path: Path) -> None:
    context, plan, path = _openMission(tmp_path)
    doc = context.activeDocument()
    saved = path.read_text()
    doc.startEditing()
    doc.deleteTask(plan.tasks[1])

    # What Project > New and Project > Open do to every layer first.
    QgsProject.instance().clear()
    qgis_app.processEvents()

    assert context.activeDocument() is None
    assert path.read_text() == saved
    assert QgsProject.instance().layerTreeRoot().findGroup(str(plan.uuid)) is None
    assert sip.isdeleted(doc.layerBridge.waypointLayer)

    context.cleanup()


def test_closing_the_open_mission_leaves_the_other_one(qgis_app: QgsApplication, tmp_path: Path) -> None:
    context, first, _path = _openMission(tmp_path)
    second = MissionPlan(
        name=GroupKind.SEQ.value,
        description="second",
        tasks=[MoveToTask(description="there", uuid=uuid4(),
                          waypoint=GeoPoint(latitude=58.3, longitude=11.5))],
    )
    secondPath = tmp_path / "second.json"
    secondPath.write_text(json.dumps(second.toJson()))
    context.loadMissionFromFile(secondPath)
    context.changeActiveMission(second.uuid)
    openLayer = context.activeDocument().layerBridge.waypointLayer

    QgsProject.instance().removeMapLayer(openLayer.id())
    qgis_app.processEvents()

    active = context.activeDocument()
    assert active is not None
    assert active.plan.uuid == first.uuid
    assert not sip.isdeleted(active.layerBridge.waypointLayer)

    context.cleanup()


def test_removing_the_waypoint_layer_closes_the_mission(qgis_app: QgsApplication, tmp_path: Path) -> None:
    context, plan, _path = _openMission(tmp_path)
    doc = context.activeDocument()
    layer = doc.layerBridge.waypointLayer

    QgsProject.instance().removeMapLayer(layer.id())
    qgis_app.processEvents()

    assert context.activeDocument() is None
    assert QgsProject.instance().mapLayersByName("Waypoints") == []

    context.cleanup()


def test_the_mission_leaves_edit_mode_when_its_layer_is_deleted(qgis_app: QgsApplication, tmp_path: Path) -> None:
    context, _plan, _path = _openMission(tmp_path)
    doc = context.activeDocument()
    doc.startEditing()
    editModes = []
    doc.editModeChanged.connect(editModes.append)

    QgsProject.instance().clear()

    assert editModes == [False]

    context.cleanup()


def test_cleanup_after_the_layers_are_gone_does_not_draw_them_again(
    qgis_app: QgsApplication,
    tmp_path: Path,
) -> None:
    context, plan, _path = _openMission(tmp_path)
    bridge = context.activeDocument().layerBridge
    QgsProject.instance().clear()
    qgis_app.processEvents()

    context.cleanup()
    qgis_app.processEvents()

    assert sip.isdeleted(bridge.waypointLayer)
    assert QgsProject.instance().layerTreeRoot().findGroup(str(plan.uuid)) is None

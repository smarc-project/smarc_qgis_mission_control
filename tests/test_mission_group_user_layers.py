import json
from pathlib import Path
from uuid import uuid4

from qgis.core import QgsProject, QgsVectorLayer

from src.domain.missionplan import MissionPlan
from src.domain.tasks import MovePathTask
from src.domain.waypoints import GeoPoint
from src.mission.MissionContext import MissionContext
from src.mission.MissionDocument import MissionDocument


def _missionFile(tmp_path: Path) -> Path:
    task = MovePathTask(description="path", uuid=uuid4(), waypoints=[
        GeoPoint(latitude=59.3, longitude=18.07, uuid=uuid4()),
        GeoPoint(latitude=59.31, longitude=18.08, uuid=uuid4())])
    plan = MissionPlan(name="seq", description="", tasks=[task])
    path = tmp_path / "mission.json"
    path.write_text(json.dumps(plan.toJson()))
    return path


def _addUserLayerToGroupOf(doc: MissionDocument) -> QgsVectorLayer:
    # Where QGIS puts a new layer while one of the mission's layers is selected
    layer = QgsVectorLayer("point?crs=epsg:4326", "my notes", "memory")
    QgsProject.instance().addMapLayer(layer, False)
    doc.layerBridge._layerGroup.addLayer(layer)
    return layer


def _layerNamesInGroupOf(doc: MissionDocument) -> list[str]:
    return sorted(node.layer().name() for node in doc.layerBridge._layerGroup.findLayers())


def test_reloading_a_mission_keeps_the_users_layer_in_its_group(qgis_app, tmp_path: Path):
    QgsProject.instance().clear()
    context = MissionContext()
    path = _missionFile(tmp_path)
    context.loadMissionFromFile(path)
    first = next(iter(context._missionDocuments.values()))
    userLayer = _addUserLayerToGroupOf(first)
    oldWaypointLayerId = first.layerBridge.waypointLayer.id()

    context.loadMissionFromFile(path)
    second = context._missionDocuments[first.plan.uuid]

    assert QgsProject.instance().mapLayer(userLayer.id()) is userLayer
    assert QgsProject.instance().mapLayer(oldWaypointLayerId) is None
    assert _layerNamesInGroupOf(second) == ["Tracks", "Waypoints", "my notes"]
    assert second.layerBridge.waypointLayer.featureCount() == 2

    context.cleanup()
    QgsProject.instance().clear()


def test_a_saved_project_keeps_the_users_layer_when_the_mission_is_loaded_again(
        qgis_app, tmp_path: Path):
    QgsProject.instance().clear()
    context = MissionContext()
    path = _missionFile(tmp_path)
    context.loadMissionFromFile(path)
    doc = next(iter(context._missionDocuments.values()))
    _addUserLayerToGroupOf(doc)
    projectPath = tmp_path / "with-mission.qgz"
    assert QgsProject.instance().write(str(projectPath))
    # Opening the project gives back the mission's group with our saved layers in it
    context._missionDocuments.clear()
    QgsProject.instance().clear()
    assert QgsProject.instance().read(str(projectPath))

    context.loadMissionFromFile(path)
    doc = next(iter(context._missionDocuments.values()))

    assert _layerNamesInGroupOf(doc) == ["Tracks", "Waypoints", "my notes"]
    assert [layer.name() for layer in QgsProject.instance().mapLayers().values()].count(
        "Waypoints") == 1

    context.cleanup()
    QgsProject.instance().clear()


def test_closing_missions_moves_the_users_layer_out_of_their_group(qgis_app, tmp_path: Path):
    QgsProject.instance().clear()
    context = MissionContext()
    context.loadMissionFromFile(_missionFile(tmp_path))
    doc = next(iter(context._missionDocuments.values()))
    userLayer = _addUserLayerToGroupOf(doc)

    context.cleanup()

    root = QgsProject.instance().layerTreeRoot()
    assert QgsProject.instance().mapLayer(userLayer.id()) is userLayer
    assert [node.name() for node in root.children()] == ["my notes"]
    QgsProject.instance().clear()


def test_closing_a_mission_dragged_to_the_top_level_keeps_the_users_layer(
        qgis_app, tmp_path: Path):
    QgsProject.instance().clear()
    context = MissionContext()
    context.loadMissionFromFile(_missionFile(tmp_path))
    doc = next(iter(context._missionDocuments.values()))
    root = QgsProject.instance().layerTreeRoot()
    missionGroup = doc.layerBridge._layerGroup
    root.insertChildNode(0, missionGroup.clone())
    missionGroup.parent().removeChildNode(missionGroup)
    doc.layerBridge._layerGroup = root.findGroup(str(doc.plan.uuid))
    userLayer = _addUserLayerToGroupOf(doc)

    context.cleanup()

    assert QgsProject.instance().mapLayer(userLayer.id()) is userLayer
    assert "my notes" in [node.name() for node in root.children()]
    QgsProject.instance().clear()

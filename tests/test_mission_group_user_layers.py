import json
from pathlib import Path
from uuid import uuid4

from qgis.core import (
    Qgis,
    QgsLayerDefinition,
    QgsLayerTreeGroup,
    QgsLayerTreeModel,
    QgsLayerTreeNode,
    QgsLayerTreeRegistryBridge,
    QgsProject,
    QgsReadWriteContext,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QModelIndex, QPersistentModelIndex, Qt
from qgis.PyQt.QtXml import QDomDocument

from src.domain.missionplan import MissionPlan
from src.domain.tasks import MovePathTask
from src.domain.waypoints import GeoPoint
from src.mission.MissionContext import MissionContext
from src.mission.MissionDocument import MissionDocument
from src.mission.MissionLayers import findMissionGroup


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
    findMissionGroup(doc.plan.uuid).addLayer(layer)
    return layer


def _layerNamesInGroupOf(doc: MissionDocument) -> list[str]:
    return sorted(node.layer().name() for node in findMissionGroup(doc.plan.uuid).findLayers())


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
    # The shared group's mark is read back from the project too
    assert [node.name() for node in QgsProject.instance().layerTreeRoot().children()] == [
        "SMaRCMissions"]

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


def test_the_users_duplicates_of_our_layers_survive_a_reload_and_a_close(
        qgis_app, tmp_path: Path):
    QgsProject.instance().clear()
    context = MissionContext()
    path = _missionFile(tmp_path)
    context.loadMissionFromFile(path)
    doc = next(iter(context._missionDocuments.values()))
    group = findMissionGroup(doc.plan.uuid)
    duplicateIds = []
    for ours in (doc.layerBridge.waypointLayer, doc.layerBridge.tracks._layer):
        # What Layers > Duplicate Layer does: a clone, which carries our custom properties,
        # added next to the original
        duplicate = ours.clone()
        duplicate.setName(f"{ours.name()} copy")
        QgsProject.instance().addMapLayer(duplicate, False)
        group.insertLayer(group.children().index(group.findLayer(ours)) + 1, duplicate)
        duplicateIds.append(duplicate.id())

    context.loadMissionFromFile(path)
    doc = context._missionDocuments[doc.plan.uuid]

    assert _layerNamesInGroupOf(doc) == ["Tracks", "Tracks copy", "Waypoints", "Waypoints copy"]

    context.cleanup()

    for duplicateId in duplicateIds:
        assert QgsProject.instance().mapLayer(duplicateId) is not None
    root = QgsProject.instance().layerTreeRoot()
    assert sorted(node.name() for node in root.children()) == ["Tracks copy", "Waypoints copy"]
    QgsProject.instance().clear()


def _dragInLayersPanel(node: QgsLayerTreeNode, toGroup: QgsLayerTreeGroup, row: int) -> None:
    # What the Layers panel does on a drop: the model inserts a copy of the node read back
    # from the drag data, then the view removes the dragged rows, which deletes the node.
    model = QgsLayerTreeModel(QgsProject.instance().layerTreeRoot())
    model.setFlag(QgsLayerTreeModel.AllowNodeReorder)
    dragged = QPersistentModelIndex(model.node2index(node))
    data = model.mimeData([QModelIndex(dragged)])
    assert model.dropMimeData(data, Qt.MoveAction, row, 0, model.node2index(toGroup))
    assert model.removeRows(dragged.row(), 1, dragged.parent())


def test_closing_a_mission_dragged_to_the_top_level_keeps_the_users_layer(
        qgis_app, tmp_path: Path):
    QgsProject.instance().clear()
    context = MissionContext()
    context.loadMissionFromFile(_missionFile(tmp_path))
    doc = next(iter(context._missionDocuments.values()))
    root = QgsProject.instance().layerTreeRoot()
    _dragInLayersPanel(findMissionGroup(doc.plan.uuid), root, 0)
    userLayer = _addUserLayerToGroupOf(doc)

    context.cleanup()

    assert QgsProject.instance().mapLayer(userLayer.id()) is userLayer
    assert [node.name() for node in root.children()] == ["my notes"]
    QgsProject.instance().clear()


def test_reloading_a_mission_dragged_to_the_top_level_keeps_one_group(
        qgis_app, tmp_path: Path):
    QgsProject.instance().clear()
    context = MissionContext()
    path = _missionFile(tmp_path)
    context.loadMissionFromFile(path)
    doc = next(iter(context._missionDocuments.values()))
    root = QgsProject.instance().layerTreeRoot()
    _dragInLayersPanel(findMissionGroup(doc.plan.uuid), root, 0)
    _addUserLayerToGroupOf(doc)

    context.loadMissionFromFile(path)
    doc = context._missionDocuments[doc.plan.uuid]

    assert _layerNamesInGroupOf(doc) == ["Tracks", "Waypoints", "my notes"]
    layerNames = [layer.name() for layer in QgsProject.instance().mapLayers().values()]
    assert layerNames.count("Waypoints") == 1
    context.cleanup()
    assert [node.name() for node in root.children()] == ["my notes"]
    QgsProject.instance().clear()


def _pasteCopyAbove(group: QgsLayerTreeGroup) -> QgsLayerTreeGroup:
    # What Copy Group then Paste Layer/Group does: the group goes to the clipboard as a layer
    # definition (.qlr), and loading it back gives its layers new ids; group and layer
    # properties come along. The app pastes inside a selected group (the copy then comes
    # after the original in findGroups); this pastes above the original on purpose, so the
    # copy comes first.
    doc = QDomDocument("qgis-layer-definition")
    exported, error = QgsLayerDefinition.exportLayerDefinition(
        doc, [group], QgsReadWriteContext())
    assert exported, error
    parent = group.parent()
    index = parent.children().index(group)
    insertPoint = QgsLayerTreeRegistryBridge.InsertionPoint(parent, index)
    loaded, error = QgsLayerDefinition.loadLayerDefinition(
        doc,
        QgsProject.instance(),
        parent,
        QgsReadWriteContext(),
        Qgis.LayerTreeInsertionMethod.AboveInsertionPoint,
        insertPoint,
    )
    assert loaded, error
    return parent.children()[index]


def _emptyGroupNames() -> list[str]:
    root = QgsProject.instance().layerTreeRoot()
    return [group.name() for group in root.findGroups(recursive=True) if not group.children()]


def test_reloading_a_mission_with_a_pasted_copy_of_its_group_above_uses_the_original(
        qgis_app, tmp_path: Path):
    QgsProject.instance().clear()
    context = MissionContext()
    path = _missionFile(tmp_path)
    context.loadMissionFromFile(path)
    doc = next(iter(context._missionDocuments.values()))
    original = findMissionGroup(doc.plan.uuid)
    copy = _pasteCopyAbove(original)
    copy.setName("my copy")
    copyLayerIds = [node.layerId() for node in copy.findLayers()]
    assert len(copyLayerIds) == 2

    context.loadMissionFromFile(path)
    doc = context._missionDocuments[doc.plan.uuid]

    assert findMissionGroup(doc.plan.uuid) is original
    assert sorted(node.layerId() for node in original.findLayers()) == sorted(
        [doc.layerBridge.waypointLayer.id(), doc.layerBridge.tracks._layer.id()])
    assert sorted(node.layerId() for node in copy.findLayers()) == sorted(copyLayerIds)

    context.cleanup()

    assert [node.layerId() for node in copy.findLayers()] == copyLayerIds
    assert _emptyGroupNames() == []
    QgsProject.instance().clear()


def test_reloading_and_closing_a_mission_after_the_user_renamed_the_shared_group(
        qgis_app, tmp_path: Path):
    QgsProject.instance().clear()
    context = MissionContext()
    path = _missionFile(tmp_path)
    context.loadMissionFromFile(path)
    root = QgsProject.instance().layerTreeRoot()
    [shared] = root.children()
    shared.setName("my missions")

    context.loadMissionFromFile(path)

    assert [node.name() for node in root.children()] == ["my missions"]
    context.cleanup()
    assert root.children() == []
    QgsProject.instance().clear()

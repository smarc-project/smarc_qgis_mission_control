"""A mission's layer group holds only the plan: anything the user puts in it moves out."""

import json
from pathlib import Path
from uuid import uuid4

import pytest
from qgis.core import (
    Qgis,
    QgsLayerDefinition,
    QgsLayerTreeGroup,
    QgsLayerTreeModel,
    QgsLayerTreeNode,
    QgsLayerTreeRegistryBridge,
    QgsMapLayer,
    QgsProject,
    QgsReadWriteContext,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QModelIndex, QPersistentModelIndex, Qt
from qgis.PyQt.QtWidgets import QApplication
from qgis.PyQt.QtXml import QDomDocument

import src.mission.MissionContext as context_module
from src.domain.missionplan import MissionPlan
from src.domain.tasks import MovePathTask
from src.domain.waypoints import GeoPoint
from src.mission.MissionContext import MissionContext
from src.mission.MissionDocument import MissionDocument
from src.mission.MissionLayers import (
    MISSION_GROUP_PROPERTY,
    MISSION_LAYER_PROPERTY,
    SMARC_GROUP_PROPERTY,
    addMissionGroup,
    addMissionLayer,
    findMissionGroup,
    findSmarcGroup,
)


class _Iface:
    """The bits of QGIS's iface MissionContext uses here, with the message bar recorded."""

    def __init__(self):
        self.messages: list[str] = []
        self._activeLayer: QgsMapLayer | None = None

    def activeLayer(self) -> QgsMapLayer | None:
        return self._activeLayer

    def setActiveLayer(self, layer: QgsMapLayer) -> bool:
        self._activeLayer = layer
        return True

    def messageBar(self):
        return self

    def pushInfo(self, title: str | None, text: str) -> None:
        self.messages.append(text)


@pytest.fixture
def iface(qgis_app, monkeypatch: pytest.MonkeyPatch) -> _Iface:
    fake = _Iface()
    monkeypatch.setattr(context_module, "iface", fake)
    QgsProject.instance().clear()
    yield fake
    QgsProject.instance().clear()


def _missionFile(tmp_path: Path) -> Path:
    task = MovePathTask(description="path", uuid=uuid4(), waypoints=[
        GeoPoint(latitude=59.3, longitude=18.07, uuid=uuid4()),
        GeoPoint(latitude=59.31, longitude=18.08, uuid=uuid4())])
    plan = MissionPlan(name="seq", description="", tasks=[task])
    path = tmp_path / "mission.json"
    path.write_text(json.dumps(plan.toJson()))
    return path


def _openMission(context: MissionContext, path: Path) -> MissionDocument:
    context.loadMissionFromFile(path)
    return next(iter(context._missionDocuments.values()))


def _userLayer(name: str = "my notes") -> QgsVectorLayer:
    return QgsVectorLayer("point?crs=epsg:4326", name, "memory")


def _putInGroupOf(doc: MissionDocument, layer: QgsVectorLayer) -> QgsVectorLayer:
    # Straight into the group, with no event-loop turn for the check to run
    QgsProject.instance().addMapLayer(layer, False)
    findMissionGroup(doc.plan.uuid).addLayer(layer)
    return layer


def _missionLayers() -> list[QgsMapLayer]:
    return [layer for layer in QgsProject.instance().mapLayers().values()
            if layer.customProperty(MISSION_LAYER_PROPERTY) == layer.id()]


def _nextEventLoopTurn() -> None:
    QApplication.processEvents()


def _namesIn(group: QgsLayerTreeGroup) -> list[str]:
    return [node.name() for node in group.children()]


def _layerNamesInGroupOf(doc: MissionDocument) -> list[str]:
    return sorted(node.layer().name() for node in findMissionGroup(doc.plan.uuid).findLayers())


def _dragInLayersPanel(node: QgsLayerTreeNode, toGroup: QgsLayerTreeGroup, row: int) -> None:
    # What the Layers panel does on a drop: the model inserts a copy of the node read back
    # from the drag data, then the view removes the dragged rows, which deletes the node.
    model = QgsLayerTreeModel(QgsProject.instance().layerTreeRoot())
    model.setFlag(QgsLayerTreeModel.AllowNodeReorder)
    dragged = QPersistentModelIndex(model.node2index(node))
    data = model.mimeData([QModelIndex(dragged)])
    assert model.dropMimeData(data, Qt.MoveAction, row, 0, model.node2index(toGroup))
    assert model.removeRows(dragged.row(), 1, dragged.parent())


def test_a_layer_dropped_into_a_mission_group_moves_out_with_a_note(iface, tmp_path: Path):
    context = MissionContext()
    doc = _openMission(context, _missionFile(tmp_path))
    root = QgsProject.instance().layerTreeRoot()
    userLayer = _userLayer()
    QgsProject.instance().addMapLayer(userLayer)
    iface.setActiveLayer(userLayer)
    _nextEventLoopTurn()
    assert _namesIn(root) == ["my notes", "SMaRCMissions"]

    _dragInLayersPanel(root.findLayer(userLayer), findMissionGroup(doc.plan.uuid), 0)
    _nextEventLoopTurn()

    assert _layerNamesInGroupOf(doc) == ["Areas", "Tracks", "Waypoints"]
    assert _namesIn(root) == ["my notes", "SMaRCMissions"]
    assert QgsProject.instance().mapLayer(userLayer.id()) is userLayer
    assert iface.messages == [
        'Moved "my notes" out: SMaRC mission groups hold only the mission plans.']
    assert iface.activeLayer() is userLayer
    context.cleanup()


def test_a_layer_added_with_a_mission_layer_selected_lands_outside(iface, tmp_path: Path):
    context = MissionContext()
    doc = _openMission(context, _missionFile(tmp_path))
    # Where QGIS adds a new layer while the mission's Waypoints layer is selected
    group = findMissionGroup(doc.plan.uuid)
    QgsProject.instance().layerTreeRegistryBridge().setLayerInsertionPoint(
        QgsLayerTreeRegistryBridge.InsertionPoint(group, 0))
    userLayer = _userLayer()
    QgsProject.instance().addMapLayer(userLayer)
    QgsProject.instance().layerTreeRegistryBridge().setLayerInsertionPoint(
        QgsLayerTreeRegistryBridge.InsertionPoint(QgsProject.instance().layerTreeRoot(), 0))
    assert _layerNamesInGroupOf(doc) == ["Areas", "Tracks", "Waypoints", "my notes"]
    _nextEventLoopTurn()

    assert _layerNamesInGroupOf(doc) == ["Areas", "Tracks", "Waypoints"]
    assert _namesIn(QgsProject.instance().layerTreeRoot()) == ["my notes", "SMaRCMissions"]
    assert len(iface.messages) == 1
    context.cleanup()


def test_our_own_layers_stay_and_say_nothing(iface, tmp_path: Path):
    context = MissionContext()
    path = _missionFile(tmp_path)
    doc = _openMission(context, path)
    _nextEventLoopTurn()
    context.loadMissionFromFile(path)
    _nextEventLoopTurn()

    assert _layerNamesInGroupOf(doc) == ["Areas", "Tracks", "Waypoints"]
    assert iface.messages == []
    context.cleanup()
    assert QgsProject.instance().layerTreeRoot().children() == []


def test_a_saved_project_with_a_user_layer_in_the_group_rebuilds_with_only_the_plan(
        iface, tmp_path: Path):
    context = MissionContext()
    path = _missionFile(tmp_path)
    doc = _openMission(context, path)
    # A project saved with a user layer in the mission's group, before the check ran
    userLayerId = _putInGroupOf(doc, _userLayer()).id()
    projectPath = tmp_path / "with-mission.qgz"
    assert QgsProject.instance().write(str(projectPath))
    context._missionDocuments.clear()
    QgsProject.instance().clear()
    assert QgsProject.instance().read(str(projectPath))

    context.loadMissionFromFile(path)
    doc = next(iter(context._missionDocuments.values()))

    assert _layerNamesInGroupOf(doc) == ["Areas", "Tracks", "Waypoints"]
    assert doc.layerBridge.waypointLayer.featureCount() == 2
    layerNames = [layer.name() for layer in QgsProject.instance().mapLayers().values()]
    assert sorted(layerNames) == ["Areas", "Tracks", "Waypoints", "my notes"]
    root = QgsProject.instance().layerTreeRoot()
    # Opening the project took the saved SMaRC group away, so the load made a new one on top
    assert _namesIn(root) == ["SMaRCMissions", "my notes"]
    assert root.findLayer(userLayerId) is not None
    assert len(iface.messages) == 1
    context.cleanup()


def test_a_project_saved_before_groups_had_marks_reuses_its_groups(iface, tmp_path: Path):
    context = MissionContext()
    path = _missionFile(tmp_path)
    doc = _openMission(context, path)
    geojson = tmp_path / "notes.geojson"
    geojson.write_text(json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {},
         "geometry": {"type": "Point", "coordinates": [18.075, 59.305]}}]}))
    _putInGroupOf(doc, QgsVectorLayer(str(geojson), "my notes", "ogr"))
    # What a project saved before the marks looks like: groups found by their names
    project = QgsProject.instance()
    for layer in project.mapLayers().values():
        layer.removeCustomProperty(MISSION_LAYER_PROPERTY)
    for group in project.layerTreeRoot().findGroups(recursive=True):
        group.removeCustomProperty(MISSION_GROUP_PROPERTY)
        group.removeCustomProperty(SMARC_GROUP_PROPERTY)
    projectPath = tmp_path / "unmarked.qgz"
    assert project.write(str(projectPath))
    context._missionDocuments.clear()
    project.clear()
    assert project.read(str(projectPath))
    _nextEventLoopTurn()

    context.loadMissionFromFile(path)
    doc = next(iter(context._missionDocuments.values()))
    _nextEventLoopTurn()

    root = project.layerTreeRoot()
    assert _namesIn(root) == ["my notes", "SMaRCMissions"]
    assert _namesIn(root.children()[1]) == [str(doc.plan.uuid)]
    assert _layerNamesInGroupOf(doc) == ["Areas", "Tracks", "Waypoints"]
    assert sorted(layer.name() for layer in project.mapLayers().values()) == [
        "Areas", "Tracks", "Waypoints", "my notes"]
    context.cleanup()
    assert _namesIn(root) == ["my notes"]


def test_closing_a_mission_keeps_a_layer_put_in_its_group_this_turn(iface, tmp_path: Path):
    context = MissionContext()
    doc = _openMission(context, _missionFile(tmp_path))
    userLayer = _putInGroupOf(doc, _userLayer())

    context.cleanup()

    assert QgsProject.instance().mapLayer(userLayer.id()) is userLayer
    assert _namesIn(QgsProject.instance().layerTreeRoot()) == ["my notes"]


def test_a_layer_moves_out_next_to_a_mission_group_the_user_moved_into_their_group(
        iface, tmp_path: Path):
    context = MissionContext()
    doc = _openMission(context, _missionFile(tmp_path))
    root = QgsProject.instance().layerTreeRoot()
    survey = root.addGroup("survey day")
    _dragInLayersPanel(findMissionGroup(doc.plan.uuid), survey, 0)
    _nextEventLoopTurn()
    _putInGroupOf(doc, _userLayer())
    _nextEventLoopTurn()

    assert _namesIn(survey) == ["my notes", str(doc.plan.uuid)]
    assert _layerNamesInGroupOf(doc) == ["Areas", "Tracks", "Waypoints"]
    context.cleanup()
    assert _namesIn(root) == ["survey day"]
    assert _namesIn(survey) == ["my notes"]


def test_a_user_group_dropped_into_the_smarc_group_moves_out(iface, tmp_path: Path):
    context = MissionContext()
    _openMission(context, _missionFile(tmp_path))
    root = QgsProject.instance().layerTreeRoot()
    userGroup = root.addGroup("notes")
    _nextEventLoopTurn()
    [smarcGroup] = [node for node in root.children() if node.name() == "SMaRCMissions"]

    _dragInLayersPanel(userGroup, smarcGroup, 0)
    _nextEventLoopTurn()

    assert _namesIn(root) == ["notes", "SMaRCMissions"]
    assert len(_namesIn(smarcGroup)) == 1
    assert iface.messages == [
        'Moved "notes" out: SMaRC mission groups hold only the mission plans.']
    context.cleanup()


def test_the_users_duplicates_of_our_layers_move_out_and_survive_a_reload(
        iface, tmp_path: Path):
    context = MissionContext()
    path = _missionFile(tmp_path)
    doc = _openMission(context, path)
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
    _nextEventLoopTurn()

    context.loadMissionFromFile(path)
    doc = context._missionDocuments[doc.plan.uuid]
    _nextEventLoopTurn()

    assert _layerNamesInGroupOf(doc) == ["Areas", "Tracks", "Waypoints"]
    context.cleanup()
    for duplicateId in duplicateIds:
        assert QgsProject.instance().mapLayer(duplicateId) is not None
    assert sorted(_namesIn(QgsProject.instance().layerTreeRoot())) == [
        "Tracks copy", "Waypoints copy"]


def _pasteCopyInto(group: QgsLayerTreeGroup) -> QgsLayerTreeGroup:
    # What Copy Group then Paste Layer/Group does with the group selected: the group goes to
    # the clipboard as a layer definition (.qlr) and is loaded back inside the selected
    # group. Its layers get new ids; group and layer properties come along.
    doc = QDomDocument("qgis-layer-definition")
    exported, error = QgsLayerDefinition.exportLayerDefinition(
        doc, [group], QgsReadWriteContext())
    assert exported, error
    insertPoint = QgsLayerTreeRegistryBridge.InsertionPoint(group, 0)
    loaded, error = QgsLayerDefinition.loadLayerDefinition(
        doc,
        QgsProject.instance(),
        group,
        QgsReadWriteContext(),
        Qgis.LayerTreeInsertionMethod.AboveInsertionPoint,
        insertPoint,
    )
    assert loaded, error
    return group.children()[0]


def _emptyGroupNames() -> list[str]:
    root = QgsProject.instance().layerTreeRoot()
    return [group.name() for group in root.findGroups(recursive=True) if not group.children()]


def test_a_pasted_copy_of_a_mission_group_moves_out_as_the_users_group(
        iface, tmp_path: Path):
    context = MissionContext()
    path = _missionFile(tmp_path)
    doc = _openMission(context, path)
    original = findMissionGroup(doc.plan.uuid)
    copyLayerIds = [node.layerId() for node in _pasteCopyInto(original).findLayers()]
    _nextEventLoopTurn()

    root = QgsProject.instance().layerTreeRoot()
    copy = root.children()[0]
    assert copy.customProperty(MISSION_GROUP_PROPERTY) is None
    assert sorted(node.layerId() for node in copy.findLayers()) == sorted(copyLayerIds)
    assert findMissionGroup(doc.plan.uuid) is original
    assert _layerNamesInGroupOf(doc) == ["Areas", "Tracks", "Waypoints"]

    context.loadMissionFromFile(path)
    doc = context._missionDocuments[doc.plan.uuid]
    assert findMissionGroup(doc.plan.uuid) is original
    context.cleanup()

    assert sorted(node.layerId() for node in copy.findLayers()) == sorted(copyLayerIds)
    assert _emptyGroupNames() == []


def test_reloading_and_closing_a_mission_after_the_user_renamed_the_smarc_group(
        iface, tmp_path: Path):
    context = MissionContext()
    path = _missionFile(tmp_path)
    context.loadMissionFromFile(path)
    root = QgsProject.instance().layerTreeRoot()
    [smarcGroup] = root.children()
    smarcGroup.setName("my missions")

    context.loadMissionFromFile(path)

    assert _namesIn(root) == ["my missions"]
    context.cleanup()
    assert root.children() == []


def test_a_saved_project_brings_back_no_mission_layers(iface, tmp_path: Path):
    context = MissionContext()
    _openMission(context, _missionFile(tmp_path))
    userLayerId = QgsProject.instance().addMapLayer(_userLayer()).id()
    projectPath = tmp_path / "with-mission.qgz"
    assert QgsProject.instance().write(str(projectPath))
    QgsProject.instance().clear()

    assert QgsProject.instance().read(str(projectPath))

    project = QgsProject.instance()
    assert _missionLayers() == []
    assert findSmarcGroup() is None
    assert _namesIn(project.layerTreeRoot()) == ["my notes"]
    assert project.mapLayer(userLayerId) is not None
    assert not project.isDirty()
    context.cleanup()


def test_quitting_does_not_ask_about_the_mission_layers(iface, tmp_path: Path):
    context = MissionContext()
    _openMission(context, _missionFile(tmp_path))

    # QGIS asks on quit to keep the features of a memory layer without this mark
    missionLayers = _missionLayers()
    assert sorted(layer.name() for layer in missionLayers) == ["Areas", "Tracks", "Waypoints"]
    for layer in missionLayers:
        assert layer.customProperty("skipMemoryLayersCheck")
    context.cleanup()


def _leftoversOfASavedMission() -> None:
    """What a project saved with a mission open brings back while the plugin is off: the
    mission's group with its empty layers, and a layer the user had put in that group."""
    group = addMissionGroup(uuid4())
    for name in ("Waypoints", "Tracks", "Areas"):
        addMissionLayer(group, QgsVectorLayer("point?crs=epsg:4326", name, "memory"))
    userLayer = _userLayer()
    QgsProject.instance().addMapLayer(userLayer, False)
    group.addLayer(userLayer)


def test_enabling_the_plugin_over_a_saved_project_drops_its_mission_layers(iface):
    _leftoversOfASavedMission()
    QgsProject.instance().setDirty(False)

    context = MissionContext()

    project = QgsProject.instance()
    assert _missionLayers() == []
    assert findSmarcGroup() is None
    assert _namesIn(project.layerTreeRoot()) == ["my notes"]
    assert not project.isDirty()
    context.cleanup()


def test_enabling_the_plugin_leaves_a_changed_project_changed(iface):
    _leftoversOfASavedMission()
    QgsProject.instance().setDirty(True)

    context = MissionContext()

    assert _missionLayers() == []
    assert QgsProject.instance().isDirty()
    context.cleanup()

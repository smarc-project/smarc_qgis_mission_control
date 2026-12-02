import json
from types import SimpleNamespace

import pytest
import qgis.utils
from qgis.core import (
    Qgis,
    QgsApplication,
    QgsDistanceArea,
    QgsLayerTreeGroup,
    QgsLayerTreeModel,
    QgsLayerTreeNode,
    QgsPointXY,
    QgsProject,
    QgsVectorLayer,
)

from qgis.PyQt.QtCore import (
    QCoreApplication,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    Qt,
    pyqtSignal,
)
from qgis.PyQt.QtWidgets import QMainWindow

from src.context.FleetMapManager import FleetMapManager
from src.context.FleetState import VehicleState
from src.context.MapObjectLayers import (
    MAP_OBJECTS_GROUP_PROPERTY,
    MapObjectLayers,
)
from src.context.MqttService import MqttService
from src.domain.mapobjects import MapObjectShape, parseMapObject

BASE_TOPIC = "waraps/general/generic/real/c2/target/positions"


def _payload(**fields) -> bytes:
    return json.dumps(fields).encode()


LINE = _payload(
    name="transit-R",
    type="polyline",
    line=[[58.25, 11.45], [58.26, 11.46]],
    color="#00AA00",
)
POLYGON = _payload(
    name="survey-A",
    type="area",
    area=[[58.25, 11.45], [58.25, 11.46], [58.26, 11.46]],
)
CIRCLE = _payload(name="dive-A", type="circle", lat=58.25, lon=11.45, radius=50)
POINT = _payload(name="buoy-P", type="point", lat=58.25, lon=11.45)


@pytest.fixture
def mapObjects(qgis_app):
    layers = MapObjectLayers(None)
    yield layers
    layers.cleanup()
    QgsProject.instance().clear()


def _drawn(layerName: str, groupName: str = MapObjectLayers.UNASSIGNED_GROUP_NAME) -> dict[str, object]:
    group = _group(groupName)
    [node] = [node for node in group.findLayers() if node.name() == layerName]
    return {f["name"]: f for f in node.layer().getFeatures()}


@pytest.fixture
def warnings(qgis_app):
    """Messages this plugin logged as warnings."""
    logged: list[str] = []

    def keep(message: str, tag: str, level: Qgis.MessageLevel) -> None:
        if level == Qgis.MessageLevel.Warning:
            logged.append(message)

    log = QgsApplication.messageLog()
    log.messageReceived.connect(keep)
    yield logged
    log.messageReceived.disconnect(keep)


def test_each_shape_is_read():
    line = parseMapObject("transit-R", LINE)
    assert line.shape == MapObjectShape.PATH
    assert line.latLons == [(58.25, 11.45), (58.26, 11.46)]
    assert line.color == "#00AA00"
    assert line.duration == 0
    assert line.agent is None

    owned = parseMapObject("buoy-P", _payload(
        type="point", lat=58.25, lon=11.45, agent="sam1",
    ))
    assert owned.agent == "sam1"
    blank = parseMapObject("buoy-P", _payload(
        type="point", lat=58.25, lon=11.45, agent="",
    ))
    assert blank.agent is None

    polygon = parseMapObject("survey-A", POLYGON)
    assert polygon.shape == MapObjectShape.POLYGON
    assert len(polygon.latLons) == 3

    circle = parseMapObject("dive-A", CIRCLE)
    assert circle.shape == MapObjectShape.CIRCLE
    assert circle.latLons == [(58.25, 11.45)]
    assert circle.radius == 50

    point = parseMapObject("buoy-P", POINT)
    assert point.shape == MapObjectShape.POINT


def test_each_shape_is_drawn_on_its_layer(mapObjects):
    for name, payload in (
        ("transit-R", LINE),
        ("survey-A", POLYGON),
        ("dive-A", CIRCLE),
        ("buoy-P", POINT),
    ):
        mapObjects.onMapObjectMessage(name, payload)

    assert set(_drawn("Map paths")) == {"transit-R"}
    assert set(_drawn("Map areas")) == {"survey-A", "dive-A"}
    assert set(_drawn("Map points")) == {"buoy-P"}
    assert _drawn("Map paths")["transit-R"]["color"] == "#00AA00"

    # The circle is drawn 50 m out from its centre, all the way round.
    ring = _drawn("Map areas")["dive-A"].geometry().asPolygon()[0]
    ellipsoid = QgsDistanceArea()
    ellipsoid.setEllipsoid("WGS84")
    centre = QgsPointXY(11.45, 58.25)
    for corner in ring:
        assert ellipsoid.measureLine(centre, corner) == pytest.approx(50, abs=0.01)


def test_same_name_replaces_and_new_name_adds(mapObjects):
    mapObjects.onMapObjectMessage("survey-A", POLYGON)
    mapObjects.onMapObjectMessage("survey-A", _payload(
        name="survey-A",
        type="circle",
        lat=58.3,
        lon=11.5,
        radius=20,
    ))
    mapObjects.onMapObjectMessage("dive-A", CIRCLE)

    areas = _drawn("Map areas")
    assert set(areas) == {"survey-A", "dive-A"}
    assert areas["survey-A"].geometry().centroid().asPoint().y() == pytest.approx(58.3)


def test_same_id_from_the_same_vehicle_replaces(mapObjects):
    first = _payload(
        type="polyline",
        line=[[58.25, 11.45], [58.26, 11.46]],
        agent="sam1",
        id=0,
        duration="infinity",
    )
    updated = _payload(
        type="polyline",
        line=[[58.30, 11.50], [58.31, 11.51]],
        agent="sam1",
        id=0,
    )
    other = _payload(
        type="polyline",
        line=[[59.0, 12.0], [59.1, 12.1]],
        agent="lolo1",
        id=0,
    )
    parsed = parseMapObject("path-a-R", first)
    assert parsed.objectId == 0
    assert parsed.duration == 0

    mapObjects.onMapObjectMessage("path-a-R", first)
    mapObjects.onMapObjectMessage("path-b-R", updated)
    mapObjects.onMapObjectMessage("path-c-R", other)

    assert set(_drawn("Map paths", "sam1")) == {"path-b-R"}
    assert set(_drawn("Map paths", "lolo1")) == {"path-c-R"}
    assert _drawn("Map paths", "sam1")["path-b-R"].geometry().asPolyline()[0].y() == pytest.approx(58.30)


def test_duration_runs_out(mapObjects):
    shortLived = parseMapObject("buoy-P", _payload(
        name="buoy-P",
        type="point",
        lat=58.25,
        lon=11.45,
        duration=5,
    ))
    forever = parseMapObject("transit-R", LINE)
    mapObjects.showMapObject(shortLived, receivedAt=100.0)
    mapObjects.showMapObject(forever, receivedAt=100.0)

    mapObjects.removeExpired(now=104.9)
    assert set(_drawn("Map points")) == {"buoy-P"}

    mapObjects.removeExpired(now=105.0)
    assert _drawn("Map points") == {}
    mapObjects.removeExpired(now=1e9)
    assert set(_drawn("Map paths")) == {"transit-R"}


def test_empty_message_clears_one_and_clear_removes_all(mapObjects):
    mapObjects.onMapObjectMessage("survey-A", POLYGON)
    mapObjects.onMapObjectMessage("dive-A", CIRCLE)
    mapObjects.onMapObjectMessage("transit-R", LINE)

    mapObjects.onMapObjectMessage("dive-A", b"")
    assert set(_drawn("Map areas")) == {"survey-A"}

    mapObjects.clearMapObjects()
    assert _drawn("Map areas") == {}
    assert _drawn("Map paths") == {}


@pytest.mark.parametrize("name, payload", [
    ("junk-A", b"{not json"),
    ("junk-A", _payload(type="hexagon", area=[[0, 0], [0, 1], [1, 1]])),
    ("junk-A", _payload(type="area", area=[[0, 0], [0, 1]])),
    ("junk-A", _payload(type="circle", lat=58.25, lon=11.45)),
    ("junk-A", _payload(type="circle", lat=58.25, lon=11.45, radius=-1)),
    ("junk-R", _payload(type="polyline", line=[[95, 0], [0, 0]])),
    ("junk-P", _payload(type="area", area=[[0, 0], [0, 1], [1, 1]])),
    ("junk-P", _payload(type="point", lat=58.25, lon=11.45, color="red")),
    ("junk-P", _payload(type="point", lat=58.25, lon=11.45, duration=-1)),
    ("junk-P", _payload(type="point", lat=58.25, lon=11.45, duration=False)),
    ("junk-P", _payload(type="point", lat=58.25, lon=11.45, duration=True)),
    ("junk-P", b'{"type": "point", "lat": 58.25, "lon": 11.45, "duration": NaN}'),
    ("junk-P", _payload(type="point", lat=58.25, lon=11.45, agent=1)),
    ("junk-P", _payload(type="point", lat=58.25, lon=11.45, agent=["sam1"])),
    ("junk-P", _payload(type="point", lat=58.25, lon=11.45, id=-1)),
    ("junk-P", _payload(type="point", lat=58.25, lon=11.45, id=1.5)),
    ("junk-P", _payload(type="point", lat=58.25, lon=11.45, id="0")),
    ("junk-P", b'{"type": "point", "lat": NaN, "lon": 11.45}'),
    ("junk-A", b'{"type": "circle", "lat": 58.25, "lon": 11.45, "radius": Infinity}'),
    ("junk-A", b'{"type": "circle", "lat": 58.25, "lon": 11.45, "radius": NaN}'),
])
def test_bad_message_is_ignored_with_a_warning(mapObjects, warnings, name, payload):
    mapObjects.onMapObjectMessage("buoy-P", POINT)
    mapObjects.onMapObjectMessage(name, payload)

    assert set(_drawn("Map points")) == {"buoy-P"}
    assert set(_drawn("Map areas")) == set()
    assert len(warnings) == 1
    assert name in warnings[0]


def test_map_object_topics_reach_the_layers(qgis_app):
    mqtt = MqttService(None)
    heard: list[tuple[str, bytes]] = []
    mqtt.mapObjectMessage.connect(lambda name, payload: heard.append((name, payload)))

    for topic, payload in (
        (f"{BASE_TOPIC}/dive-A", CIRCLE),
        (f"{BASE_TOPIC}/dive-A", b""),
        # Not map objects: a vehicle's sensor and a name without a shape suffix.
        ("waraps/unit/subsurface/real/sam1/sensor/heading", b"12.5"),
        (f"{BASE_TOPIC}/dive", CIRCLE),
    ):
        mqtt.onMqttMessage(None, None, SimpleNamespace(topic=topic, payload=payload))

    assert heard == [("dive-A", CIRCLE), ("dive-A", b"")]


def test_name_without_a_shape_suffix_is_a_value_error():
    with pytest.raises(ValueError, match="cannot be sent"):
        parseMapObject("buoy", POINT)


def _group(name: str = MapObjectLayers.UNASSIGNED_GROUP_NAME):
    return QgsProject.instance().layerTreeRoot().findGroup(name)


SAM = "waraps/unit/subsurface/real/sam1"


def test_user_removed_layer_is_made_again(mapObjects):
    mapObjects.onMapObjectMessage("buoy-P", POINT)
    mapObjects.onMapObjectMessage("survey-A", POLYGON)
    [areas] = QgsProject.instance().mapLayersByName("Map areas")
    QgsProject.instance().removeMapLayer(areas.id())

    # Replacing and clearing an object on the removed layer must not raise.
    mapObjects.onMapObjectMessage("survey-A", b"")
    mapObjects.onMapObjectMessage("dive-A", CIRCLE)

    assert set(_drawn("Map areas")) == {"dive-A"}
    assert len(QgsProject.instance().mapLayersByName("Map points")) == 1
    assert len(_group().findLayers()) == 3


def test_new_project_and_removed_group_are_survived(mapObjects):
    mapObjects.onMapObjectMessage("buoy-P", POINT)
    QgsProject.instance().clear()
    mapObjects.onMapObjectMessage("transit-R", LINE)
    assert set(_drawn("Map paths")) == {"transit-R"}

    group = _group()
    group.parent().removeChildNode(group)
    mapObjects.onMapObjectMessage("buoy-P", POINT)
    assert set(_drawn("Map points")) == {"buoy-P"}
    assert _drawn("Map paths") == {}


def test_unload_after_user_removed_one_layer_leaves_nothing(qgis_app):
    mapObjects = MapObjectLayers(None)
    mapObjects.onMapObjectMessage("buoy-P", POINT)
    [points] = QgsProject.instance().mapLayersByName("Map points")
    QgsProject.instance().removeMapLayer(points.id())

    mapObjects.cleanup()

    assert _group() is None
    for name in ("Map points", "Map paths", "Map areas"):
        assert QgsProject.instance().mapLayersByName(name) == []


def test_unassigned_sits_in_the_vehicle_group(qgis_app):
    QgsProject.instance().clear()
    root = QgsProject.instance().layerTreeRoot()
    root.insertGroup(0, "SMaRCMissions")

    mapObjects = MapObjectLayers(None)
    mapObjects.onMapObjectMessage("buoy-P", POINT)
    try:
        assert [node.name() for node in root.children()] == [
            FleetMapManager.LAYER_NAME,
            "SMaRCMissions",
        ]
        mother = FleetMapManager.findMother()
        assert [node.name() for node in mother.children()] == [
            MapObjectLayers.UNASSIGNED_GROUP_NAME,
        ]
    finally:
        mapObjects.cleanup()
        QgsProject.instance().clear()


def _addUserLayerToGroup() -> QgsVectorLayer:
    # Where QGIS puts a new layer while one of the map-object layers is selected
    layer = QgsVectorLayer("point?crs=epsg:4326", "my notes", "memory")
    QgsProject.instance().addMapLayer(layer, False)
    _group().addLayer(layer)
    return layer


def test_rebuild_keeps_the_users_layer_and_replaces_ours(qgis_app):
    QgsProject.instance().clear()
    mapObjects = MapObjectLayers(None)
    mapObjects.onMapObjectMessage("buoy-P", POINT)
    userLayer = _addUserLayerToGroup()
    [points] = QgsProject.instance().mapLayersByName("Map points")
    QgsProject.instance().removeMapLayer(points.id())

    mapObjects.onMapObjectMessage("survey-A", POLYGON)
    # QGIS drops the layers of a removed tree node from the project on the next event-loop turn
    QCoreApplication.processEvents()

    try:
        root = QgsProject.instance().layerTreeRoot()
        assert QgsProject.instance().mapLayer(userLayer.id()) is userLayer
        mother = FleetMapManager.findMother()
        assert [node.name() for node in root.children()] == [FleetMapManager.LAYER_NAME]
        assert [node.name() for node in mother.children()] == [
            "my notes",
            MapObjectLayers.UNASSIGNED_GROUP_NAME,
        ]
        assert sorted(node.name() for node in _group().findLayers()) == [
            "Map areas",
            "Map paths",
            "Map points",
        ]
        for name in ("Map points", "Map paths", "Map areas"):
            assert len(QgsProject.instance().mapLayersByName(name)) == 1
        assert set(_drawn("Map areas")) == {"survey-A"}
    finally:
        mapObjects.cleanup()
        QgsProject.instance().clear()


def test_unload_moves_the_users_layer_out_of_the_group(qgis_app):
    QgsProject.instance().clear()
    mapObjects = MapObjectLayers(None)
    mapObjects.onMapObjectMessage("buoy-P", POINT)
    userLayer = _addUserLayerToGroup()

    mapObjects.cleanup()
    QCoreApplication.processEvents()

    root = QgsProject.instance().layerTreeRoot()
    assert QgsProject.instance().mapLayer(userLayer.id()) is userLayer
    assert [node.name() for node in root.children()] == ["my notes"]
    QgsProject.instance().clear()


def test_unload_keeps_the_users_duplicate_of_our_layer(qgis_app):
    QgsProject.instance().clear()
    mapObjects = MapObjectLayers(None)
    mapObjects.onMapObjectMessage("survey-A", POLYGON)
    [areas] = QgsProject.instance().mapLayersByName("Map areas")
    # What Layers > Duplicate Layer does: a clone, which carries our custom properties,
    # added next to the original
    duplicate = areas.clone()
    duplicate.setName("Map areas copy")
    QgsProject.instance().addMapLayer(duplicate, False)
    group = _group()
    group.insertLayer(group.children().index(group.findLayer(areas)) + 1, duplicate)
    duplicateId = duplicate.id()

    mapObjects.cleanup()
    QCoreApplication.processEvents()

    root = QgsProject.instance().layerTreeRoot()
    assert QgsProject.instance().mapLayer(duplicateId) is not None
    assert [node.name() for node in root.children()] == ["Map areas copy"]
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


def test_a_dragged_group_is_kept_and_removed_on_unload(qgis_app):
    QgsProject.instance().clear()
    root = QgsProject.instance().layerTreeRoot()
    mapObjects = MapObjectLayers(None)
    mapObjects.onMapObjectMessage("buoy-P", POINT)
    userLayer = _addUserLayerToGroup()
    _dragInLayersPanel(_group(), root, 0)

    mapObjects.onMapObjectMessage("survey-A", POLYGON)
    QCoreApplication.processEvents()

    assert [node.name() for node in root.children()] == [
        MapObjectLayers.UNASSIGNED_GROUP_NAME,
        FleetMapManager.LAYER_NAME,
    ]
    assert sorted(node.name() for node in _group().findLayers()) == [
        "Map areas",
        "Map paths",
        "Map points",
        "my notes",
    ]
    assert set(_drawn("Map points")) == {"buoy-P"}

    mapObjects.cleanup()
    QCoreApplication.processEvents()

    assert QgsProject.instance().mapLayer(userLayer.id()) is userLayer
    assert [node.name() for node in root.children()] == ["my notes"]
    QgsProject.instance().clear()


def test_a_saved_projects_group_is_replaced_and_the_users_layer_kept(qgis_app, tmp_path):
    QgsProject.instance().clear()
    mapObjects = MapObjectLayers(None)
    mapObjects.onMapObjectMessage("buoy-P", POINT)
    _addUserLayerToGroup()
    projectPath = tmp_path / "with-map-objects.qgz"
    assert QgsProject.instance().write(str(projectPath))
    QgsProject.instance().clear()
    # Opening it gives back the group with our saved, now empty layers and the user's
    assert QgsProject.instance().read(str(projectPath))

    mapObjects.onMapObjectMessage("survey-A", POLYGON)
    QCoreApplication.processEvents()

    try:
        root = QgsProject.instance().layerTreeRoot()
        mother = FleetMapManager.findMother()
        assert [node.name() for node in root.children()] == [FleetMapManager.LAYER_NAME]
        assert [node.name() for node in mother.children()] == [
            "my notes",
            MapObjectLayers.UNASSIGNED_GROUP_NAME,
        ]
        for name in ("Map points", "Map paths", "Map areas"):
            assert len(QgsProject.instance().mapLayersByName(name)) == 1
        assert set(_drawn("Map areas")) == {"survey-A"}
        assert len(QgsProject.instance().mapLayersByName("my notes")) == 1
    finally:
        mapObjects.cleanup()
        QgsProject.instance().clear()


def _point(agent: str | None = None) -> bytes:
    fields = {"type": "point", "lat": 58.25, "lon": 11.45}
    if agent is not None:
        fields["agent"] = agent
    return _payload(**fields)


def test_a_second_vehicle_with_the_same_name_releases_the_objects(qgis_app, monkeypatch):
    window = QMainWindow()
    window.show()
    monkeypatch.setattr(qgis.utils.iface, "mainWindow", lambda: window, raising=False)

    class Fleet(QObject):
        vehicleDiscovered = pyqtSignal(str)
        vehicleUpdated = pyqtSignal(str)

        def __init__(self):
            super().__init__()
            self._states: dict[str, VehicleState] = {}

        def vehicleState(self, topic: str):
            return self._states.get(topic)

        def discover(self, topic: str) -> None:
            self._states[topic] = VehicleState()
            self.vehicleDiscovered.emit(topic)

    fleet = Fleet()
    manager = FleetMapManager(fleet, None)
    layers = MapObjectLayers(None)
    manager.vehicleDiscovered.connect(layers.moveObjectsUnderVehicle)
    real = "waraps/unit/subsurface/real/sam1"
    sim = "waraps/unit/subsurface/simulation/sam1"
    try:
        layers.onMapObjectMessage("buoy-P", _point("sam1"))
        fleet.discover(real)
        assert _group("Map objects").parent().name() == "sam1 (real)"
        fleet.discover(sim)
        assert _group("sam1").parent() == FleetMapManager.findMother()
        assert set(_drawn("Map points", "sam1")) == {"buoy-P"}
    finally:
        layers.cleanup()
        manager.cleanup()
        window.close()
        QgsProject.instance().clear()


def test_an_agents_objects_move_under_its_vehicle(qgis_app):
    from src.context.FleetMapManager import VEHICLE_PROPERTY

    QgsProject.instance().clear()
    mapObjects = MapObjectLayers(None)
    mapObjects.onMapObjectMessage("buoy-P", _point("sam1"))
    mapObjects.onMapObjectMessage("transit-R", LINE)
    mother = FleetMapManager.ensureMother()
    vehicle = mother.addGroup("sam1 (real)")
    vehicle.setCustomProperty(VEHICLE_PROPERTY, "waraps/unit/subsurface/real/sam1")
    mapObjects.moveObjectsUnderVehicle("waraps/unit/subsurface/real/sam1")
    try:
        assert [node.name() for node in vehicle.children()] == ["Map objects"]
        assert [node.name() for node in _group("Map objects").children()] == [
            "Map points",
            "Map paths",
            "Map areas",
        ]
        assert set(_drawn("Map points", "Map objects")) == {"buoy-P"}
        assert set(_drawn("Map paths")) == {"transit-R"}
    finally:
        mapObjects.cleanup()
        QgsProject.instance().clear()


def test_each_vehicle_gets_its_own_group(mapObjects):
    mapObjects.onMapObjectMessage("buoy-P", _point("sam1"))
    mapObjects.onMapObjectMessage("survey-A", _payload(
        type="area",
        area=[[58.25, 11.45], [58.25, 11.46], [58.26, 11.46]],
        agent="lolo1",
    ))
    mapObjects.onMapObjectMessage("transit-R", LINE)

    assert set(_drawn("Map points", "sam1")) == {"buoy-P"}
    assert set(_drawn("Map areas", "lolo1")) == {"survey-A"}
    assert set(_drawn("Map paths")) == {"transit-R"}
    assert _drawn("Map points") == {}
    assert len(QgsProject.instance().mapLayersByName("Map points")) == 3


def test_replacing_an_object_can_move_it_to_another_vehicle(mapObjects):
    mapObjects.onMapObjectMessage("buoy-P", _point("sam1"))
    mapObjects.onMapObjectMessage("buoy-P", _point("lolo1"))

    assert _drawn("Map points", "sam1") == {}
    assert set(_drawn("Map points", "lolo1")) == {"buoy-P"}


def test_unchecking_a_vehicle_hides_its_group_and_unassigned_stays(mapObjects):
    mapObjects.onMapObjectMessage("buoy-P", _point("sam1"))
    mapObjects.onMapObjectMessage("dive-A", _payload(
        type="circle", lat=58.25, lon=11.45, radius=20, agent="lolo1",
    ))
    mapObjects.onMapObjectMessage("transit-R", LINE)

    mapObjects.onShowOnMapChanged(SAM, False)
    assert _group("sam1").itemVisibilityChecked() is False
    assert _group("lolo1").itemVisibilityChecked() is True
    assert _group().itemVisibilityChecked() is True

    mapObjects.onShowOnMapChanged(SAM, True)
    assert _group("sam1").itemVisibilityChecked() is True


def test_a_vehicle_unchecked_before_its_object_arrives_starts_hidden(mapObjects):
    mapObjects.onShowOnMapChanged(SAM, False)
    mapObjects.onMapObjectMessage("buoy-P", _point("sam1"))
    assert _group("sam1").itemVisibilityChecked() is False

    mapObjects.onShowOnMapChanged(SAM, True)
    assert _group("sam1").itemVisibilityChecked() is True


def test_a_vehicle_named_unassigned_is_that_group(mapObjects):
    mapObjects.onMapObjectMessage("buoy-P", POINT)
    mapObjects.onMapObjectMessage("dive-A", _payload(
        type="circle", lat=58.25, lon=11.45, radius=20, agent="Unassigned",
    ))

    assert set(_drawn("Map points")) == {"buoy-P"}
    assert set(_drawn("Map areas")) == {"dive-A"}
    assert len(QgsProject.instance().mapLayersByName("Map points")) == 1


def test_rebuilding_a_group_keeps_one_dragged_inside_it(mapObjects):
    mapObjects.onMapObjectMessage("buoy-P", _point("sam1"))
    mapObjects.onMapObjectMessage("transit-R", LINE)
    _dragInLayersPanel(_group("sam1"), _group(), 0)
    [paths] = [
        node.layer()
        for node in _group().children()
        if node.nodeType() == QgsLayerTreeNode.NodeType.NodeLayer and node.name() == "Map paths"
    ]
    QgsProject.instance().removeMapLayer(paths.id())

    mapObjects.onMapObjectMessage("survey-A", POLYGON)
    QCoreApplication.processEvents()

    assert set(_drawn("Map points", "sam1")) == {"buoy-P"}
    assert set(_drawn("Map areas")) == {"survey-A"}
    assert _group("sam1").parent() == FleetMapManager.findMother()


def test_cleanup_after_one_group_is_dragged_into_another(mapObjects):
    mapObjects.onMapObjectMessage("buoy-P", _point("sam1"))
    mapObjects.onMapObjectMessage("transit-R", LINE)
    _dragInLayersPanel(_group("sam1"), _group(), 0)

    mapObjects.cleanup()
    QCoreApplication.processEvents()

    root = QgsProject.instance().layerTreeRoot()
    assert root.findGroup("sam1") is None
    assert root.findGroup(MapObjectLayers.UNASSIGNED_GROUP_NAME) is None
    for name in ("Map points", "Map paths", "Map areas"):
        assert QgsProject.instance().mapLayersByName(name) == []


def test_a_group_saved_before_owners_is_dropped(mapObjects):
    # The mark used to be True on the one shared group.
    root = QgsProject.instance().layerTreeRoot()
    legacy = root.insertGroup(0, "SMaRC map objects")
    legacy.setCustomProperty(MAP_OBJECTS_GROUP_PROPERTY, True)
    notes = QgsVectorLayer("point?crs=epsg:4326", "my notes", "memory")
    QgsProject.instance().addMapLayer(notes, False)
    legacy.addLayer(notes)

    mapObjects.onMapObjectMessage("buoy-P", POINT)
    QCoreApplication.processEvents()

    assert QgsProject.instance().mapLayer(notes.id()) is notes
    assert root.findGroup("SMaRC map objects") is None
    assert set(_drawn("Map points")) == {"buoy-P"}
    assert notes.id() not in [node.layerId() for node in _group().findLayers()]

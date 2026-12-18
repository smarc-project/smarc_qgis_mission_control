from types import SimpleNamespace

import pytest
import qgis.utils
from qgis.core import QgsProject

from qgis.PyQt.QtCore import QObject, pyqtSignal
from qgis.PyQt.QtWidgets import QMainWindow

from src.context.FleetMapManager import FleetMapManager
from src.context.FleetState import VehicleState
from src.ui.widgets.LiveViewWidget import LiveViewWidget
from src.ui.widgets.VehicleLiveViewWidget import VehicleLiveViewWidget

SAM = "waraps/unit/subsurface/simulation/sam1"
LOLO = "waraps/unit/subsurface/simulation/lolo1"


class _Fleet(QObject):
    vehicleDiscovered = pyqtSignal(str)
    vehicleUpdated = pyqtSignal(str)
    # The live view listens to these too; these vehicles never go silent.
    vehicleExpired = pyqtSignal(str)
    vehicleReturned = pyqtSignal(str)
    vehicleHeartbeat = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self._states: dict[str, VehicleState] = {}

    def vehicleState(self, topic):
        return self._states.get(topic)

    def isActive(self, topic: str) -> bool:
        return True

    def move(self, topic, lon, lat):
        if topic not in self._states:
            self._states[topic] = VehicleState()
            self.vehicleDiscovered.emit(topic)
        state = self._states[topic]
        state.longitude, state.latitude, state.heading = 11.0 + lon, lat, 0.0
        self.vehicleUpdated.emit(topic)


@pytest.fixture
def fleet(qgis_app, monkeypatch):
    window = QMainWindow()
    window.show()
    monkeypatch.setattr(qgis.utils.iface, "mainWindow", lambda: window, raising=False)
    fleet = _Fleet()
    manager = FleetMapManager(fleet, None)
    yield fleet, manager
    manager.cleanup()
    window.close()


def _track(manager, topic):
    """(easting, is the current position) from the track line and the marker."""
    vehicle = manager._vehicles[topic]
    [marker] = list(vehicle.positionLayer.getFeatures())
    markerX = marker.geometry().asPoint().x()
    if vehicle.trackFid is None:
        return [(markerX - 11.0, True)]
    line = vehicle.trackLayer.getFeature(vehicle.trackFid).geometry().asPolyline()
    return [(point.x() - 11.0, point.x() == markerX) for point in line]


def _lineVertices(manager, topic):
    """Vertices of that vehicle's track line. One position is only the marker."""
    vehicle = manager._vehicles[topic]
    if vehicle.trackFid is None:
        return 0
    return len(vehicle.trackLayer.getFeature(vehicle.trackFid).geometry().asPolyline())


def test_a_vehicle_is_a_group_under_the_mother(fleet):
    states, manager = fleet
    states.move(SAM, 0.0, 59.0)

    mother = manager.findMother()
    assert mother.name() == "SMaRCVehicleLayer"
    [vehicle] = [child for child in mother.children() if child.name() == "sam1 (simulation)"]
    assert [child.name() for child in vehicle.children()] == ["Position marker", "Track"]
    for child in vehicle.children():
        layer = child.layer()
        assert layer.customProperty("skipMemoryLayersCheck")
        assert not layer.flags() & layer.LayerFlag.Removable


def test_a_repeated_position_still_updates_the_marker(fleet):
    states, manager = fleet
    states.move(SAM, 0.0, 59.0)
    state = states.vehicleState(SAM)
    state.heading = 45.0
    states.vehicleUpdated.emit(SAM)

    vehicle = manager._vehicles[SAM]
    feature = vehicle.positionLayer.getFeature(vehicle.positionFid)
    assert feature["heading"] == 45.0
    assert len(vehicle.points) == 1


def test_a_new_project_draws_the_marker_again(fleet):
    states, manager = fleet
    states.move(SAM, 0.0, 59.0)
    QgsProject.instance().clear()
    states.move(SAM, 1.0, 59.0)

    vehicle = manager._vehicles[SAM]
    assert vehicle.positionFid is not None
    assert len(list(vehicle.positionLayer.getFeatures())) == 1


def test_a_repeated_position_after_a_new_project_keeps_the_track(fleet):
    states, manager = fleet
    states.move(SAM, 0.0, 59.0)
    states.move(SAM, 1.0, 59.0)
    QgsProject.instance().clear()
    states.vehicleUpdated.emit(SAM)

    vehicle = manager._vehicles[SAM]
    line = vehicle.trackLayer.getFeature(vehicle.trackFid).geometry().asPolyline()
    assert len(line) == 2
    assert len(vehicle.points) == 2


def test_a_saved_project_does_not_grow_a_second_vehicle_group(fleet, tmp_path):
    states, manager = fleet
    states.move(SAM, 0.0, 59.0)
    path = tmp_path / "vehicles.qgz"
    assert QgsProject.instance().write(str(path))
    QgsProject.instance().clear()
    assert QgsProject.instance().read(str(path))
    states.move(SAM, 1.0, 59.0)

    names = [child.name() for child in manager.findMother().children()]
    assert names.count("sam1 (simulation)") == 1


def test_track_keeps_only_the_newest_positions(fleet):
    states, manager = fleet
    manager.setTrackLength(3)
    for lon in range(5):
        states.move(SAM, float(lon), 59.0)

    assert _track(manager, SAM) == [(2.0, False), (3.0, False), (4.0, True)]
    assert _lineVertices(manager, SAM) == 3


def test_lowering_the_length_trims_existing_tracks_and_zero_keeps_all(fleet):
    states, manager = fleet
    manager.setTrackLength(0)
    for lon in range(6):
        states.move(SAM, float(lon), 59.0)
    assert len(_track(manager, SAM)) == 6

    manager.setTrackLength(2)

    assert _track(manager, SAM) == [(4.0, False), (5.0, True)]
    assert _lineVertices(manager, SAM) == 2


def test_each_vehicle_has_its_own_limit(fleet):
    states, manager = fleet
    manager.setTrackLength(2)
    for lon in range(4):
        states.move(SAM, float(lon), 59.0)
    states.move(LOLO, 10.0, 58.0)

    assert [x for x, _ in _track(manager, SAM)] == [2.0, 3.0]
    assert _track(manager, LOLO) == [(10.0, True)]


def test_track_restarts_cleanly_after_clear(fleet):
    states, manager = fleet
    manager.setTrackLength(2)
    for lon in range(3):
        states.move(SAM, float(lon), 59.0)

    manager.clearAllVehicleMarkers()
    for lon in (7.0, 8.0, 9.0):
        states.move(SAM, lon, 59.0)

    assert _track(manager, SAM) == [(8.0, False), (9.0, True)]
    assert _lineVertices(manager, SAM) == 2


def _shown(manager, topic):
    return manager._vehicleGroup(topic).itemVisibilityChecked()


@pytest.mark.parametrize("how", ["project new", "project open", "layer removed"])
def test_an_unchecked_vehicle_stays_unchecked_when_its_group_is_made_again(
    qgis_app, fleet, tmp_path, how
):
    states, manager = fleet
    project = QgsProject.instance()
    states.move(SAM, 0.0, 59.0)
    states.move(LOLO, 10.0, 58.0)
    manager.onShowOnMapChanged(SAM, False)

    if how == "project new":
        project.clear()
    elif how == "project open":
        saved = str(tmp_path / "saved.qgz")
        assert project.write(saved)
        project.clear()
        assert project.read(saved)
    else:
        project.removeMapLayer(manager._vehicles[SAM].positionLayer.id())
    qgis_app.processEvents()
    states.move(SAM, 1.0, 59.0)
    states.move(LOLO, 11.0, 58.0)

    assert not _shown(manager, SAM)
    assert _shown(manager, LOLO)

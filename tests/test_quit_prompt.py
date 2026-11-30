from collections.abc import Iterator

import pytest
import qgis.utils
from qgis.core import QgsApplication, QgsProject, QgsVectorLayer
from qgis.gui import QgsRubberBand

from qgis.PyQt.QtCore import QObject, pyqtSignal
from qgis.PyQt.QtWidgets import QMainWindow

from src.context.FleetMapManager import FleetMapManager
from src.context.FleetState import VehicleState
from src.projectdirty import keepProjectDirtyFlag

LAYER = "SMaRCVehiclePositionLayer"


class _Fleet(QObject):
    vehicleDiscovered = pyqtSignal(str)
    vehicleUpdated = pyqtSignal(str)

    def __init__(self) -> None:
        super().__init__()
        self._states: dict[str, VehicleState] = {}

    def vehicleState(self, topic: str) -> VehicleState | None:
        return self._states.get(topic)

    def move(self, topic: str, lon: float, lat: float) -> None:
        if topic not in self._states:
            self._states[topic] = VehicleState()
            self.vehicleDiscovered.emit(topic)
        state = self._states[topic]
        state.longitude, state.latitude, state.heading = lon, lat, 0.0
        self.vehicleUpdated.emit(topic)


def _start(monkeypatch: pytest.MonkeyPatch) -> tuple[FleetMapManager, QMainWindow, _Fleet]:
    window = QMainWindow()
    window.show()
    monkeypatch.setattr(qgis.utils.iface, "mainWindow", lambda: window, raising=False)
    fleet = _Fleet()
    return FleetMapManager(fleet, None), window, fleet


@pytest.fixture
def appMarksChangedCanvasLayers(qgis_app: QgsApplication) -> Iterator[None]:
    """Mark the project changed whenever the canvas's layers change, as the QGIS app does."""
    canvas = qgis.utils.iface.mapCanvas()
    markDirty = lambda: QgsProject.instance().setDirty(True)
    canvas.layersChanged.connect(markDirty)
    yield
    canvas.layersChanged.disconnect(markDirty)


def test_adding_the_vehicle_layer_leaves_an_untouched_project_clean(qgis_app, monkeypatch):
    project = QgsProject.instance()
    project.setDirty(False)

    manager, window, _ = _start(monkeypatch)
    try:
        assert not project.isDirty()
        [layer] = project.mapLayersByName(LAYER)
        # QGIS skips its "temporary scratch layers will be lost" warning for this layer.
        assert layer.customProperty("skipMemoryLayersCheck")
    finally:
        manager.cleanup()
        window.close()


def test_an_already_changed_project_stays_changed(qgis_app, monkeypatch):
    project = QgsProject.instance()
    mine = QgsVectorLayer("point?crs=epsg:4326", "my own layer", "memory")
    project.addMapLayer(mine)
    # In the QGIS app the main window marks the project changed on that add.
    project.setDirty(True)

    manager, window, _ = _start(monkeypatch)
    try:
        assert project.isDirty()
    finally:
        manager.cleanup()
        project.removeMapLayer(mine.id())
        window.close()


@pytest.mark.parametrize("wasDirty", [False, True])
def test_keeping_the_flag_restores_it_whatever_the_block_did(qgis_app, wasDirty):
    project = QgsProject.instance()
    project.setDirty(wasDirty)

    with keepProjectDirtyFlag():
        project.setDirty(not wasDirty)

    assert project.isDirty() == wasDirty


def test_live_vehicles_leave_an_untouched_project_clean(
    qgis_app,
    monkeypatch,
    appMarksChangedCanvasLayers,
):
    project = QgsProject.instance()
    project.setDirty(False)

    manager, window, fleet = _start(monkeypatch)
    try:
        # The canvas picks up a new layer one event-loop turn after it is added.
        QgsApplication.processEvents()
        assert not project.isDirty()

        for lon in (11.0, 11.001, 11.002):
            fleet.move("waraps/unit/subsurface/simulation/sam1", lon, 59.0)
            fleet.move("waraps/unit/subsurface/simulation/lolo1", lon, 58.0)
        manager.onShowOnMapChanged("waraps/unit/subsurface/simulation/lolo1", False)
        manager.clearAllVehicleMarkers()
        QgsApplication.processEvents()
        assert not project.isDirty()
    finally:
        manager.cleanup()
        # The plugin's unload takes the track lines off the canvas; do the same here.
        scene = qgis.utils.iface.mapCanvas().scene()
        for item in scene.items():
            if isinstance(item, QgsRubberBand):
                scene.removeItem(item)
        window.close()


def test_unloading_after_qgis_cleared_the_project_leaves_no_layer(qgis_app, monkeypatch):
    # Project > Exit clears the project before plugins unload, which queues a rebuild.
    manager, window, _ = _start(monkeypatch)
    QgsProject.instance().clear()

    manager.cleanup()
    qgis_app.processEvents()

    assert not QgsProject.instance().mapLayersByName(LAYER)
    window.close()

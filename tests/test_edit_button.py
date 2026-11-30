"""The dock's edit button shows whether the active mission is in edit mode, whoever ended it."""

import json
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from qgis.core import QgsApplication, QgsProject

import src.context.FleetMapManager as fleet_map_module
from src.context.FleetContext import FleetContext
from src.domain.missionplan import GroupKind, MissionPlan
from src.mission.MissionContext import MissionContext
from src.ui.widgets.MissionControlDockWidget import MissionControlDockWidget


def _writeMission(tmp_path: Path, name: str) -> Path:
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps(MissionPlan(name=GroupKind.SEQ.value, description=name).toJson()))
    return path


@pytest.fixture
def dock(qgis_app: QgsApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A dock with two missions open, the second one active."""
    # The fleet's live layer waits for QGIS to finish starting, which never happens here.
    monkeypatch.setattr(fleet_map_module, "iface", SimpleNamespace(
        mainWindow=lambda: SimpleNamespace(isVisible=lambda: False),
        initializationCompleted=SimpleNamespace(connect=lambda slot: None),
    ))
    context = MissionContext()
    dock = MissionControlDockWidget(context, FleetContext())
    context.loadMissionFromFile(_writeMission(tmp_path, "first"))
    context.loadMissionFromFile(_writeMission(tmp_path, "second"))
    yield dock
    context.cleanup()


def _missionUuid(dock: MissionControlDockWidget, index: int) -> UUID:
    return dock.ui.missionPlanComboBox.itemData(index)


def test_the_button_starts_and_stops_editing(dock: MissionControlDockWidget) -> None:
    button = dock.ui.buttonEditMissionPlan
    doc = dock._missionContext.activeDocument()

    button.click()
    assert button.isChecked()
    assert doc.layerBridge.waypointLayer.isEditable()

    # Nothing changed, so no commit prompt.
    button.click()
    assert not button.isChecked()
    assert not doc.layerBridge.waypointLayer.isEditable()


def test_the_button_is_unchecked_when_the_layer_being_edited_is_deleted(dock: MissionControlDockWidget) -> None:
    button = dock.ui.buttonEditMissionPlan
    doc = dock._missionContext.activeDocument()
    button.click()

    QgsProject.instance().removeMapLayer(doc.layerBridge.waypointLayer.id())

    assert not button.isChecked()
    # The mission can be edited again from the button.
    button.click()
    assert doc.layerBridge.waypointLayer.isEditable()


def test_the_button_is_unchecked_when_another_mission_becomes_active(dock: MissionControlDockWidget) -> None:
    button = dock.ui.buttonEditMissionPlan
    button.click()

    dock._missionContext.changeActiveMission(_missionUuid(dock, 0))

    assert not button.isChecked()

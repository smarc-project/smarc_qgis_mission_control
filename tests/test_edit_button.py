"""The dock's edit button shows whether the active mission is in edit mode, whoever ended it."""

import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from qgis.core import QgsApplication, QgsProject
from qgis.gui import QgsMessageBar

import src.context.FleetMapManager as fleet_map_module
import src.ui.widgets.MissionControlDockWidget as dock_module
from src.context.FleetContext import FleetContext
from src.domain.missionplan import GroupKind, MissionPlan
from src.mission.MissionContext import MissionContext
from src.ui.widgets.MissionControlDockWidget import MissionControlDockWidget


def _writeMission(tmp_path: Path, name: str) -> Path:
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps(MissionPlan(name=GroupKind.SEQ.value, description=name).toJson()))
    return path


@pytest.fixture
def missionContext(qgis_app: QgsApplication) -> Iterator[MissionContext]:
    context = MissionContext()
    yield context
    context.cleanup()


@pytest.fixture
def dock(
    missionContext: MissionContext,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> MissionControlDockWidget:
    """A dock with two missions open, the second one active."""
    # The fleet's live layer waits for QGIS to finish starting, which never happens here.
    monkeypatch.setattr(fleet_map_module, "iface", SimpleNamespace(
        mainWindow=lambda: SimpleNamespace(isVisible=lambda: False),
        initializationCompleted=SimpleNamespace(connect=lambda slot: None),
    ))
    # The dock shows vehicle health on QGIS's message bar.
    bar = QgsMessageBar()
    monkeypatch.setattr(dock_module, "iface", SimpleNamespace(messageBar=lambda: bar))
    dock = MissionControlDockWidget(missionContext, FleetContext())
    missionContext.loadMissionFromFile(_writeMission(tmp_path, "first"))
    missionContext.loadMissionFromFile(_writeMission(tmp_path, "second"))
    return dock


def test_the_button_starts_and_stops_editing(
    dock: MissionControlDockWidget,
    missionContext: MissionContext,
) -> None:
    button = dock.ui.buttonEditMissionPlan
    doc = missionContext.activeDocument()

    button.click()
    assert button.isChecked()
    assert doc.layerBridge.waypointLayer.isEditable()

    # Nothing changed, so no commit prompt.
    button.click()
    assert not button.isChecked()
    assert not doc.layerBridge.waypointLayer.isEditable()


def test_the_button_is_unchecked_when_the_layer_being_edited_is_deleted(
    dock: MissionControlDockWidget,
    missionContext: MissionContext,
) -> None:
    button = dock.ui.buttonEditMissionPlan
    doc = missionContext.activeDocument()
    button.click()

    QgsProject.instance().removeMapLayer(doc.layerBridge.waypointLayer.id())

    assert not button.isChecked()
    # The mission closes on the next turn and the other one becomes active. It can be
    # edited from the button.
    QgsApplication.processEvents()
    other = missionContext.activeDocument()
    assert other is not None and other is not doc
    button.click()
    assert other.layerBridge.waypointLayer.isEditable()


def test_another_mission_cannot_become_active_while_one_is_being_edited(
    dock: MissionControlDockWidget,
    missionContext: MissionContext,
) -> None:
    # Only a stop through the button asks whether to commit or discard the pending edits.
    button = dock.ui.buttonEditMissionPlan
    doc = missionContext.activeDocument()
    button.click()
    doc.addGroup(GroupKind.SEQ)

    with pytest.raises(RuntimeError, match="Stop editing"):
        missionContext.changeActiveMission(dock.ui.missionPlanComboBox.itemData(0))

    assert missionContext.activeDocument() is doc
    assert button.isChecked()
    assert doc.layerBridge.waypointLayer.isEditable()
    assert doc.isModified()

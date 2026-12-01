"""Opening a mission that is already open switches to it instead of opening it twice."""

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from qgis.core import QgsApplication

from qgis.PyQt.QtWidgets import QDialog, QFileDialog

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
    monkeypatch: pytest.MonkeyPatch,
) -> MissionControlDockWidget:
    # The fleet's live layer waits for QGIS to finish starting, which never happens here.
    monkeypatch.setattr(fleet_map_module, "iface", SimpleNamespace(
        mainWindow=lambda: SimpleNamespace(isVisible=lambda: False),
        initializationCompleted=SimpleNamespace(connect=lambda slot: None),
    ))
    return MissionControlDockWidget(missionContext, FleetContext())


@pytest.fixture
def openFromDialog(
    dock: MissionControlDockWidget,
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[[Path], list[str]]:
    """Open a file through the dock's Open button; return the messages the dock showed."""
    messages: list[str] = []
    bar = SimpleNamespace(pushInfo=lambda title, text: messages.append(text))
    monkeypatch.setattr(dock_module, "iface", SimpleNamespace(messageBar=lambda: bar))

    def openFile(path: Path) -> list[str]:
        # The real dialog, answered as if the user picked the file.
        monkeypatch.setattr(QFileDialog, "exec", lambda dialog: QDialog.Accepted)
        monkeypatch.setattr(QFileDialog, "selectedFiles", lambda dialog: [str(path)])
        dock.onOpenMissionPlan()
        return messages

    return openFile


def test_opening_the_active_mission_again_keeps_the_open_one(
    dock: MissionControlDockWidget,
    missionContext: MissionContext,
    openFromDialog: Callable[[Path], list[str]],
    tmp_path: Path,
) -> None:
    path = _writeMission(tmp_path, "survey")
    openFromDialog(path)
    opened = missionContext.activeDocument()

    messages = openFromDialog(path)

    assert missionContext.activeDocument() is opened
    assert dock.ui.missionPlanComboBox.count() == 1
    assert messages == ['Mission "survey" is already open, so the file was not loaded.']


def test_opening_another_open_mission_again_switches_to_it(
    dock: MissionControlDockWidget,
    missionContext: MissionContext,
    tmp_path: Path,
) -> None:
    firstPath = _writeMission(tmp_path, "first")
    missionContext.loadMissionFromFile(firstPath)
    first = missionContext.activeDocument()
    missionContext.loadMissionFromFile(_writeMission(tmp_path, "second"))
    second = missionContext.activeDocument()

    assert not missionContext.loadMissionFromFile(firstPath)

    combo = dock.ui.missionPlanComboBox
    assert missionContext.activeDocument() is first
    assert combo.count() == 2
    assert combo.currentText() == "first"
    # Only the active mission's signals reach the context.
    editModes: list[bool] = []
    missionContext.editModeChanged.connect(editModes.append)
    first.editModeChanged.emit(True)
    second.editModeChanged.emit(True)
    assert editModes == [True]

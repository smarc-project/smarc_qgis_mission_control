"""A commit is the save: the mission file follows every commit, and opening a mission
leaves the project unchanged."""

import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from qgis.core import QgsApplication, QgsProject

import src.mission.MissionContext as context_module
from src.domain.missionplan import GroupKind, MissionPlan
from src.mission.MissionContext import MissionContext
from src.mission.MissionDocument import MissionDocument


def _missionFile(tmp_path: Path, name: str = "survey") -> Path:
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps(MissionPlan(name=GroupKind.SEQ.value, description=name).toJson()))
    return path


@pytest.fixture
def context(qgis_app: QgsApplication) -> Iterator[MissionContext]:
    context = MissionContext()
    yield context
    context.cleanup()


def _open(context: MissionContext, path: Path) -> MissionDocument:
    loaded: list[MissionDocument] = []
    context.missionLoaded.connect(loaded.append)
    assert context.loadMissionFromFile(path)
    context.missionLoaded.disconnect(loaded.append)
    # The dock's mission list makes a loaded mission the active one.
    context.changeActiveMission(loaded[0].plan.uuid)
    return loaded[0]


def _addGroup(doc: MissionDocument) -> None:
    doc.startEditing()
    doc.addGroup(GroupKind.CONC)


def _groupsInFile(path: Path) -> int:
    return len(MissionPlan.fromJson(json.loads(path.read_text())).tasks)


def test_committing_writes_the_mission_file(context, tmp_path: Path):
    path = _missionFile(tmp_path)
    doc = _open(context, path)
    _addGroup(doc)
    assert _groupsInFile(path) == 0

    doc.stopEditing(commit=True)

    assert json.loads(path.read_text()) == doc.plan.toJson()
    assert _groupsInFile(path) == 1


def test_discarding_leaves_the_mission_file_as_it_was(context, tmp_path: Path):
    path = _missionFile(tmp_path)
    before = path.read_text()
    doc = _open(context, path)
    _addGroup(doc)

    doc.stopEditing(commit=False)

    assert path.read_text() == before


def test_saving_layer_edits_from_qgis_writes_the_mission_file_too(context, tmp_path: Path):
    path = _missionFile(tmp_path)
    doc = _open(context, path)
    _addGroup(doc)

    # QGIS's Save Layer Edits: commits and stays in edit mode, without our edit button.
    assert doc.layerBridge.waypointLayer.commitChanges(False)

    assert _groupsInFile(path) == 1
    doc.stopEditing(commit=False)


def test_saving_as_moves_the_mission_to_the_new_file(context, tmp_path: Path):
    path = _missionFile(tmp_path)
    before = path.read_text()
    doc = _open(context, path)
    copy = tmp_path / "survey-2.json"

    assert context.saveActiveMissionAs(copy)

    assert doc.path == copy
    assert json.loads(copy.read_text()) == doc.plan.toJson()
    _addGroup(doc)
    doc.stopEditing(commit=True)
    assert _groupsInFile(copy) == 1
    assert path.read_text() == before


def test_a_file_that_cannot_be_written_keeps_the_mission_and_says_so(
    context, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    messages: list[str] = []
    bar = SimpleNamespace(pushCritical=lambda title, text: messages.append(text))
    monkeypatch.setattr(context_module.iface, "messageBar", lambda: bar, raising=False)
    path = _missionFile(tmp_path)
    doc = _open(context, path)

    assert not context.saveActiveMissionAs(tmp_path / "missing-folder" / "survey.json")

    assert doc.path == path
    assert len(messages) == 1
    assert "missing-folder" in messages[0]
    assert "Save As" in messages[0]


def test_a_new_mission_that_cannot_be_written_opens_nothing_and_says_so(
    context, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    messages: list[str] = []
    bar = SimpleNamespace(pushCritical=lambda title, text: messages.append(text))
    monkeypatch.setattr(context_module.iface, "messageBar", lambda: bar, raising=False)

    context.newMission("survey", tmp_path / "missing-folder" / "survey.json")

    assert context._missionDocuments == {}
    assert len(messages) == 1
    # No mission is open, so Save As is off: the message must not point at it.
    assert "Save As" not in messages[0]


@pytest.fixture
def warnings(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    messages: list[str] = []
    bar = SimpleNamespace(pushWarning=lambda title, text: messages.append(text))
    monkeypatch.setattr(context_module.iface, "messageBar", lambda: bar, raising=False)
    return messages


def test_saving_as_while_editing_writes_the_edits_to_the_new_file_only(context, tmp_path: Path):
    path = _missionFile(tmp_path)
    before = path.read_text()
    doc = _open(context, path)
    _addGroup(doc)
    copy = tmp_path / "survey-2.json"

    assert context.saveActiveMissionAs(copy)

    assert _groupsInFile(copy) == 1
    assert path.read_text() == before
    assert doc.path == copy
    assert not doc.layerBridge.waypointLayer.isEditable()


def test_saving_as_while_editing_that_fails_keeps_editing(
    context, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
):
    bar = SimpleNamespace(pushCritical=lambda title, text: None)
    monkeypatch.setattr(context_module.iface, "messageBar", lambda: bar, raising=False)
    path = _missionFile(tmp_path)
    before = path.read_text()
    doc = _open(context, path)
    _addGroup(doc)

    assert not context.saveActiveMissionAs(tmp_path / "missing-folder" / "survey.json")

    assert doc.path == path
    assert doc.isModified()
    assert path.read_text() == before
    doc.stopEditing(commit=False)


def test_saving_as_onto_another_open_missions_file_writes_nothing(context, tmp_path: Path, warnings):
    other = _missionFile(tmp_path, "other")
    before = other.read_text()
    _open(context, other)
    doc = _open(context, _missionFile(tmp_path))

    assert not context.saveActiveMissionAs(other)

    assert other.read_text() == before
    assert doc.path == tmp_path / "survey.json"
    assert len(warnings) == 1


def test_opening_a_mission_leaves_an_unchanged_project_unchanged(context, tmp_path: Path):
    QgsProject.instance().setDirty(False)

    _open(context, _missionFile(tmp_path, "a"))
    _open(context, _missionFile(tmp_path, "b"))
    QgsApplication.processEvents()

    assert not QgsProject.instance().isDirty()


def test_opening_a_mission_leaves_a_changed_project_changed(context, tmp_path: Path):
    QgsProject.instance().setDirty(True)

    _open(context, _missionFile(tmp_path))

    assert QgsProject.instance().isDirty()

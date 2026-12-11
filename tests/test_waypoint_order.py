import json
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

import pytest
import qgis.utils
from qgis.gui import QgsMapToolPan

from qgis.PyQt.QtCore import QItemSelection, QItemSelectionModel
from qgis.PyQt.QtWidgets import QToolButton

from src.domain.missionplan import MissionPlan
from src.domain.tasks import MovePathTask
from src.domain.waypoints import GeoPoint
from src.mission.MissionContext import MissionContext
from src.mission.MissionDocument import MissionDocument
from src.ui.widgets.WaypointTableWidget import WaypointTableWidget


def _open(tmp_path: Path) -> tuple[MissionDocument, WaypointTableWidget, MovePathTask]:
    """A path task with waypoints a, b, c, d, bound to its table in edit mode."""
    task = MovePathTask(description="survey", uuid=uuid4(), waypoints=[
        GeoPoint(latitude=lat, longitude=18.07, uuid=uuid4())
        for lat in (59.30, 59.31, 59.32, 59.33)])
    plan = MissionPlan(name="seq", description="out", tasks=[task])
    path = tmp_path / "mission.json"
    path.write_text(json.dumps(plan.toJson()))
    context = MissionContext()
    context.loadMissionFromFile(path)
    context.changeActiveMission(plan.uuid)
    doc = context.activeDocument()
    doc.startEditing()
    table = WaypointTableWidget(MovePathTask, "waypoints", GeoPoint, context)
    table.bind(doc, task.uuid)
    table.onEditModeChanged(True)
    return doc, table, doc.plan.tasks[0]


def _select(table: WaypointTableWidget, rows: list[int]) -> None:
    model = table.ui.waypointTable.model()
    selection = QItemSelection()
    for row in rows:
        selection.select(model.index(row, 0), model.index(row, 0))
    table.ui.waypointTable.selectionModel().select(
        selection, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)


def _tracks(doc: MissionDocument) -> set[tuple[str, str]]:
    layer = doc.layerBridge.tracks._layer
    return {(feat["from-waypoint-uuid"], feat["to-waypoint-uuid"]) for feat in layer.getFeatures()}


def _consecutive(waypoints: list[GeoPoint]) -> set[tuple[str, str]]:
    return {(str(a.uuid), str(b.uuid)) for a, b in zip(waypoints, waypoints[1:])}


def test_up_and_down_change_the_order_and_the_track(qgis_app, tmp_path: Path):
    doc, table, task = _open(tmp_path)
    a, b, c, d = task.waypoints
    up, down = table.ui.buttonMoveWaypointUp, table.ui.buttonMoveWaypointDown

    _select(table, [1])
    assert up.isEnabled() and down.isEnabled()
    up.click()
    assert task.waypoints == [b, a, c, d]
    assert [table._model.item(row) for row in range(4)] == [b, a, c, d]
    assert _tracks(doc) == _consecutive(task.waypoints)
    # The selection follows the waypoint, and it can't go higher than the top.
    assert table._selectedRows() == [0]
    assert not up.isEnabled()

    down.click()
    down.click()
    down.click()
    assert task.waypoints == [a, c, d, b]
    assert _tracks(doc) == _consecutive(task.waypoints)
    assert table._selectedRows() == [3]
    assert not down.isEnabled()


def test_a_selected_block_moves_together(qgis_app, tmp_path: Path):
    doc, table, task = _open(tmp_path)
    a, b, c, d = task.waypoints

    _select(table, [1, 2])
    table.ui.buttonMoveWaypointDown.click()
    assert task.waypoints == [a, d, b, c]
    assert table._selectedRows() == [2, 3]
    assert not table.ui.buttonMoveWaypointDown.isEnabled()

    # Rows that are not next to each other each move one step.
    _select(table, [1, 3])
    table.ui.buttonMoveWaypointUp.click()
    assert task.waypoints == [d, a, c, b]
    assert table._selectedRows() == [0, 2]
    assert _tracks(doc) == _consecutive(task.waypoints)


def test_one_undo_puts_the_order_back(qgis_app, tmp_path: Path):
    doc, table, task = _open(tmp_path)
    before = list(task.waypoints)
    stack = doc.layerBridge.waypointLayer.undoStack()

    _select(table, [2, 3])
    table.ui.buttonMoveWaypointUp.click()
    assert task.waypoints != before

    stack.undo()
    assert task.waypoints == before
    assert [table._model.item(row) for row in range(4)] == before
    assert _tracks(doc) == _consecutive(before)

    stack.redo()
    assert task.waypoints == [before[0], before[2], before[3], before[1]]
    assert _tracks(doc) == _consecutive(task.waypoints)


def test_the_buttons_need_a_selection_with_room_to_move(qgis_app, tmp_path: Path):
    doc, table, task = _open(tmp_path)
    up, down = table.ui.buttonMoveWaypointUp, table.ui.buttonMoveWaypointDown
    assert not up.isEnabled() and not down.isEnabled()

    _select(table, [3])
    assert up.isEnabled() and not down.isEnabled()

    # A waypoint added below the selected one gives it room to move down.
    doc.addWaypoint(task.uuid, task.description, 59.34, 18.07)
    assert down.isEnabled()


def test_a_move_off_the_end_raises_and_changes_nothing(qgis_app, tmp_path: Path):
    doc, table, task = _open(tmp_path)
    before = list(task.waypoints)
    stack = doc.layerBridge.waypointLayer.undoStack()
    count = stack.count()

    with pytest.raises(ValueError):
        doc.reorderWaypoints(task.uuid, "waypoints", [1, 0], -1)
    with pytest.raises(ValueError):
        doc.reorderWaypoints(task.uuid, "waypoints", [1], 0)

    assert task.waypoints == before
    assert stack.count() == count


# Move works on one waypoint, Rotate on two or more.
@pytest.mark.parametrize("button, rows", [
    (lambda table: table.ui.buttonMoveWaypoint, [1]),
    (lambda table: table.ui.buttonRotateWaypoints, [1, 2]),
], ids=["move", "rotate"])
def test_a_reorder_keeps_the_map_tool_on(
        qgis_app,
        tmp_path: Path,
        button: Callable[[WaypointTableWidget], QToolButton],
        rows: list[int]) -> None:
    _, table, _ = _open(tmp_path)
    canvas = qgis.utils.iface.mapCanvas()
    canvas.setMapTool(QgsMapToolPan(canvas))
    _select(table, rows)
    action = button(table).defaultAction()
    action.setChecked(True)
    tool = canvas.mapTool()

    selectionChanges = []
    table.ui.waypointTable.selectionModel().selectionChanged.connect(
        lambda selected, deselected: selectionChanges.append(selected))

    # The rows move with their selection, so the tools see no new selection and stay on.
    table.ui.buttonMoveWaypointUp.click()

    assert selectionChanges == []
    assert table._selectedRows() == [row - 1 for row in rows]
    assert action.isChecked()
    assert canvas.mapTool() is tool
    action.setChecked(False)

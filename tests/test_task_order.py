import json
from pathlib import Path
from uuid import uuid4

import pytest

from qgis.PyQt.QtCore import QItemSelection, QItemSelectionModel, QModelIndex

from src.domain.missionplan import GroupKind, MissionNode, MissionPlan, TaskGroup
from src.domain.taskspatial import iterTaskRouteWaypoints
from src.domain.tasks import MoveToTask
from src.domain.waypoints import GeoPoint
from src.mission.MissionContext import MissionContext
from src.mission.MissionDocument import MissionDocument
from src.ui.widgets.MissionPlanWidget import MissionPlanWidget


def _move_to(description: str, latitude: float) -> MoveToTask:
    return MoveToTask(description=description, uuid=uuid4(),
                      waypoint=GeoPoint(latitude=latitude, longitude=18.07, uuid=uuid4()))


def _open(qgis_app, tmp_path: Path) -> tuple[MissionPlanWidget, MissionDocument]:
    """A sequence of first, a concurrent group of left and right, and last, in edit mode."""
    together = TaskGroup(kind=GroupKind.CONC, description="together", children=[
        _move_to("left", 59.31), _move_to("right", 59.32)])
    plan = MissionPlan(name=GroupKind.SEQ.value, description="out", tasks=[
        _move_to("first", 59.30), together, _move_to("last", 59.33)])
    path = tmp_path / "mission.json"
    path.write_text(json.dumps(plan.toJson()))
    context = MissionContext()
    widget = MissionPlanWidget(context)
    context.activeMissionChanged.connect(widget.onActiveMissionChanged)
    context.loadMissionFromFile(path)
    context.changeActiveMission(plan.uuid)
    doc = context.activeDocument()
    widget.show()
    doc.startEditing()
    qgis_app.processEvents()
    return widget, doc


def _index(widget: MissionPlanWidget, node: MissionNode | MissionPlan) -> QModelIndex:
    return widget.taskListModel.indexOf(node)


def _click(widget: MissionPlanWidget, node: MissionNode | MissionPlan) -> None:
    """Select a row the way a click does: it becomes current, and a group takes its children."""
    widget.ui.taskList.setCurrentIndex(_index(widget, node))


def _descriptions(nodes: list[MissionNode]) -> list[str]:
    return [node.description for node in nodes]


def _rows(widget: MissionPlanWidget, parent: QModelIndex) -> list[str]:
    model = widget.taskListModel
    return [model.data(model.index(row, 0, parent)) for row in range(model.rowCount(parent))]


def _tracks(doc: MissionDocument) -> set[tuple[str, str]]:
    layer = doc.layerBridge.tracks._layer
    return {(feat["from-waypoint-uuid"], feat["to-waypoint-uuid"]) for feat in layer.getFeatures()}


def _route(plan: MissionPlan) -> set[tuple[str, str]]:
    """The legs between consecutive waypoints of the leaves, in leaf order."""
    waypoints = [waypoint for task in plan.leaves() for waypoint in iterTaskRouteWaypoints(task)]
    return {(str(a.uuid), str(b.uuid)) for a, b in zip(waypoints, waypoints[1:])}


def test_up_and_down_move_a_task_at_the_root(qgis_app, tmp_path: Path):
    widget, doc = _open(qgis_app, tmp_path)
    first, together, last = doc.plan.tasks
    up, down = widget.ui.buttonMoveTaskUp, widget.ui.buttonMoveTaskDown
    root = _index(widget, doc.plan)

    _click(widget, last)
    assert up.isEnabled() and not down.isEnabled()
    up.click()
    assert doc.plan.tasks == [first, last, together]
    assert _rows(widget, root) == ["first", "last", "together"]
    assert _tracks(doc) == _route(doc.plan)

    up.click()
    assert doc.plan.tasks == [last, first, together]
    assert widget.taskListModel.node(widget.ui.taskList.currentIndex()) is last
    assert not up.isEnabled() and down.isEnabled()

    down.click()
    down.click()
    assert doc.plan.tasks == [first, together, last]
    assert _tracks(doc) == _route(doc.plan)
    assert up.isEnabled() and not down.isEnabled()


def test_a_group_moves_with_its_children(qgis_app, tmp_path: Path):
    widget, doc = _open(qgis_app, tmp_path)
    first, together, last = doc.plan.tasks
    left, right = together.children

    _click(widget, together)
    widget.ui.buttonMoveTaskUp.click()

    assert doc.plan.tasks == [together, first, last]
    assert together.children == [left, right]
    group = _index(widget, together)
    assert group.row() == 0
    assert _rows(widget, group) == ["left", "right"]
    assert widget.ui.taskList.isExpanded(group)
    assert _descriptions(doc.plan.leaves()) == ["left", "right", "first", "last"]
    assert _tracks(doc) == _route(doc.plan)
    assert not widget.ui.buttonMoveTaskUp.isEnabled()
    assert widget.ui.buttonMoveTaskDown.isEnabled()


def test_a_task_inside_a_group_stays_in_it(qgis_app, tmp_path: Path):
    widget, doc = _open(qgis_app, tmp_path)
    first, together, last = doc.plan.tasks
    left, right = together.children
    up, down = widget.ui.buttonMoveTaskUp, widget.ui.buttonMoveTaskDown

    # right is the last in its group, so down would take it out of the group.
    _click(widget, right)
    assert up.isEnabled() and not down.isEnabled()
    with pytest.raises(ValueError):
        doc.reorderNode(right.uuid, 1)

    up.click()
    assert together.children == [right, left]
    assert doc.plan.tasks == [first, together, last]
    assert _rows(widget, _index(widget, together)) == ["right", "left"]
    assert _tracks(doc) == _route(doc.plan)
    assert not up.isEnabled() and down.isEnabled()


def test_one_undo_puts_the_order_back(qgis_app, tmp_path: Path):
    widget, doc = _open(qgis_app, tmp_path)
    before = list(doc.plan.tasks)
    first, together, last = before
    stack = doc.layerBridge.waypointLayer.undoStack()
    count = stack.count()

    _click(widget, first)
    widget.ui.buttonMoveTaskDown.click()
    assert doc.plan.tasks == [together, first, last]
    assert stack.count() == count + 1
    assert stack.undoText() == "Move task move-to (first) down"

    stack.undo()
    assert doc.plan.tasks == before
    assert _rows(widget, _index(widget, doc.plan)) == ["first", "together", "last"]
    assert _tracks(doc) == _route(doc.plan)

    stack.redo()
    assert doc.plan.tasks == [together, first, last]
    assert _tracks(doc) == _route(doc.plan)


def test_a_move_marks_the_mission_modified_and_discard_rolls_it_back(qgis_app, tmp_path: Path):
    widget, doc = _open(qgis_app, tmp_path)
    before = list(doc.plan.tasks)
    assert not doc.isModified()

    doc.reorderNode(before[1].uuid, 1)
    assert doc.isModified()

    doc.stopEditing(False)
    assert doc.plan.tasks == before
    assert _rows(widget, _index(widget, doc.plan)) == ["first", "together", "last"]


def test_the_current_row_and_its_editor_survive_a_move(qgis_app, tmp_path: Path):
    widget, doc = _open(qgis_app, tmp_path)
    first, together, last = doc.plan.tasks
    _click(widget, last)
    qgis_app.processEvents()
    stack = widget.ui.taskEditorStack
    editor = stack.currentWidget()
    assert stack.isVisible() and editor is widget.taskEditors[last.type]

    resets: list[tuple] = []
    selectionChanges: list[tuple] = []
    binds: list[tuple] = []
    widget.taskListModel.modelReset.connect(lambda: resets.append(()))
    widget.ui.taskList.selectionModel().selectionChanged.connect(
        lambda *args: selectionChanges.append(args))
    editor.bind = lambda *args: binds.append(args)

    widget.ui.buttonMoveTaskUp.click()
    qgis_app.processEvents()

    assert doc.plan.tasks == [first, last, together]
    assert widget.taskListModel.node(widget.ui.taskList.currentIndex()) is last
    selected = widget.ui.taskList.selectionModel().selectedRows()
    assert [widget.taskListModel.node(index) for index in selected] == [last]
    # The editor stays open on the same task and is never rebound.
    assert resets == [] and selectionChanges == [] and binds == []
    assert stack.isVisible() and stack.currentWidget() is editor


def test_the_buttons_need_one_node_with_room_to_move(qgis_app, tmp_path: Path):
    widget, doc = _open(qgis_app, tmp_path)
    first, together, last = doc.plan.tasks
    up, down = widget.ui.buttonMoveTaskUp, widget.ui.buttonMoveTaskDown
    assert not up.isEnabled() and not down.isEnabled()

    # The plan row has no siblings to move among.
    _click(widget, doc.plan)
    assert not up.isEnabled() and not down.isEnabled()

    # A group and its children are one node.
    _click(widget, together)
    assert len(widget.ui.taskList.selectionModel().selectedRows()) == 3
    assert up.isEnabled() and down.isEnabled()

    # Two nodes picked by hand are not.
    _click(widget, first)
    selection = QItemSelection()
    for node in (first, last):
        selection.select(_index(widget, node), _index(widget, node))
    widget.ui.taskList.selectionModel().select(
        selection, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
    assert not up.isEnabled() and not down.isEnabled()


def test_a_move_off_the_end_raises_and_changes_nothing(qgis_app, tmp_path: Path):
    widget, doc = _open(qgis_app, tmp_path)
    before = list(doc.plan.tasks)
    first, together, last = before
    stack = doc.layerBridge.waypointLayer.undoStack()
    count = stack.count()

    with pytest.raises(ValueError):
        doc.reorderNode(first.uuid, -1)
    with pytest.raises(ValueError):
        doc.reorderNode(first.uuid, 3)
    with pytest.raises(ValueError):
        doc.reorderNode(together.uuid, 0)
    with pytest.raises(ValueError):
        doc.reorderNode(uuid4(), 1)

    assert doc.plan.tasks == before
    assert stack.count() == count
    assert not doc.isModified()

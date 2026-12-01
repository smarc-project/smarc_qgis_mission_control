from typing import Type
from uuid import UUID

from qgis.core import QgsApplication

from qgis.PyQt.QtCore import (
    QItemSelection,
    QItemSelectionModel,
    Qt,
    pyqtSignal,
    pyqtSlot,
)
from qgis.PyQt.QtWidgets import QAbstractItemDelegate, QAction, QHeaderView, QWidget

from ...domain.tasks import Task
from ...domain.waypoints import Waypoint
from ...mission.MissionContext import MissionContext
from ...mission.MissionDocument import MissionDocument
from ...model.WaypointListModel import WaypointListModel
from ..generated.WaypointTableWidgetUi import Ui_WaypointTableWidget

__all__ = ['WaypointTableWidget']

class WaypointTableWidget(QWidget):
    _taskCls: Type[Task]
    _model: WaypointListModel
    _moveWaypointAction: QAction
    _rotateWaypointsAction: QAction

    addWaypointRequested = pyqtSignal(QAction, int, UUID, str, bool)
    selectLocationRequested = pyqtSignal(QAction, UUID, bool)
    rotateWaypointsRequested = pyqtSignal(QAction, list, bool) # list[UUID]

    def __init__(self, taskCls: Type[Task], fieldName: str, waypointCls: Type[Waypoint],
                 missionContext: MissionContext, parent: QWidget|None = None):
        super().__init__(parent)

        self._taskCls = taskCls
        self._fieldName = fieldName
        self._missionContext = missionContext
        # The waypoint the map tool moves while "Move Waypoint" is pressed.
        self._movingUuid: UUID | None = None

        schema = waypointCls.schema()
        self._model = WaypointListModel(schema, longHeaders = False)

        self.ui = Ui_WaypointTableWidget()
        self.ui.setupUi(self)

        self.setup()

    def setup(self):
        # Model setup
        self.ui.waypointTable.setModel(self._model)
        self.ui.waypointTable.selectionModel().selectionChanged.connect(
            self.onWaypointSelectionChanged)

        # Respect edit mode
        self._missionContext.editModeChanged.connect(
            self.onEditModeChanged
        )
        # Make sure any pending changes are submitted
        self._missionContext.editingAboutToFinish.connect(self.onEditingAboutToFinish)

        # Handling of the waypoint map tools
        self.addWaypointRequested.connect(
            self._missionContext.mapManager.onAddWaypointRequested
        )
        self.selectLocationRequested.connect(
            self._missionContext.mapManager.onSelectLocationRequested
        )
        self.rotateWaypointsRequested.connect(
            self._missionContext.mapManager.onRotateWaypointsRequested
        )

        # Waypoint Table
        self.ui.waypointTable.horizontalHeader().setSectionResizeMode(
            QHeaderView.Stretch
        )
        self.ui.waypointTable.verticalHeader().setSectionResizeMode(
            QHeaderView.Fixed
        )
        self.ui.waypointTable.verticalHeader().setDefaultAlignment(
            Qt.AlignRight
        )

        # Button "Add Waypoint"
        addWaypointAction = QAction(
            QgsApplication.getThemeIcon("symbologyAdd.svg"),
            "..."
        )
        addWaypointAction.setCheckable(self.ui.buttonAddWaypoint.isCheckable())
        addWaypointAction.toggled.connect(self.onAddWaypointToggled)
        self.ui.buttonAddWaypoint.setDefaultAction(addWaypointAction)

        # Button "Remove Waypoint"
        self.ui.buttonRemoveWaypoint.setIcon(
            QgsApplication.getThemeIcon('symbologyRemove.svg')
        )
        self.ui.buttonRemoveWaypoint.clicked.connect(self.onRemoveWaypointClicked)
        # Button "Move Waypoint": the next map click moves the selected waypoint there.
        self._moveWaypointAction = moveWaypointAction = QAction(
            QgsApplication.getThemeIcon('mActionPanTo.svg'),
            "Move Waypoint"
        )
        moveWaypointAction.setCheckable(True)
        moveWaypointAction.setToolTip(
            "Click on the map to move the selected waypoint there. Right-click to stop.")
        moveWaypointAction.toggled.connect(self.onSelectLocationToggled)
        # The button takes its enabled state from this action, so the action is what gets disabled.
        moveWaypointAction.setEnabled(False)
        self.ui.buttonMoveWaypoint.setDefaultAction(moveWaypointAction)
        # Button "Rotate Waypoints": turns the waypoints around their centre on the map.
        self._rotateWaypointsAction = rotateWaypointsAction = QAction(
            QgsApplication.getThemeIcon('mActionRotatePointSymbols.svg'),
            "Rotate Waypoints"
        )
        rotateWaypointsAction.setToolTip(
            "Rotate the selected waypoints, or all of this task's, on the map: "
            "click, move the mouse to turn them around their centre, click again to drop. "
            "Right-click or Esc cancels.")
        rotateWaypointsAction.setCheckable(True)
        rotateWaypointsAction.toggled.connect(self.onRotateWaypointsToggled)
        rotateWaypointsAction.setEnabled(False)
        self.ui.buttonRotateWaypoints.setDefaultAction(rotateWaypointsAction)
        # Waypoints come and go without a selection change.
        for signal in (self._model.rowsInserted, self._model.rowsRemoved, self._model.modelReset):
            signal.connect(self._refreshRotateEnabled)
        # Button "Move Up"
        self.ui.buttonMoveWaypointUp.setIcon(
            QgsApplication.getThemeIcon('mActionArrowUp.svg')
        )
        self.ui.buttonMoveWaypointUp.clicked.connect(lambda: self._reorderSelectedWaypoints(-1))
        # Button "Move Down"
        self.ui.buttonMoveWaypointDown.setIcon(
            QgsApplication.getThemeIcon('mActionArrowDown.svg')
        )
        self.ui.buttonMoveWaypointDown.clicked.connect(lambda: self._reorderSelectedWaypoints(1))
        # Waypoints come and go without a selection change, and that changes where the
        # selected ones can move.
        for signal in (self._model.rowsInserted, self._model.rowsRemoved, self._model.modelReset):
            signal.connect(self._refreshMoveUpDownEnabled)

        # Ensure correct state for buttons
        self.onWaypointSelectionChanged(None, None)

    def bind(self, doc: MissionDocument, taskUuid: UUID) -> None:
        # The map tools work on the task bound before. A model reset also clears the
        # selection without selectionChanged, so they stop here.
        self._stopMapTools()
        self._model.bind(doc, taskUuid, self._fieldName)

    def unbind(self) -> None:
        self._stopMapTools()
        self._model.unbind()

    @pyqtSlot(QItemSelection, QItemSelection)
    def onWaypointSelectionChanged(self, selected: QItemSelection | None,
                               deselected: QItemSelection | None) -> None:
        sel = self.ui.waypointTable.selectionModel()
        rows = sel.selectedRows()

        # Enable/disable waypoint table buttons as needed
        self.ui.buttonRemoveWaypoint.setEnabled(bool(rows))
        self._moveWaypointAction.setEnabled(len(rows) == 1)
        self._refreshRotateEnabled()
        # Each tool works on the waypoints picked when it started; a new selection ends it.
        if self._movingUuid is not None and (
                len(rows) != 1 or self._model.item(rows[0].row()).uuid != self._movingUuid):
            self._moveWaypointAction.setChecked(False)
        if self._rotateWaypointsAction.isChecked():
            self._rotateWaypointsAction.setChecked(False)
        self._refreshMoveUpDownEnabled()

    @pyqtSlot()
    def onEditingAboutToFinish(self):
        editor = self.ui.waypointTable.focusWidget()
        if editor is None or editor is self.ui.waypointTable:
            # No open editor
            return

        self.ui.waypointTable.commitData(editor)
        self.ui.waypointTable.closeEditor(editor, QAbstractItemDelegate.NoHint)

    @pyqtSlot(bool)
    def onEditModeChanged(self, editMode: bool) -> None:
        if not editMode:
            self._stopMapTools()
        self._model.setEditable(editMode)
        self.ui.waypointTableSideBar.setEnabled(editMode)
        self.ui.waypointTable.setEnabled(editMode)

    @pyqtSlot(bool)
    def onAddWaypointToggled(self, state: bool):
        assert(self._model._task)
        self.addWaypointRequested.emit(
            self.ui.buttonAddWaypoint.defaultAction(),
            self._model.rowCount(), # add after last waypoint
            self._model._task.uuid,
            self._fieldName,
            state
        )

    def _selectedRows(self) -> list[int]:
        """The selected rows, top first."""
        return sorted(index.row() for index in self.ui.waypointTable.selectionModel().selectedRows())

    @pyqtSlot()
    def _refreshMoveUpDownEnabled(self) -> None:
        rows = self._selectedRows()
        self.ui.buttonMoveWaypointUp.setEnabled(bool(rows) and rows[0] > 0)
        self.ui.buttonMoveWaypointDown.setEnabled(
            bool(rows) and rows[-1] < self._model.rowCount() - 1)

    def _reorderSelectedWaypoints(self, step: int) -> None:
        """Shift the selected waypoints `step` rows, negative being up, and keep them selected."""
        rows = self._selectedRows()
        self._model.reorderWaypointsAtRows(rows, step)
        # A move takes each row out and puts it back, which drops it from the selection.
        # Selecting them again lets the next click move them further.
        selection = QItemSelection()
        for row in rows:
            index = self._model.index(row + step, 0)
            selection.select(index, index)
        self.ui.waypointTable.selectionModel().select(
            selection, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)

    @pyqtSlot()
    def onRemoveWaypointClicked(self) -> None:
        sel = self.ui.waypointTable.selectionModel()
        indexes = sel.selectedRows()
        self._model.deleteWaypointsAtRows([index.row() for index in indexes])

    @pyqtSlot(bool)
    def onSelectLocationToggled(self, state: bool):
        action = self._moveWaypointAction
        if not state:
            if self._movingUuid is not None:
                uuid, self._movingUuid = self._movingUuid, None
                self.selectLocationRequested.emit(action, uuid, False)
            return
        rows = self.ui.waypointTable.selectionModel().selectedRows()
        if len(rows) != 1:
            action.setChecked(False)
            return
        self._movingUuid = self._model.item(rows[0].row()).uuid
        self.selectLocationRequested.emit(action, self._movingUuid, True)

    def _waypointsToRotate(self) -> list[UUID]:
        """The selected waypoints, or every waypoint of the task when none is selected."""
        rows = [index.row() for index in self.ui.waypointTable.selectionModel().selectedRows()]
        if not rows:
            rows = list(range(self._model.rowCount()))
        return [self._model.item(row).uuid for row in rows]

    @pyqtSlot()
    def _refreshRotateEnabled(self) -> None:
        # Turning one point around itself does nothing.
        self._rotateWaypointsAction.setEnabled(len(self._waypointsToRotate()) >= 2)

    @pyqtSlot(bool)
    def onRotateWaypointsToggled(self, state: bool) -> None:
        if state and self._moveWaypointAction.isChecked():
            self._moveWaypointAction.setChecked(False)
        self.rotateWaypointsRequested.emit(
            self._rotateWaypointsAction, self._waypointsToRotate(), state)

    def _stopMapTools(self) -> None:
        # Unchecking a button stops its tool through its toggled slot.
        for action in (self.ui.buttonAddWaypoint.defaultAction(), self._moveWaypointAction,
                       self._rotateWaypointsAction):
            action.setChecked(False)

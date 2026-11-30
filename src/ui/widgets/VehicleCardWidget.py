from qgis.core import QgsApplication

from qgis.PyQt.QtCore import QPoint, QSignalBlocker, QSize, Qt, pyqtSignal, pyqtSlot
from qgis.PyQt.QtGui import QMovie
from qgis.PyQt.QtWidgets import QHeaderView, QMenu, QWidget

from ...context.FleetState import VehicleState
from ...domain.vehicle import vehicleName
from ...domain.waraps import (
    PAUSED_STATUS,
    TaskSignal,
    WaraPsAvailableTask,
    WaraPsExecutingTask,
    signalsFor,
)
from ...model.SchemaBasedModel import SchemaBasedModel
from ..generated.VehicleCardWidgetUi import Ui_VehicleCardWidget
from .VehicleHealthBanner import VehicleHealthBanner

# Menu text for each signal. Stopping one task of a mission stops the whole mission.
SIGNAL_ACTION_TEXT = {
    TaskSignal.PAUSE: "Pause",
    TaskSignal.CONTINUE: "Continue",
    TaskSignal.ENOUGH: "Enough (end as finished)",
    TaskSignal.ABORT: "Abort (end as failed)",
}


class VehicleCardWidget(QWidget):
    toggled = pyqtSignal(bool)
    collapsedChanged = pyqtSignal(bool)
    lookAtRequested = pyqtSignal(str)
    # The operator chose a signal for one executing task from its row's menu.
    taskSignalRequested = pyqtSignal(WaraPsExecutingTask, TaskSignal)

    _checked: bool = False
    _collapsed: bool = False

    def __init__(self, name: str, tasks, parent: QWidget | None = None):
        super().__init__(parent)

        self.ui = Ui_VehicleCardWidget()
        self.ui.setupUi(self)
        self.setupUi2()
        self._healthBanner = VehicleHealthBanner(self)
        # Right under the header, so it shows on a collapsed card too.
        self.ui.verticalLayout.insertWidget(
            self.ui.verticalLayout.indexOf(self.ui.header) + 1,
            self._healthBanner,
        )

        self.setName(vehicleName(name))
        self._name = name
        # The signals each task's server takes, from the last updateState.
        self._tasksAvailable: list[WaraPsAvailableTask] = []
        # Empty until the vehicle's mode is known; see updateState.
        self.ui.modeLabel.setText('')

    def setupUi2(self):
        # Draw own background
        self.ui.header.setAutoFillBackground(True)

        # TODO
        self._taskListModel = SchemaBasedModel(
            schema=WaraPsExecutingTask.schema(),
            longHeaders=True,
            parent=self
        )
        self.ui.taskList.setModel(self._taskListModel)
        # TODO
        self.ui.taskList.setContextMenuPolicy(Qt.CustomContextMenu)
        self.ui.taskList.customContextMenuRequested.connect(self.onTaskMenu)
        self.ui.taskList.setToolTip("Right-click a task to pause, continue or stop it")

        # Collapse/expand the body contents
        self.ui.collapseExpandButton.clicked.connect(self.toggleCollapsed)
        self.setCollapsed(True)

        # Change header colors when the checkbox is toggled
        self.ui.cardCheckBox.toggled.connect(self.setChecked)
        self.setChecked(False)

        # Setup display of the task table
        f = self.ui.taskList.font()
        # setFont does not work for horizontal header
        self.ui.taskList.horizontalHeader().setStyleSheet(
            f'font-size: {f.pointSize()}pt'
        )
        self.ui.taskList.verticalHeader().setFont(f)

        self.ui.taskList.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        # Minimum will still be enough to fit the text
        self.ui.taskList.verticalHeader().setDefaultSectionSize(0)
        self.ui.taskList.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
        # self.ui.taskList.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
        # self.ui.taskList.verticalHeader().setDefaultAlignment(Qt.AlignRight)
        # self.ui.taskList.verticalHeader().setDefaultAlignment(Qt.AlignCenter)

        # custom heartbeat
        self.heartbeat_gif = QMovie(":/custom_icons/heartbeat.gif")  # if using Qt resources
        self.ui.gifLabel.setFixedSize(32, 32)
        self.heartbeat_gif.setScaledSize(QSize(32, 32))
        self.ui.gifLabel.setMovie(self.heartbeat_gif)

        # look-at button
        self.ui.lookAtButton.setIcon(
            QgsApplication.getThemeIcon("console/iconSearchEditorConsole.svg")
        )
        self.ui.lookAtButton.clicked.connect(self.onLookAtClicked)

    def isChecked(self):
        return self._checked

    @pyqtSlot("bool")
    def setChecked(self, value: bool):
        if self._checked == value:
            return

        self._checked = value
        self.setProperty("checked", value)

        # prevent infinite loops if caused by the checkbox
        with QSignalBlocker(self.ui.cardCheckBox):
            self.ui.cardCheckBox.setChecked(value)

        self._applyStyles()

        self.toggled.emit(value)

    def isCollapsed(self):
        return self._collapsed

    @pyqtSlot("bool")
    def setCollapsed(self, value: bool):
        if self._collapsed == value:
            return

        self._collapsed = value
        self.setProperty("expanded", not value)

        if value:
            self.ui.collapseExpandButton.setArrowType(Qt.RightArrow)
        else:
            self.ui.collapseExpandButton.setArrowType(Qt.DownArrow)

        # Visibility is inverse of collapsed
        self.ui.body.setVisible(not value)

        self.collapsedChanged.emit(value)

    def toggleCollapsed(self):
        self.setCollapsed(not self._collapsed)

    def name(self) -> str:
        return self.ui.vehicleNameLabel.text()

    def setName(self, name: str):
        self.ui.vehicleNameLabel.setText(name)

    def setOdd(self, value: bool):
        """Alternate header shade, so neighbouring cards stand apart."""
        self.setProperty("odd", value)
        self._applyStyles()

    def _applyStyles(self):
        self.setStyleSheet(self.styleSheet())

    def updateState(self, state: VehicleState):
        self.ui.modeLabel.setText(f'({state.mode})' if state.mode else '')

        self._taskListModel.setItems(state.executingTasks)
        self._healthBanner.showHealth(state.health)
        self._tasksAvailable = state.tasksAvailable

        if state.executingTasks is not None:
            if len(state.executingTasks):
                self.ui.statusLabel.setText('Running')
            else:
                self.ui.statusLabel.setText('Idle')
        else:
            self.ui.statusLabel.setText('Other')

    @pyqtSlot(QPoint)
    def onTaskMenu(self, pos: QPoint) -> None:
        index = self.ui.taskList.indexAt(pos)
        if not index.isValid():
            return
        task: WaraPsExecutingTask = self._taskListModel.item(index.row())
        menu = QMenu(self.ui.taskList)
        signals = signalsFor(task, self._tasksAvailable)
        if not signals:
            # Say why the menu is empty instead of showing nothing on a right-click.
            menu.addAction(f"{task.type} takes no signals").setEnabled(False)
        for signal in signals:
            action = menu.addAction(
                SIGNAL_ACTION_TEXT[signal],
                lambda checked=False, signal=signal: self.taskSignalRequested.emit(task, signal),
            )
            # The officer answers ok to a pause of a paused task or a continue of a running
            # one and changes nothing, so those are not offered.
            paused = task.status == PAUSED_STATUS
            if signal == TaskSignal.PAUSE:
                action.setEnabled(not paused)
            elif signal == TaskSignal.CONTINUE:
                action.setEnabled(paused)
        menu.exec(self.ui.taskList.viewport().mapToGlobal(pos))

    @pyqtSlot()
    def onHeartbeat(self):
        self.heartbeat_gif.stop()
        self.heartbeat_gif.jumpToFrame(0)
        self.heartbeat_gif.start()

    @pyqtSlot()
    def onLookAtClicked(self):
        self.lookAtRequested.emit(self._name)
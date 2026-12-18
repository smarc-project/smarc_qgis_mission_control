from uuid import UUID

from qgis.PyQt.QtCore import Qt, QTimer, pyqtSignal, pyqtSlot
from qgis.PyQt.QtWidgets import QFrame, QMessageBox, QWidget

from ...context.FleetState import FleetState
from ...domain.missionplan import MissionPlan
from ...domain.waraps import TaskSignal, WaraPsExecutingTask, tasksBlockingPlan
from ..generated.FleetControlWidgetUi import Ui_FleetControlWidget
from .VehicleCardWidget import VehicleCardWidget

# fmt: off
EMERGENCY_BUTTON_TIMEOUT             = 3000 # ms
EMERGENCY_BUTTON_CLICKS_REQUIRED     = 5
ABORT_MISSION_BUTTON_TIMEOUT         = 3000 # ms
ABORT_MISSION_BUTTON_CLICKS_REQUIRED = 3
# fmt: on


class FleetControlWidget(QFrame):
    uploadMissionPlanRequested = pyqtSignal(set)
    # The plan passed every check; publish it to these vehicles.
    sendMissionPlanRequested = pyqtSignal(MissionPlan, set)
    skipTaskRequested = pyqtSignal(dict) # dict[str, UUID]: vehicleTopic → first task UUID
    pauseRequested = pyqtSignal(set)
    continueRequested = pyqtSignal(set)
    abortMissionRequested = pyqtSignal(set)
    abortTasksRequested = pyqtSignal(dict) # dict[str, list[UUID]]: vehicleTopic → tasks to abort
    # vehicleTopic, one of its executing tasks, the signal chosen from that task's row.
    taskSignalRequested = pyqtSignal(str, WaraPsExecutingTask, TaskSignal)
    emergencyRequested = pyqtSignal(set)
    resetEmergencyRequested = pyqtSignal(set)
    clearTracksRequested = pyqtSignal()

    def __init__(self, fleetState: FleetState, mapManager, parent: QWidget | None = None):
        super().__init__(parent)

        self._fleetState = fleetState
        self._mapManager = mapManager
        # Overridden starts: vehicleTopic → (plan, the aborted tasks it waits out).
        # The officer refuses the plan until those tasks leave tasks-executing.
        self._plansAwaitingFreeServer: dict[
            str, tuple[MissionPlan, list[WaraPsExecutingTask]]
        ] = {}
        # vehicleTopic → why its waiting plan was dropped, shown until the next upload to it.
        self._droppedPlanReasons: dict[str, str] = {}

        self._selected: set[str] = set()
        self._collapsed: set[str] = set()
        self._vehicles: dict[str, VehicleCardWidget] = {}
        self._emergencyClickCounter = 0
        self._abortMissionClickCounter = 0

        self.ui = Ui_FleetControlWidget()
        self.ui.setupUi(self)
        self.setupUi2()

        self._fleetState.vehicleDiscovered.connect(self.addVehicle)
        self._fleetState.vehicleUpdated.connect(self.onVehicleUpdated)
        self._fleetState.vehicleExpired.connect(self.onVehicleExpired)
        self._fleetState.vehicleReturned.connect(self.onVehicleReturned)

        self._emergencyButtonTimer = QTimer(self)
        self._emergencyButtonTimer.setSingleShot(True)
        self._emergencyButtonTimer.setInterval(EMERGENCY_BUTTON_TIMEOUT)
        self._emergencyButtonTimer.timeout.connect(self._resetEmergencyClickCount)

        self._abortMissionButtonTimer = QTimer(self)
        self._abortMissionButtonTimer.setSingleShot(True)
        self._abortMissionButtonTimer.setInterval(ABORT_MISSION_BUTTON_TIMEOUT)
        self._abortMissionButtonTimer.timeout.connect(self._resetAbortMissionClickCount)

    def setupUi2(self):
        # Align items in the scroll area to the top
        self.ui.vehicleListVLayout.setAlignment(Qt.AlignTop)

        # Keep backgrounds default, unfilled color
        self.ui.vehicleListScrollArea.viewport().setAutoFillBackground(False)
        self.ui.vehicleListScrollArea.widget().setAutoFillBackground(False)

        # Helper buttons
        self.ui.selectAllButton.clicked.connect(self.selectAll)
        self.ui.deselectAllButton.clicked.connect(self.deselectAll)
        self.ui.clearTracksButton.clicked.connect(self.onClearTracksClicked)
        self.ui.collapseAllButton.clicked.connect(self.collapseAll)
        self.ui.expandAllButton.clicked.connect(self.expandAll)

        # Vehicle controls
        self.ui.uploadMissionPlanButton.clicked.connect(self.onUploadMissionPlanClicked)
        self.ui.skipTaskButton.clicked.connect(self.onSkipTaskClicked)
        self.ui.pauseButton.clicked.connect(self.onPauseClicked)
        self.ui.continueButton.clicked.connect(self.onContinueClicked)
        self.ui.abortMissionButton.clicked.connect(self.onAbortMissionButtonClicked)
        self.ui.emergencyButton.clicked.connect(self.onEmergencyButtonClicked)
        self.ui.resetEmergencyButton.clicked.connect(self.onResetEmergencyButtonClicked)

        # Heartbeat
        self._fleetState.vehicleHeartbeat.connect(self.onVehicleHeartbeat)

        # By default, keep Vehicle Control disabled
        self.ui.vehicleControls.setEnabled(False)

        self._refreshUiState()

    def _shown(self) -> dict[str, VehicleCardWidget]:
        """Cards of the vehicles that are not hidden for being silent."""
        return {t: c for t, c in self._vehicles.items() if self._fleetState.isActive(t)}

    def selectAll(self):
        for vehicle in self._shown().values():
            vehicle.setChecked(True)

    def deselectAll(self):
        for vehicle in self._shown().values():
            vehicle.setChecked(False)

    def collapseAll(self):
        for vehicle in self._shown().values():
            vehicle.setCollapsed(True)

    def expandAll(self):
        for vehicle in self._shown().values():
            vehicle.setCollapsed(False)

    def onVehicleToggled(self, vehicle: str, value: bool):
        print("FleetControlWidget.onVehicleToggled() called")
        print(value)

        if value:
            self._selected.add(vehicle)
        else:
            self._selected.discard(vehicle)

        self._refreshUiState()

    def onVehicleCollapsedChanged(self, vehicle: str, value: bool):
        if value:
            self._collapsed.add(vehicle)
        else:
            self._collapsed.discard(vehicle)

        self._refreshUiState()

    def _refreshUiState(self):
        shown = self._shown()
        selected = self._selected & shown.keys()
        collapsed = self._collapsed & shown.keys()
        if len(shown) == 0:
            # nothing is enabled if no cards are available
            self.ui.selectAllButton.setEnabled(False)
            self.ui.deselectAllButton.setEnabled(False)
            self.ui.collapseAllButton.setEnabled(False)
            self.ui.expandAllButton.setEnabled(False)
            self.ui.clearTracksButton.setEnabled(bool(self._vehicles))
            self.ui.vehicleControls.setEnabled(False)
            text = "No vehicles selected"
        else:
            allSelected = len(selected) == len(shown)
            someSelected = len(selected) != 0
            allCollapsed = len(collapsed) == len(shown)
            someCollapsed = len(collapsed) != 0

            self.ui.selectAllButton.setEnabled(not allSelected)
            self.ui.deselectAllButton.setEnabled(someSelected)

            self.ui.collapseAllButton.setEnabled(not allCollapsed)
            self.ui.expandAllButton.setEnabled(someCollapsed)

            self.ui.vehicleControls.setEnabled(someSelected)
            if allSelected:
                text = f"All ({len(selected)}) vehicles selected"
            elif len(selected) > 1:
                text = f"{len(selected)} vehicles selected"
            elif len(selected) == 1:
                text = "1 vehicle selected"
            else:
                text = "No vehicles selected"

            self.ui.clearTracksButton.setEnabled(True)

        hidden = len(self._vehicles) - len(shown)
        if hidden:
            text += f" · {hidden} silent, hidden"
        for vehicleTopic, (_, aborted) in sorted(self._plansAwaitingFreeServer.items()):
            servers = ", ".join(sorted({task.type for task in aborted}))
            text += f" · {vehicleTopic.split('/')[-1]}: plan waits for {servers} to stop"
        for vehicleTopic, reason in sorted(self._droppedPlanReasons.items()):
            text += f" · {vehicleTopic.split('/')[-1]}: plan dropped, {reason}"
        self.ui.vehiclesSelectedLabel.setText(text)

    @pyqtSlot()
    def onUploadMissionPlanClicked(self):
        self.uploadMissionPlanRequested.emit(self._selected)

    def sendPlanUnlessServerBusy(
        self,
        plan: MissionPlan,
        vehicleTopics: set[str],
    ) -> None:
        # A new upload replaces any plan still waiting for these vehicles; uploading
        # again and pressing Cancel is how the operator takes a waiting plan back.
        replaced = {t for t in vehicleTopics if t in self._plansAwaitingFreeServer}
        self._dropWaitingPlans(vehicleTopics, reason=None)
        free: set[str] = set()
        blocking: dict[str, list[WaraPsExecutingTask]] = {}
        for vehicleTopic in vehicleTopics:
            state = self._fleetState.vehicleState(vehicleTopic)
            busy = tasksBlockingPlan(plan, state.executingTasks or []) if state else []
            if busy:
                blocking[vehicleTopic] = busy
            else:
                free.add(vehicleTopic)
        # Free vehicles get the plan now; the officer would refuse it on the busy ones
        # ("task already executing on ..."), so only those wait for the operator.
        if free:
            self.sendMissionPlanRequested.emit(plan, free)
        if blocking and self._confirmOverride(free, blocking, replaced):
            self._overrideBusyServers(plan, blocking)

    def _confirmOverride(
        self,
        sent: set[str],
        blocking: dict[str, list[WaraPsExecutingTask]],
        replaced: set[str],
    ) -> bool:
        """Say which vehicles did not get the plan and why; True if the operator overrides."""
        lines = []
        if sent:
            lines.append("Sent to " + ", ".join(sorted(t.split('/')[-1] for t in sent)) + ".")
        for vehicleTopic, tasks in sorted(blocking.items()):
            for task in tasks:
                # "running" would repeat the line; other states (paused, aborted) are news.
                status = "" if task.status == "running" else f" ({task.status})"
                # A task started without a description (start-task allows it) is just "a task".
                what = f"\u201c{task.description}\u201d" if task.description else "a task"
                lines.append(
                    f"Targeted {task.type} server on {vehicleTopic.split('/')[-1]} is busy ({what}{status})"
                )
        if replaced:
            names = ", ".join(sorted(t.split('/')[-1] for t in replaced))
            lines.append(f"The plan already waiting for {names} is dropped.")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Action server busy")
        box.setText("\n".join(lines))
        several = sum(len(tasks) for tasks in blocking.values()) > 1
        box.setInformativeText(
            f"Request override?"
        )
        overrideButton = box.addButton("Override", QMessageBox.DestructiveRole)
        box.setDefaultButton(box.addButton(QMessageBox.Cancel))
        box.exec()
        return box.clickedButton() is overrideButton

    def _overrideBusyServers(
        self,
        plan: MissionPlan,
        blocking: dict[str, list[WaraPsExecutingTask]],
    ) -> None:
        # The box was open for a while: only abort what the officer still lists. A task
        # that ended meanwhile brings no later change, so each vehicle is tried at once.
        toAbort: dict[str, list[UUID]] = {}
        for vehicleTopic, confirmed in blocking.items():
            if not self._fleetState.isActive(vehicleTopic):
                self._droppedPlanReasons[vehicleTopic] = "vehicle went silent"
                continue
            state = self._fleetState.vehicleState(vehicleTopic)
            listed = {task.uuid for task in (state.executingTasks if state else None) or []}
            stillListed = [task for task in confirmed if task.uuid in listed]
            self._plansAwaitingFreeServer[vehicleTopic] = (plan, stillListed)
            if stillListed:
                toAbort[vehicleTopic] = [task.uuid for task in stillListed]
        if toAbort:
            self.abortTasksRequested.emit(toAbort)
        for vehicleTopic in list(self._plansAwaitingFreeServer):
            self._startPlanIfServerFree(vehicleTopic)
        self._refreshUiState()

    def _startPlanIfServerFree(self, vehicleTopic: str) -> None:
        pending = self._plansAwaitingFreeServer.get(vehicleTopic)
        state = self._fleetState.vehicleState(vehicleTopic)
        if pending is None or state is None:
            return
        plan, aborted = pending
        executing = state.executingTasks or []
        abortedUuids = {task.uuid for task in aborted}
        # An aborted task stays in tasks-executing until its server answers the cancel.
        if any(task.uuid in abortedUuids for task in executing):
            return
        del self._plansAwaitingFreeServer[vehicleTopic]
        # The officer refuses by server, not by task: another task may hold it by now.
        busy = tasksBlockingPlan(plan, executing)
        if busy:
            servers = ", ".join(sorted({task.type for task in busy}))
            self._droppedPlanReasons[vehicleTopic] = f"{servers} busy again"
        else:
            self.sendMissionPlanRequested.emit(plan, {vehicleTopic})
        self._refreshUiState()

    def _dropWaitingPlans(self, vehicleTopics: set[str], reason: str | None) -> None:
        """Forget the plans waiting for these vehicles, showing reason on the label.

        With no reason (a new upload) an earlier drop's note goes too.
        """
        for vehicleTopic in vehicleTopics:
            dropped = self._plansAwaitingFreeServer.pop(vehicleTopic, None)
            if reason is None:
                self._droppedPlanReasons.pop(vehicleTopic, None)
            elif dropped is not None:
                self._droppedPlanReasons[vehicleTopic] = reason
        self._refreshUiState()

    @pyqtSlot()
    def onSkipTaskClicked(self):
        targets: dict[str, UUID] = {}
        for vehicleTopic in self._selected:
            state = self._fleetState.vehicleState(vehicleTopic)
            if state is not None and state.executingTasks: # send skipTask signal only if task(s) running
                targets[vehicleTopic] = state.executingTasks[0].uuid
        if targets:
            self.skipTaskRequested.emit(targets)

    @pyqtSlot()
    def onPauseClicked(self):
        self.pauseRequested.emit(self._selected)

    @pyqtSlot()
    def onContinueClicked(self):
        self.continueRequested.emit(self._selected)

    @pyqtSlot()
    def onEmergencyButtonClicked(self):
        self._emergencyClickCounter += 1
        if self._emergencyClickCounter >= EMERGENCY_BUTTON_CLICKS_REQUIRED:
            # Once the officer has stopped everything, a waiting plan would start by itself.
            self._dropWaitingPlans(self._selected, reason="emergency")
            self.emergencyRequested.emit(self._selected)
            self._resetEmergencyClickCount()
        else:
            x = EMERGENCY_BUTTON_CLICKS_REQUIRED - self._emergencyClickCounter
            self.ui.emergencyButton.setText(f"EMERGENCY ({x})")
            self._emergencyButtonTimer.start()

    @pyqtSlot()
    def onAbortMissionButtonClicked(self):
        self._abortMissionClickCounter += 1
        if self._abortMissionClickCounter >= ABORT_MISSION_BUTTON_CLICKS_REQUIRED:
            # Once the officer has stopped everything, a waiting plan would start by itself.
            self._dropWaitingPlans(self._selected, reason="mission aborted")
            self.abortMissionRequested.emit(self._selected)
            self._resetAbortMissionClickCount()
        else:
            x = ABORT_MISSION_BUTTON_CLICKS_REQUIRED - self._abortMissionClickCounter
            self.ui.abortMissionButton.setText(f"Abort Mission ({x})")
            self._abortMissionButtonTimer.start()

    @pyqtSlot()
    def onResetEmergencyButtonClicked(self):
        self.resetEmergencyRequested.emit(self._selected)

    def _resetEmergencyClickCount(self):
        self._emergencyButtonTimer.stop()
        self._emergencyClickCounter = 0
        self.ui.emergencyButton.setText("EMERGENCY")

    def _resetAbortMissionClickCount(self):
        self._abortMissionButtonTimer.stop()
        self._abortMissionClickCounter = 0
        self.ui.abortMissionButton.setText("Abort Mission")

    def addVehicle(self, vehicle: str, tasks = []):
        print("FleetControlWidget.addVehicle() called")

        card = VehicleCardWidget(vehicle, tasks, self.ui.vehicleList)
        card.toggled.connect(lambda v: self.onVehicleToggled(vehicle, v))
        card.collapsedChanged.connect(
            lambda v: self.onVehicleCollapsedChanged(vehicle, v)
        )
        card.taskSignalRequested.connect(
            lambda task, signal: self.taskSignalRequested.emit(vehicle, task, signal)
        )

        # lookAt connection
        card.lookAtRequested.connect(self._mapManager.onLookAtRequested)

        self.ui.vehicleListVLayout.addWidget(card)
        self._vehicles[vehicle] = card
        self._restripe()

        # Sync collapsed state with what the card initializes to
        if card.isCollapsed():
            self._collapsed.add(vehicle)
        else:
            self._collapsed.discard(vehicle)

        self._refreshUiState()

    @pyqtSlot(str)
    def onVehicleUpdated(self, vehicleTopic: str):
        state = self._fleetState.vehicleState(vehicleTopic)
        assert(state)
        self._vehicles[vehicleTopic].updateState(state)
        self._startPlanIfServerFree(vehicleTopic)

    @pyqtSlot(str)
    def onVehicleExpired(self, vehicleTopic: str):
        card = self._vehicles.get(vehicleTopic)
        if card is None:
            return
        # A hidden vehicle must not stay selected, or commands would reach it unseen.
        card.setChecked(False)
        # Nor may a plan held back by Override start on it unseen when it is heard again.
        self._dropWaitingPlans({vehicleTopic}, reason="vehicle went silent")
        card.setVisible(False)
        self._restripe()
        self._refreshUiState()

    @pyqtSlot(str)
    def onVehicleReturned(self, vehicleTopic: str):
        card = self._vehicles.get(vehicleTopic)
        if card is None:
            return
        card.setVisible(True)
        self._restripe()
        self._refreshUiState()

    def _restripe(self):
        for i, card in enumerate(self._shown().values()):
            card.setOdd(bool(i % 2))

    @pyqtSlot(str)
    def onVehicleHeartbeat(self, vehicleTopic: str):
        if vehicleTopic in self._vehicles:
            self._vehicles[vehicleTopic].onHeartbeat()

    @pyqtSlot()
    def onClearTracksClicked(self):
        self.clearTracksRequested.emit()

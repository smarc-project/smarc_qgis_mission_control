import json
from pathlib import Path
from uuid import UUID

from qgis.core import QgsLayerTreeLayer, QgsLayerTreeNode, QgsPointXY, QgsProject
from qgis.utils import iface

from qgis.PyQt import sip
from qgis.PyQt.QtCore import QObject, QTimer, pyqtSignal, pyqtSlot
from qgis.PyQt.QtXml import QDomDocument

from ..domain.missionplan import GroupKind, MissionPlan
from ..domain.tasks import PendingWaypointTask
from ..domain.taskspatial import iterTaskWaypoints
from ..projectdirty import keepProjectDirtyFlag
from .MissionDocument import MissionDocument
from .MissionLayers import moveUserNodesOutOfMissionGroups, removeSavedMissionLayers
from .MissionMapManager import MissionMapManager

__all__ = ["MissionContext"]

# For a mission that is open: its plan keeps the changes the file did not get.
_WRITE_ELSEWHERE = "Use Save As to write it somewhere else."

class MissionContext(QObject):
    missionLoaded = pyqtSignal(MissionDocument)
    firstMissionLoaded = pyqtSignal(MissionDocument)
    activeMissionChanged = pyqtSignal(MissionDocument)
    # The waypoint layer is gone. The plan is closed, and edits that were not
    # saved are not written.
    missionClosed = pyqtSignal(MissionDocument)

    editModeChanged = pyqtSignal(bool)
    editingStarted = pyqtSignal()
    editingAboutToFinish = pyqtSignal()
    editingFinished = pyqtSignal()

    beforeTaskAdded = pyqtSignal(UUID, int)
    taskAdded = pyqtSignal(UUID, int)
    taskDeleted = pyqtSignal(UUID, int)

    _missionDocuments: dict[UUID, MissionDocument]
    _activeDocument: UUID | None
    # The document whose signals are connected, so disconnecting it (on a switch and in
    # cleanup) never depends on what the active uuid maps to.
    _boundDocument: MissionDocument | None
    # Runs on the event-loop turn after layer-tree nodes were added. A drop in the Layers
    # panel inserts the dropped nodes and then removes the dragged rows by index, so moving
    # nodes from inside that signal would shift the rows it removes.
    _userNodesCheck: QTimer
    mapManager: MissionMapManager

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)

        self._missionDocuments = {}
        self._activeDocument = None
        self._boundDocument = None
        self.mapManager = MissionMapManager(self)
        self.mapManager.initialWaypointPicked.connect(self.onInitialWaypointPicked)
        QgsProject.instance().cleared.connect(self._closeEveryMission)
        QgsProject.instance().readProject.connect(self._onProjectRead)

        self._userNodesCheck = QTimer(self)
        self._userNodesCheck.setSingleShot(True)
        self._userNodesCheck.setInterval(0)
        self._userNodesCheck.timeout.connect(self._moveUserNodesOutOfMissionGroups)
        QgsProject.instance().layerTreeRoot().addedChildren.connect(self._onLayerTreeNodesAdded)

        # Enabling or reloading the plugin over a project saved with mission layers reads
        # no project, so strip them here too. No mission is open yet, so every mission
        # layer here is a saved one.
        self._removeSavedMissionLayers()

    @pyqtSlot(QgsLayerTreeNode, int, int)
    def _onLayerTreeNodesAdded(self, parent: QgsLayerTreeNode, indexFrom: int,
                               indexTo: int) -> None:
        self._userNodesCheck.start()

    def _moveUserNodesOutOfMissionGroups(self) -> None:
        # The layer QGIS just added is the active one. Keeping it active once it moved out
        # keeps the next added layer next to it, rather than in the mission's group again.
        activeLayer = iface.activeLayer()
        moved = moveUserNodesOutOfMissionGroups()
        if not moved:
            return
        names = ", ".join(f'"{node.name()}"' for node in moved)
        iface.messageBar().pushInfo(
            None,
            f"Moved {names} out: SMaRC mission groups hold only the mission plans.",
        )
        if any(isinstance(node, QgsLayerTreeLayer) and node.layer() is activeLayer
               for node in moved):
            iface.setActiveLayer(activeLayer)

    def _unbindDocument(self) -> None:
        doc = self._boundDocument
        if doc is None:
            return
        doc.editModeChanged.disconnect(self.editModeChanged)
        doc.editingStarted.disconnect(self.editingStarted)
        doc.editingFinished.disconnect(self.editingFinished)

        doc.beforeTaskAdded.disconnect(self.beforeTaskAdded)
        doc.taskAdded.disconnect(self.taskAdded)
        doc.taskDeleted.disconnect(self.taskDeleted)
        self._boundDocument = None

    def _bindDocument(self, doc: MissionDocument) -> None:
        self._unbindDocument()
        doc.editModeChanged.connect(self.editModeChanged)
        doc.editingStarted.connect(self.editingStarted)
        doc.editingFinished.connect(self.editingFinished)

        doc.beforeTaskAdded.connect(self.beforeTaskAdded)
        doc.taskAdded.connect(self.taskAdded)
        doc.taskDeleted.connect(self.taskDeleted)
        self._boundDocument = doc

    def activeDocument(self) -> MissionDocument | None:
        if self._activeDocument is None:
            return None
        return self._missionDocuments.get(self._activeDocument)

    def newMission(self, description: str, path: str | Path):
        # TODO: Bit hacky
        p = Path(path)
        plan = MissionPlan(
            name = GroupKind.SEQ.value,
            description = description
        )
        if not self._writeMissionFile(plan, p, failureHint=''):
            return

        self.loadMissionFromFile(p)

    def loadMissionFromFile(self, path: str | Path) -> bool:
        """Open the mission plan in the file.

        Returns False when a mission with the file's plan uuid is already open. That
        mission is made active instead and the file is not read into it, so its changes
        not yet saved are kept.
        """
        p = Path(path)
        with p.open() as fp:
            plan = MissionPlan.fromJson(json.load(fp))
        # Loading clears our old layers out of the plan's group: anything of the user's in it
        # (a project opened this turn, before the check ran) moves out first.
        self._moveUserNodesOutOfMissionGroups()
        if plan.uuid in self._missionDocuments:
            # A second document for the plan would clear the open one's layer group and
            # leave two missions under one uuid.
            if plan.uuid != self._activeDocument:
                self.changeActiveMission(plan.uuid)
            return False

        # The mission's layers are not project content (they are dropped from a saved
        # project), so opening one leaves the project as unchanged as it was.
        with keepProjectDirtyFlag():
            doc = MissionDocument(plan, p, self)
            self._missionDocuments[plan.uuid] = doc
            # willBeDeleted runs inside QGIS deleting the layer. Close on the next turn,
            # once that deletion has finished.
            doc.layerBridge.beforeWaypointLayerDeleted.connect(
                lambda doc=doc: QTimer.singleShot(0, lambda: self._closeMission(doc))
            )
            # Commit is the save: the file follows every commit, also one from QGIS's
            # own Save Layer Edits, which never goes through our edit button. The commit
            # has gone through when this runs, so nothing asks about these edits again.
            doc.layerBridge.waypointLayer.afterCommitChanges.connect(
                lambda doc=doc: self._writeMissionFile(doc.plan, doc.path, _WRITE_ELSEWHERE)
            )

            if len(self._missionDocuments) == 1:
                # First mission plan
                self.firstMissionLoaded.emit(doc)

            self.missionLoaded.emit(doc)
        return True

    def saveActiveMissionAs(self, path: str | Path) -> bool:
        """Write the active mission to the file at path, which it is saved to from then on.

        A mission being edited is written with its edits, which are then committed, so the
        old file never gets them.

        Returns False when nothing was written: no mission is open, or the message bar says
        why. The mission then stays with its old file, still being edited if it was.
        """
        doc = self.activeDocument()
        if doc is None:
            return False
        p = Path(path)
        # Two open missions on one file would each overwrite the other's commits.
        if any(other is not doc and other.path.resolve() == p.resolve()
               for other in self._missionDocuments.values()):
            iface.messageBar().pushWarning(
                None, f'Mission "{p.stem}" is open from {p}, so it was not overwritten.'
            )
            return False
        # The plan follows the layer's edits as they are made, so it already holds the
        # ones not yet committed.
        if not self._writeMissionFile(doc.plan, p, _WRITE_ELSEWHERE):
            return False
        doc.path = p
        if doc.layerBridge.waypointLayer.isEditable():
            # doc.path already names the new file, so the commit's own write goes there too.
            doc.stopEditing(commit = True)
        return True

    def _writeMissionFile(self, plan: MissionPlan, path: Path, failureHint: str) -> bool:
        """Write plan as JSON to path.

        Return False when the file could not be written, after the message bar shows why,
        followed by failureHint (what the user can do about it).
        """
        # Serialised before the file is opened, so a plan that fails to serialise does not
        # leave the file emptied.
        text = json.dumps(plan.toJson(), indent = 4)
        try:
            path.write_text(text)
        except OSError as error:
            reason = f'Mission "{path.stem}" was not written to {path}: {error.strerror}.'
            iface.messageBar().pushCritical(None, f'{reason} {failureHint}' if failureHint else reason)
            return False
        return True

    @pyqtSlot(UUID)
    def changeActiveMission(self, planUuid: UUID):
        assert(planUuid in self._missionDocuments)
        self._activeDocument = planUuid

        doc = self.activeDocument()
        assert(doc)
        self._bindDocument(doc)

        # Activate the corresponding waypoint layer
        iface.setActiveLayer(doc.layerBridge.waypointLayer)

        # Inform the layers of their changed activity status
        for otherUuid, otherDoc in self._missionDocuments.items():
            # A project clear deletes every layer before each close runs. Skip one
            # whose layer is already dead, or setOpacity hits it.
            if sip.isdeleted(otherDoc.layerBridge.waypointLayer):
                continue
            active = otherUuid == planUuid
            otherDoc.layerBridge.setActive(active)
            otherDoc.layerBridge.tracks.setActive(otherUuid == planUuid)
            otherDoc.layerBridge.areas.setActive(active)

        self.activeMissionChanged.emit(doc)

        # Ensure good state for widgets
        self.editingFinished.emit()
        self.editModeChanged.emit(False)

    @pyqtSlot(list)
    def onTaskSelectionChanged(self, taskUuids: list[UUID]) -> None:
        doc = self.activeDocument()
        if doc is None:
            return

        tasks = [doc.index.taskByUuid(taskUuid) for taskUuid in taskUuids]
        nestedWaypoints = [list(iterTaskWaypoints(task)) for task in tasks if task]
        waypoints = sum(nestedWaypoints, [])

        iface.mapCanvas().expressionContextScope().setVariable(
            "selected_task_uuids",
            [str(taskUuid) for taskUuid in taskUuids]
        )
        iface.mapCanvas().expressionContextScope().setVariable(
            "selected_task_waypoint_uuids",
            [str(waypoint.uuid) for waypoint in waypoints]
        )

        doc.layerBridge.waypointLayer.triggerRepaint()
        doc.layerBridge.tracks._layer.triggerRepaint()
        doc.layerBridge.areas.layer.triggerRepaint()

    @pyqtSlot(PendingWaypointTask, QgsPointXY)
    # TODO: should this be here?
    def onInitialWaypointPicked(self, pendingTask: PendingWaypointTask,
                                point: QgsPointXY):
        doc = self.activeDocument()
        if doc is None:
            # TODO: invalid mapping
            return

        doc.addPendingWaypointTask(pendingTask, point)

    def prepareToFinishEditing(self) -> None:
        self.editingAboutToFinish.emit()

    def _closeMission(self, doc: MissionDocument) -> None:
        if doc.plan.uuid not in self._missionDocuments:
            return
        wasActive = self._activeDocument == doc.plan.uuid
        if wasActive:
            self._unbindDocument()
            self._activeDocument = None
        del self._missionDocuments[doc.plan.uuid]
        # Closing removes the mission's group with everything in it
        self._moveUserNodesOutOfMissionGroups()
        doc.layerBridge.cleanup()
        if wasActive:
            # On a project clear every remaining layer is already dead, and
            # changeActiveMission would ask it whether it is still being edited.
            for other in self._missionDocuments.values():
                if not sip.isdeleted(other.layerBridge.waypointLayer):
                    self.changeActiveMission(other.plan.uuid)
                    break
        self.missionClosed.emit(doc)

    @pyqtSlot()
    def _closeEveryMission(self) -> None:
        # Project > New and Project > Open. Each layer's own close is also queued;
        # this one runs first and the queued ones find the mission already gone.
        for doc in list(self._missionDocuments.values()):
            self._closeMission(doc)

    @pyqtSlot(QDomDocument)
    def _onProjectRead(self, _document: QDomDocument) -> None:
        # Reading a project clears the old one first, which closed every mission, so the
        # mission layers and groups here are only the saved ones, empty.
        self._removeSavedMissionLayers()

    def _removeSavedMissionLayers(self) -> None:
        # A layer the user put in a mission's group moves out with the same note as on a load.
        with keepProjectDirtyFlag():
            self._moveUserNodesOutOfMissionGroups()
            removeSavedMissionLayers()

    def cleanup(self) -> None:
        QgsProject.instance().cleared.disconnect(self._closeEveryMission)
        QgsProject.instance().readProject.disconnect(self._onProjectRead)
        QgsProject.instance().layerTreeRoot().addedChildren.disconnect(self._onLayerTreeNodesAdded)
        self._userNodesCheck.stop()
        # Closing removes the missions' groups with everything in them
        self._moveUserNodesOutOfMissionGroups()
        for doc in self._missionDocuments.values():
            doc.layerBridge.cleanup()

        self._unbindDocument()
        self._missionDocuments.clear()
        self._activeDocument = None

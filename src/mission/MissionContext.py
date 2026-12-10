import json
from pathlib import Path
from uuid import UUID

from qgis.core import QgsPointXY
from qgis.utils import iface

from qgis.PyQt.QtCore import QObject, pyqtSignal, pyqtSlot

from ..domain.missionplan import GroupKind, MissionPlan
from ..domain.tasks import PendingWaypointTask
from ..domain.taskspatial import iterTaskWaypoints
from .MissionDocument import MissionDocument
from .MissionMapManager import MissionMapManager

__all__ = ["MissionContext"]

class MissionContext(QObject):
    missionLoaded = pyqtSignal(MissionDocument)
    firstMissionLoaded = pyqtSignal(MissionDocument)
    activeMissionChanged = pyqtSignal(MissionDocument)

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
    mapManager: MissionMapManager

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)

        self._missionDocuments = {}
        self._activeDocument = None
        self._boundDocument = None
        self.mapManager = MissionMapManager(self)
        self.mapManager.initialWaypointPicked.connect(self.onInitialWaypointPicked)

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
        with p.open('w') as fp:
            json.dump(plan.toJson(), fp, indent = 4)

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
        if plan.uuid in self._missionDocuments:
            # A second document for the plan would clear the open one's layer group and
            # leave two missions under one uuid.
            if plan.uuid != self._activeDocument:
                self.changeActiveMission(plan.uuid)
            return False

        doc = MissionDocument(plan, p, self)
        self._missionDocuments[plan.uuid] = doc

        if len(self._missionDocuments) == 1:
            # First mission plan
            self.firstMissionLoaded.emit(doc)

        self.missionLoaded.emit(doc)
        return True

    def saveMission(self):
        doc = self.activeDocument()
        if doc is None:
            return

        with doc.path.open('w') as fp:
            json.dump(doc.plan.toJson(), fp, indent = 4)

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

    def cleanup(self) -> None:
        for doc in self._missionDocuments.values():
            doc.layerBridge.cleanup()

        self._unbindDocument()
        self._missionDocuments.clear()
        self._activeDocument = None

from qgis.core import Qgis
from qgis.gui import QgsMessageBar, QgsMessageBarItem

from qgis.PyQt import sip
from qgis.PyQt.QtCore import QObject, pyqtSlot

from ..context.FleetState import FleetState
from ..domain.vehicle import HealthMarker, isHealthAlarm, vehicleName

HEALTH_MESSAGE_TITLE = "Vehicle health"


class VehicleHealthMessages(QObject):
    """One critical message per vehicle whose health is an alarm (error, or a word this
    plugin does not know yet), withdrawn when that ends or its health goes stale.

    The cards and live-view rows show the health while it lasts; the message is there in
    case neither tab is open when the alarm starts.
    """

    def __init__(
        self,
        fleetState: FleetState,
        messageBar: QgsMessageBar,
        parent: QObject | None,
    ) -> None:
        super().__init__(parent)
        self._messageBar = messageBar
        self._messages: dict[str, QgsMessageBarItem] = {}
        fleetState.vehicleHealthChanged.connect(self.onVehicleHealthChanged)

    @pyqtSlot(str, object)
    def onVehicleHealthChanged(
        self,
        vehicleTopic: str,
        health: str | HealthMarker | None,
    ) -> None:
        # A change from one alarm word to another replaces the message.
        self._withdrawMessage(vehicleTopic)
        if isHealthAlarm(health):
            message = self._messageBar.createMessage(
                HEALTH_MESSAGE_TITLE,
                f"{vehicleName(vehicleTopic)} reports health {health}.",
            )
            self._messageBar.pushWidget(message, Qgis.Critical)
            self._messages[vehicleTopic] = message

    def _withdrawMessage(self, vehicleTopic: str) -> None:
        message = self._messages.pop(vehicleTopic, None)
        # The operator may have closed it already, which deletes it.
        if message is not None and not sip.isdeleted(message):
            self._messageBar.popWidget(message)

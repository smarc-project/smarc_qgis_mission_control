from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QLabel, QWidget

from ...domain.vehicle import HealthMarker, VehicleHealth, isHealthAlarm

# Red and amber are fine on a widget; on the map red means a no-go area.
ALARM_BANNER_STYLE = "background: #c62828; color: white;"
WAITING_BANNER_STYLE = "background: #f9a825; color: black;"
NOT_REPORTED_BANNER_STYLE = "background: #757575; color: white;"
HEALTH_BANNER_BASE_STYLE = "font-weight: bold; padding: 4px;"
WAITING_BANNER_TEXT = "VEHICLE HEALTH: WAITING"
ERROR_BANNER_TEXT = "VEHICLE HEALTH: ERROR"
NOT_REPORTED_BANNER_TEXT = "VEHICLE HEALTH: NOT REPORTED"


class VehicleHealthBanner(QLabel):
    """A strip under a vehicle's header while its health is not ready."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("healthBanner")
        self.setAlignment(Qt.AlignCenter)
        self.setWordWrap(True)
        self.hide()

    def showHealth(self, health: str | HealthMarker | None) -> None:
        """Ready, or no health sensor at all, needs no banner."""
        if health is HealthMarker.NOT_REPORTED:
            self._show(NOT_REPORTED_BANNER_TEXT, NOT_REPORTED_BANNER_STYLE)
        elif health == VehicleHealth.WAITING:
            self._show(WAITING_BANNER_TEXT, WAITING_BANNER_STYLE)
        elif health == VehicleHealth.ERROR:
            self._show(ERROR_BANNER_TEXT, ALARM_BANNER_STYLE)
        elif isHealthAlarm(health):
            # A level newer than this plugin: shown as sent, as loud as an error.
            self._show(f"VEHICLE HEALTH: {health.upper()}", ALARM_BANNER_STYLE)
        else:
            self.hide()

    def _show(self, text: str, style: str) -> None:
        self.setText(text)
        self.setStyleSheet(HEALTH_BANNER_BASE_STYLE + style)
        self.show()

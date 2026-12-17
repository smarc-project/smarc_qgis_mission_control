"""A vehicle's waraps/sensor/health shows on its card and live-view row."""

import json
from types import SimpleNamespace

import pytest
from qgis.core import Qgis
from qgis.gui import QgsMessageBar

from qgis.PyQt.QtCore import QCoreApplication, QEvent
from qgis.PyQt.QtTest import QTest
from qgis.PyQt.QtWidgets import QLabel

from src.context.FleetState import HEALTH_TIMEOUT, INACTIVE_CHECK_INTERVAL, FleetState
from src.context.MqttService import MqttService
from src.ui.widgets.FleetControlWidget import FleetControlWidget
from src.ui.widgets.LiveViewWidget import LiveViewWidget
from src.ui.widgets.VehicleCardWidget import VehicleCardWidget
from src.ui.widgets.VehicleLiveViewWidget import VehicleLiveViewWidget

LOLO = "waraps/unit/subsurface/simulation/lolo1"
POSITION = b'{"latitude": 58.0, "longitude": 11.0, "altitude": 0, "type": "GeoPoint"}'
ERROR_MESSAGE = "lolo1 reports health error."


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _MapManager:
    def onLookAtRequested(self, topic: str) -> None: ...
    def onMapColorChanged(self, topic: str, color) -> None: ...
    def onShowOnMapChanged(self, topic: str, shown: bool) -> None: ...
    def clearAllVehicleMarkers(self) -> None: ...


def _bannerText(widget: VehicleCardWidget | VehicleLiveViewWidget) -> str | None:
    """The health banner's text, or None while it is hidden."""
    banner = widget.findChild(QLabel, "healthBanner")
    assert banner is not None, "no health banner"
    return banner.text() if banner.isVisibleTo(widget) else None


@pytest.fixture
def fleet(qgis_app) -> SimpleNamespace:
    """Both tabs and the health messages, fed from fake vehicle sensor messages."""
    # Imported here: a missing module must fail these tests, not the whole collection.
    from src.ui.VehicleHealthMessages import VehicleHealthMessages

    mqtt = MqttService(None)
    clock = _Clock()
    state = FleetState(mqtt, None, clock=clock)
    fleetTab = FleetControlWidget(state, _MapManager())
    liveTab = LiveViewWidget(SimpleNamespace(state=state, mapManager=_MapManager()))
    bar = QgsMessageBar()
    messages = VehicleHealthMessages(state, bar, None)

    def receive(subtopic: str, payload: bytes) -> None:
        message = SimpleNamespace(topic=f"{LOLO}/{subtopic}", payload=payload)
        mqtt.onMqttMessage(None, None, message)

    def health(word: str) -> None:
        receive("sensor/health", json.dumps(word).encode())

    def banners() -> tuple[str | None, str | None]:
        [card] = fleetTab.findChildren(VehicleCardWidget)
        [row] = liveTab.findChildren(VehicleLiveViewWidget)
        return _bannerText(card), _bannerText(row)

    def criticals() -> list[str]:
        return [item.text() for item in bar.items() if item.level() == Qgis.Critical]

    return SimpleNamespace(
        receive=receive,
        clock=clock,
        state=state,
        health=health,
        banners=banners,
        criticals=criticals,
        bar=bar,
        # Held so Python does not collect them, as their owners do in the plugin.
        keep=(fleetTab, liveTab, messages),
    )


def test_error_shows_red_banners_and_one_message(fleet) -> None:
    fleet.health("error")
    fleet.health("error")
    fleet.receive("sensor/position", POSITION)

    assert fleet.banners() == ("VEHICLE HEALTH: ERROR", "VEHICLE HEALTH: ERROR")
    assert fleet.criticals() == [ERROR_MESSAGE]


def test_a_position_named_in_rostype_only_is_read(fleet) -> None:
    # WARA-PS 1.1.2 officers name the message in rostype; older ones in type.
    fleet.receive("sensor/position", POSITION.replace(b'"type"', b'"rostype"'))

    assert fleet.state.vehicleState(LOLO).latitude == 58.0


def test_waiting_shows_banners_and_no_message(fleet) -> None:
    fleet.health("waiting")

    assert fleet.banners() == ("VEHICLE HEALTH: WAITING", "VEHICLE HEALTH: WAITING")
    assert fleet.criticals() == []


def test_ready_shows_nothing(fleet) -> None:
    fleet.health("ready")

    assert fleet.banners() == (None, None)
    assert fleet.criticals() == []


def test_a_vehicle_without_a_health_sensor_shows_nothing(fleet) -> None:
    fleet.receive("sensor/position", POSITION)

    assert fleet.banners() == (None, None)
    assert fleet.criticals() == []


def test_error_to_ready_withdraws_banner_and_message(fleet) -> None:
    fleet.health("error")
    assert fleet.criticals() == [ERROR_MESSAGE]

    fleet.health("ready")

    assert fleet.banners() == (None, None)
    assert fleet.criticals() == []


def test_error_to_waiting_withdraws_the_message_and_keeps_a_banner(fleet) -> None:
    fleet.health("error")
    fleet.health("waiting")

    assert fleet.banners() == ("VEHICLE HEALTH: WAITING", "VEHICLE HEALTH: WAITING")
    assert fleet.criticals() == []


def test_leaving_error_after_the_operator_closed_the_message_is_quiet(fleet) -> None:
    fleet.health("error")
    fleet.bar.clearWidgets()
    # Closing deletes the item later; run that now, as the event loop would.
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    fleet.health("ready")

    assert fleet.criticals() == []


def test_an_unknown_health_word_is_an_alarm_that_clears_like_error(fleet) -> None:
    # A level smarc_msgs might add later, which this plugin has no style for.
    fleet.health("emergency")

    assert fleet.banners() == ("VEHICLE HEALTH: EMERGENCY", "VEHICLE HEALTH: EMERGENCY")
    assert fleet.criticals() == ["lolo1 reports health emergency."]

    fleet.health("ready")

    assert fleet.banners() == (None, None)
    assert fleet.criticals() == []


def test_an_unknown_health_word_goes_not_reported_when_stale(fleet) -> None:
    fleet.health("emergency")
    _stopHealthKeepPosition(fleet)

    assert fleet.banners() == ("VEHICLE HEALTH: NOT REPORTED", "VEHICLE HEALTH: NOT REPORTED")
    assert fleet.criticals() == []


def test_error_to_an_unknown_word_replaces_the_message(fleet) -> None:
    fleet.health("error")
    fleet.health("emergency")

    assert fleet.criticals() == ["lolo1 reports health emergency."]


def _sweep() -> None:
    """Let FleetState's activity timer run once."""
    QTest.qWait(INACTIVE_CHECK_INTERVAL + 200)


def _stopHealthKeepPosition(fleet) -> None:
    """Health stops for longer than the timeout while the position keeps coming."""
    for _ in range(HEALTH_TIMEOUT + 1):
        fleet.clock.now += 1
        fleet.receive("sensor/position", POSITION)
    _sweep()


def test_error_that_goes_stale_shows_not_reported_and_no_message(fleet) -> None:
    fleet.health("error")
    _stopHealthKeepPosition(fleet)

    assert fleet.banners() == ("VEHICLE HEALTH: NOT REPORTED", "VEHICLE HEALTH: NOT REPORTED")
    assert fleet.criticals() == []

    # More positions do not turn it back into anything.
    fleet.receive("sensor/position", POSITION)
    _sweep()
    assert fleet.banners() == ("VEHICLE HEALTH: NOT REPORTED", "VEHICLE HEALTH: NOT REPORTED")


def test_not_reported_to_ready_clears(fleet) -> None:
    fleet.health("error")
    _stopHealthKeepPosition(fleet)

    fleet.health("ready")

    assert fleet.banners() == (None, None)
    assert fleet.criticals() == []


def test_not_reported_to_error_brings_the_message_back(fleet) -> None:
    fleet.health("error")
    _stopHealthKeepPosition(fleet)

    fleet.health("error")

    assert fleet.banners() == ("VEHICLE HEALTH: ERROR", "VEHICLE HEALTH: ERROR")
    assert fleet.criticals() == [ERROR_MESSAGE]


def test_a_vehicle_that_never_sent_health_shows_nothing_after_the_timeout(fleet) -> None:
    fleet.receive("sensor/position", POSITION)
    _stopHealthKeepPosition(fleet)

    assert fleet.banners() == (None, None)


def test_health_still_arriving_does_not_clear(fleet) -> None:
    fleet.health("error")
    for _ in range(HEALTH_TIMEOUT + 1):
        fleet.clock.now += 1
        fleet.health("error")
    _sweep()

    assert fleet.banners() == ("VEHICLE HEALTH: ERROR", "VEHICLE HEALTH: ERROR")
    assert fleet.criticals() == [ERROR_MESSAGE]


def test_a_vehicle_that_goes_silent_leaves_no_message_and_returns_not_reported(
    fleet,
) -> None:
    # Shorter than the health timeout, so the vehicle is hidden before its health is stale.
    fleet.state.setInactiveTimeout(HEALTH_TIMEOUT - 2)
    fleet.health("error")
    fleet.clock.now += HEALTH_TIMEOUT - 1
    _sweep()

    assert not fleet.state.isActive(LOLO)
    assert fleet.criticals() == []

    fleet.receive("sensor/position", POSITION)

    assert fleet.state.isActive(LOLO)
    assert fleet.banners() == ("VEHICLE HEALTH: NOT REPORTED", "VEHICLE HEALTH: NOT REPORTED")
    assert fleet.criticals() == []


@pytest.mark.parametrize("payload", [b"", b"not json", b'""', b"3"])
def test_junk_health_payloads_are_dropped(fleet, payload: bytes) -> None:
    fleet.health("ready")
    fleet.receive("sensor/health", payload)

    assert fleet.banners() == (None, None)
    assert fleet.criticals() == []

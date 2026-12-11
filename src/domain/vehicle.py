from enum import Enum, auto

from ..compat import StrEnum


class VehicleHealth(StrEnum):
    """What a vehicle's waraps/sensor/health says, smarc2's VEHICLE_HEALTH_* in words."""

    READY = "ready"
    WAITING = "waiting"
    ERROR = "error"


class HealthMarker(Enum):
    """A health state no vehicle sends, so it can never be mistaken for a word."""

    # The vehicle sent health, then stopped (stale, or silent and back without it).
    NOT_REPORTED = auto()


def isHealthAlarm(health: str | HealthMarker | None) -> bool:
    """True for error, and for a word this plugin does not know yet.

    smarc2 gives every smarc_msgs VEHICLE_HEALTH_* level a word, so a new level (say an
    emergency) reaches the plugin as a new word; it must not pass as healthy.
    """
    return isinstance(health, str) and health not in (VehicleHealth.READY, VehicleHealth.WAITING)


def vehicleName(vehicleTopic: str) -> str:
    """The vehicle's own name, the last part of its WARA-PS topic."""
    return vehicleTopic.split('/')[-1]

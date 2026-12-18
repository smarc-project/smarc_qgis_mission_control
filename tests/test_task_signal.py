import json
from types import SimpleNamespace
from uuid import UUID

import pytest

from qgis.PyQt.QtWidgets import QMenu

import src.ui.widgets.MissionControlDockWidget as dock_module
import src.ui.widgets.VehicleCardWidget as card_module
from src.context.FleetState import FleetState
from src.context.MqttService import MqttService
from src.ui.widgets.FleetControlWidget import FleetControlWidget
from src.ui.widgets.MissionControlDockWidget import MissionControlDockWidget

SAM = "waraps/unit/subsurface/simulation/sam1"
GO_TO_DOCK = UUID("0d6a4a8e-0000-4000-8000-000000000001")
SURVEY = UUID("0d6a4a8e-0000-4000-8000-000000000002")
ALL_SIGNALS = ["$abort", "$enough", "$pause", "$continue"]


class _MapManager:
    def onLookAtRequested(self, topic): ...


class _Client:
    def __init__(self):
        self.published: list[tuple[str, dict]] = []

    def publish(self, topic: str, payload: str) -> None:
        self.published.append((topic, json.loads(payload)))


class _RecordingMenu(QMenu):
    """The card's menu, kept instead of shown, so a test can pick from it."""
    shown: list[QMenu] = []

    def exec(self, *args):
        _RecordingMenu.shown.append(self)


def _executionInfo(available: list[dict], executing: list[dict]) -> bytes:
    # The officer's direct_execution_info, as waraps_officer.replies.ExecutionInfo writes it.
    return json.dumps({
        "name": "sam1", "rate": 1.0, "type": "DirectExecutionInfo", "stamp": 0.0,
        "tasks-available": available,
        "tasks-executing": executing,
    }).encode()


def _available(name: str, signals: list[str]) -> dict:
    return {"name": name, "signals": signals, "last_seen": 0.0, "ros_name": f"/sam1/{name}"}


def _executing(uuid: UUID, name: str, status: str, description: str) -> dict:
    return {"task-uuid": str(uuid), "task-name": name, "status": status, "description": description}


@pytest.fixture
def fleet(qgis_app, monkeypatch: pytest.MonkeyPatch):
    mqtt = MqttService(None)
    client = _Client()
    mqtt._client = client
    state = FleetState(mqtt, None)
    warnings: list[str] = []
    bar = SimpleNamespace(pushWarning=lambda title, text: warnings.append(text))
    monkeypatch.setattr(dock_module, "iface", SimpleNamespace(messageBar=lambda: bar))
    monkeypatch.setattr(card_module, "QMenu", _RecordingMenu)
    _RecordingMenu.shown = []

    widget = FleetControlWidget(state, _MapManager())
    # Wired as MissionControlDockWidget.setup wires them.
    widget.taskSignalRequested.connect(mqtt.onTaskSignal)
    widget.skipTaskRequested.connect(mqtt.onSkipTaskSignal)
    dock = MissionControlDockWidget.__new__(MissionControlDockWidget)
    mqtt.commandRefused.connect(
        lambda vehicleTopic, command, reason: dock.onCommandRefused(vehicleTopic, command, reason)
    )

    def receive(subtopic: str, payload: bytes) -> None:
        message = SimpleNamespace(topic=f"{SAM}/{subtopic}", payload=payload)
        mqtt.onMqttMessage(None, None, message)

    receive("direct_execution_info", _executionInfo(
        [_available("move-to", ["$abort"]), _available("survey", ALL_SIGNALS)],
        [
            _executing(GO_TO_DOCK, "move-to", "running", "Go to dock"),
            _executing(SURVEY, "survey", "running", "Survey"),
        ],
    ))
    card = widget._vehicles[SAM]
    card.setCollapsed(False)
    widget.show()
    yield SimpleNamespace(widget=widget, card=card, client=client, warnings=warnings, receive=receive)
    widget.close()


def _rightClickRow(card, row: int) -> QMenu:
    view = card.ui.taskList
    view.customContextMenuRequested.emit(view.visualRect(view.model().index(row, 0)).center())
    return _RecordingMenu.shown[-1]


def _choose(menu: QMenu, text: str) -> None:
    action = next(action for action in menu.actions() if action.text() == text)
    assert action.isEnabled()
    action.trigger()


def test_a_task_offers_only_the_signals_its_server_lists(fleet):
    goToDock = _rightClickRow(fleet.card, 0)
    assert [action.text() for action in goToDock.actions()] == ["Abort (end as failed)"]

    survey = _rightClickRow(fleet.card, 1)
    assert [action.text() for action in survey.actions()] == [
        "Abort (end as failed)", "Enough (end as finished)", "Pause", "Continue",
    ]


def test_a_signal_goes_to_the_chosen_task_only(fleet):
    _choose(_rightClickRow(fleet.card, 1), "Pause")

    topic, data = fleet.client.published[-1]
    assert topic == f"{SAM}/exec/command"
    # What the officer's parse_exec_command reads for a signal-task.
    assert data["command"] == "signal-task"
    assert data["task-uuid"] == str(SURVEY)
    assert data["signal"] == "$pause"
    assert data["com-uuid"]
    assert len(fleet.client.published) == 1


def test_a_refused_signal_shows_the_officers_reason(fleet):
    _choose(_rightClickRow(fleet.card, 0), "Abort (end as failed)")
    _, sent = fleet.client.published[-1]

    # The officer's refusal of a signal-task: failed, with fail-reason and response-to.
    fleet.receive("exec/response", json.dumps({
        "agent-uuid": "officer", "com-uuid": sent["com-uuid"], "task-uuid": str(GO_TO_DOCK),
        "response": "failed", "fail-reason": "task not in current tasks",
        "response-to": sent["com-uuid"],
    }).encode())

    assert fleet.warnings == ["sam1 refused Abort on “Go to dock”: task not in current tasks"]


def test_an_accepted_signal_is_quiet(fleet):
    _choose(_rightClickRow(fleet.card, 1), "Enough (end as finished)")
    _, sent = fleet.client.published[-1]

    fleet.receive("exec/response", json.dumps({
        "agent-uuid": "officer", "com-uuid": sent["com-uuid"], "response": "ok",
        "response-to": sent["com-uuid"],
    }).encode())

    assert fleet.warnings == []


def test_continue_is_offered_only_for_a_paused_task(fleet):
    running = {action.text(): action.isEnabled() for action in _rightClickRow(fleet.card, 1).actions()}
    assert (running["Pause"], running["Continue"]) == (True, False)

    fleet.receive("direct_execution_info", _executionInfo(
        [_available("survey", ALL_SIGNALS)],
        [_executing(SURVEY, "survey", "paused", "Survey")],
    ))
    paused = {action.text(): action.isEnabled() for action in _rightClickRow(fleet.card, 0).actions()}
    assert (paused["Pause"], paused["Continue"]) == (False, True)


def test_a_task_its_server_does_not_list_says_it_takes_no_signals(fleet):
    fleet.receive("direct_execution_info", _executionInfo(
        [],
        [_executing(SURVEY, "survey", "running", "")],
    ))

    menu = _rightClickRow(fleet.card, 0)

    assert [(action.text(), action.isEnabled()) for action in menu.actions()] == [
        ("survey takes no signals", False),
    ]
    assert fleet.client.published == []


def test_a_signal_the_plugin_does_not_know_is_not_offered(fleet):
    fleet.receive("direct_execution_info", _executionInfo(
        [_available("survey", ["$pause", "$self-destruct"])],
        [_executing(SURVEY, "survey", "running", "Survey")],
    ))

    assert [action.text() for action in _rightClickRow(fleet.card, 0).actions()] == ["Pause"]


def test_skip_still_sends_enough_to_the_first_task(fleet):
    fleet.widget.selectAll()
    fleet.widget.ui.skipTaskButton.click()

    data = fleet.client.published[-1][1]
    assert (data["command"], data["signal"], data["task-uuid"]) == ("signal-task", "$enough", str(GO_TO_DOCK))


@pytest.mark.parametrize("status", ["aborted", "enough"])
def test_a_task_being_stopped_takes_no_more_signals(fleet, status: str):
    # The officer keeps it in tasks-executing until the cancel lands; a $pause then
    # would overwrite the stop.
    fleet.receive("direct_execution_info", _executionInfo(
        [_available("survey", ALL_SIGNALS)],
        [_executing(SURVEY, "survey", status, "Survey")],
    ))

    menu = _rightClickRow(fleet.card, 0)

    assert [action.isEnabled() for action in menu.actions()] == [False] * 4


def test_the_stops_say_what_they_do_to_the_tasks_mission(fleet):
    tips = {action.text(): action.toolTip() for action in _rightClickRow(fleet.card, 1).actions()}

    assert "whole mission" in tips["Abort (end as failed)"]
    assert "carries on" in tips["Enough (end as finished)"]

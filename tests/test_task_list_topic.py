"""Running tasks come from direct_execution_info, not the TST info."""

import json
from types import SimpleNamespace
from uuid import UUID

from src.context.MqttService import MqttService

SAM = "waraps/unit/subsurface/simulation/sam1"
TASK = {
    "description": "go",
    "task-name": "move-to",
    "status": "running",
    "task-uuid": "11111111-1111-4111-8111-111111111111",
}


def _message(subtopic: str):
    return SimpleNamespace(
        topic=f"{SAM}/{subtopic}",
        payload=json.dumps({"tasks-available": [], "tasks-executing": [TASK]}).encode(),
    )


def test_running_tasks_come_from_direct_execution_info(qgis_app):
    mqtt = MqttService(None)
    heard = []
    mqtt.vehicleTaskStateEvent.connect(heard.append)

    mqtt.onMqttMessage(None, None, _message("tst_execution_info"))
    assert heard == []

    mqtt.onMqttMessage(None, None, _message("direct_execution_info"))
    [event] = heard
    assert event.vehicleTopic == SAM
    [task] = event.tasksExecuting
    assert task.type == "move-to"
    assert task.status == "running"
    assert task.description == "go"
    assert task.uuid == UUID(TASK["task-uuid"])

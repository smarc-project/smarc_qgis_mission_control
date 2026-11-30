import json
import os
import re
import socket
import sys
import threading
from copy import deepcopy
from dataclasses import dataclass
from uuid import UUID, uuid4

from qgis.PyQt.QtCore import QObject, pyqtSignal, pyqtSlot

# Import bundled MQTT
path = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'third_party')
sys.path.insert(0, path)
import paho.mqtt.client as mqtt

from ..compat import StrEnum
from ..domain.mapobjects import mapObjectNameFromTopic
from ..domain.missionplan import MissionPlan
from ..domain.waraps import (
    SIGNAL_WORDS,
    TaskSignal,
    WaraPsAvailableTask,
    WaraPsExecutingTask,
)
from ..domain.waypoints import GeoPoint

# Free-text responses from officers before WARA-PS 1.1.2 that are not a refusal.
ACCEPTED_RESPONSES = ('accepted', 'ok', 'pong')


@dataclass
class SentPlan:
    """A mission plan we sent to one vehicle, until the officer says how it ended."""
    tstUuid: str
    # task-uuid → how the operator knows it, the tst-uuid being "mission plan".
    names: dict[str, str]


@dataclass
class VehicleEvent:
    vehicleTopic: str

@dataclass
class VehicleHeartbeatEvent(VehicleEvent):
    # "real" or "simulation", from the vehicle's topic.
    mode: str

@dataclass
class VehicleSensorEvent(VehicleEvent):
    position: GeoPoint | None = None
    heading: float | None = None
    course: float | None = None
    depth: float | None = None
    speed: float | None = None
    roll: float | None = None
    pitch: float | None = None
    # A VehicleHealth word, or a newer one this plugin does not know yet.
    health: str | None = None

@dataclass
class VehicleTaskStateEvent(VehicleEvent):
    tasksAvailable: list[WaraPsAvailableTask]
    tasksExecuting: list[WaraPsExecutingTask]

class MqttConnectionState(StrEnum):
    DISCONNECTED = "disconnected"
    CONNECTED = "connected"

class MqttService(QObject):
    connectionStateChanged = pyqtSignal(MqttConnectionState)
    # A WARA-PS map object's name and payload; an empty payload clears it.
    mapObjectMessage = pyqtSignal(str, bytes)
    vehicleHeartbeat = pyqtSignal(VehicleHeartbeatEvent)
    vehicleSensorEvent = pyqtSignal(VehicleSensorEvent)
    vehicleTaskStateEvent = pyqtSignal(VehicleTaskStateEvent)
    # Any message under a vehicle's topic except commands sent to it, including ones relayed for it by
    # another unit (e.g. surface units filling in an underwater vehicle's sensors).
    vehicleHeard = pyqtSignal(str)
    # vehicleTopic, the command in the operator's words ("the mission plan"), the officer's reason.
    commandRefused = pyqtSignal(str, str, str)
    # vehicleTopic, what failed after it started ('mission plan', 'task "Survey"'), the reason.
    commandFailed = pyqtSignal(str, str, str)

    _client: mqtt.Client | None
    _context: str
    _vehicles: dict[str, dict]

    mqttTopicPattern = re.compile(
        r'([^/]+)/unit/(air|surface|subsurface|command)/(real|simulation|command)/([^/]+)(/.+)$'
    )

    def __init__(self, parent: QObject | None):
        super().__init__(parent)
        self._context = ""
        self._vehicles: dict[str, dict] = {}
        self._connect_rc = None
        self._senderId = "QGIS-MissionControl"  # default, overridable via setSenderId()
        # vehicleTopic → {com-uuid → the command in the operator's words}, for our own
        # commands whose refusal is shown and which the officer has not answered yet.
        # Its replies share the topic with replies to other operators' commands.
        self._commandsAwaitingReply: dict[str, dict[str, str]] = {}
        # vehicleTopic → {com-uuid → our plan}, from start-tst until its end. A 1.1.2
        # officer answers a started plan on its tst-uuid, then each of its tasks on theirs.
        self._plansSent: dict[str, dict[str, SentPlan]] = {}

        self._connect_event = threading.Event()

        self._client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        self._client.on_connect = self.onMqttConnect
        self._client.on_connect_fail = self.onMqttConnectFail
        self._client.on_disconnect = self.onMqttDisconnect
        self._client.on_message = self.onMqttMessage

    def connect(self, ip: str, port: int, username: str | None, password: str | None,
                context: str, timeout: float = 5):        
        self.disconnect() # if this is called, self._client -> NoneType
                    
        # Always create a fresh client
        self._client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        self._client.on_connect = self.onMqttConnect
        self._client.on_connect_fail = self.onMqttConnectFail
        self._client.on_disconnect = self.onMqttDisconnect
        self._client.on_message = self.onMqttMessage

        self._connect_rc = None
        self._connect_event.clear()
        self._context = context

        # TODO: username/password/TLS --> perhaps done now?
        self._client.username_pw_set(username, password)

        try:
            print("Connecting to MQTT...")
            # self._client.connect_async(ip, port)
            self._client.connect(ip, port, keepalive=60)
        except (socket.gaierror, ConnectionRefusedError, TimeoutError, OSError) as e:
            self.connectionStateChanged.emit(MqttConnectionState.DISCONNECTED)
            raise ConnectionError(f"Could not connect to MQTT broker: {e}") from e

        self._client.loop_start()

        if not self._connect_event.wait(timeout):
            self.connectionStateChanged.emit(MqttConnectionState.DISCONNECTED)
            raise TimeoutError("MQTT connection attempt timed out")

        if not self._client.is_connected():
            raise ConnectionError(f"MQTT connection rejected: {self._connect_rc}")

    def disconnect(self):
        if self._client is None:
            return
        try:
            print("Disconnecting from MQTT...")
            self._client.disconnect()
        except Exception:
            pass
        finally:
            self._client.loop_stop()
            self._client = None

    def setSenderId(self, senderId: str):
        self._senderId = senderId or "QGIS-MissionControl"

    def onMqttConnect(self, client, userdata, flags, reason_code, properties):
        self._connect_rc = reason_code

        if reason_code == 0:
            print("MQTT connected successfully")
            print("subscribing to context:", self._context)
            client.subscribe(f"{self._context}/#")

            self.connectionStateChanged.emit(MqttConnectionState.CONNECTED)
        else:
            self.connectionStateChanged.emit(MqttConnectionState.DISCONNECTED)
            print(f"MQTT connection rejected: {reason_code}")

        self._connect_event.set()

    def onMqttConnectFail(self, client, userdata):
        self.connectionStateChanged.emit(MqttConnectionState.DISCONNECTED)
        print("MQTT connection failed")
        self._connect_event.set()

    def onMqttDisconnect(self, client, userdata, flags, reason_code, properties):
        self.connectionStateChanged.emit(MqttConnectionState.DISCONNECTED)
        print(f"MQTT disconnected: {reason_code}")

    def onMqttMessage(self, client, userdata, message):
        # Map objects are not under a unit's topic. The payload may name an agent.
        mapObjectName = mapObjectNameFromTopic(message.topic)
        if mapObjectName is not None:
            self.mapObjectMessage.emit(mapObjectName, bytes(message.payload))
            return
        match = self.mqttTopicPattern.match(message.topic)
        if not match:
            # Not something we support yet
            return
        root, domain, mode, vehicleName, vehicleSubtopic = match.groups()

        # Reconstruct vehicle topic
        vehicleTopic = f'{root}/unit/{domain}/{mode}/{vehicleName}'
        # A `.../command` topic is sent *to* the vehicle (and echoes our own
        # commands back), so it says nothing about whether the vehicle is there.
        if not vehicleSubtopic.endswith('/command'):
            self.vehicleHeard.emit(vehicleTopic)

        if vehicleSubtopic == r'/heartbeat':
            data = json.loads(message.payload)
            event = VehicleHeartbeatEvent(
                vehicleTopic = vehicleTopic,
                mode = mode,
            )
            
            print(event)
            self.vehicleHeartbeat.emit(event)
        elif (match := re.match(r'/sensor/([^/]+)$', vehicleSubtopic)) is not None:
            if not vehicleTopic in self._vehicles:
                self._vehicles[vehicleTopic] = {
                    'sensor': VehicleSensorEvent(vehicleTopic)
                }
            vehicleSensorEvent = self._vehicles[vehicleTopic]['sensor']

            sensor = match.group(1)
            if sensor == 'position':
                data = json.loads(message.payload)
                # Our GeoPoint class expects tolerance, but it is not a standard WARA-PS
                # field, so we mock it to 0. WARA-PS 1.1.2 names the message in rostype;
                # older officers name it in type only.
                # TODO: carry position not as GeoPoint
                data['tolerance'] = 0
                data.setdefault('rostype', data.get('type'))
                point = GeoPoint.fromJson(data)

                vehicleSensorEvent.position = point

                # print(vehicleSensorEvent)
                # TODO: emit sensor events even if position was not updated?
                self.vehicleSensorEvent.emit(deepcopy(vehicleSensorEvent))
            elif sensor in ['heading', 'course', 'depth', 'speed', 'roll', 'pitch']:
                setattr(vehicleSensorEvent, sensor, float(message.payload))
            elif sensor == 'health':
                try:
                    health = json.loads(message.payload)
                except ValueError:
                    print(f'vehicle health is not JSON: {message.payload!r}')
                    return
                # Junk, which must not show as an unknown level.
                if not isinstance(health, str) or not health:
                    print(f'vehicle health is not a word: {message.payload!r}')
                    return
                # An event of its own, sent at once: kept out of the cached event, an old
                # health would ride along on every later position and could never clear.
                self.vehicleSensorEvent.emit(VehicleSensorEvent(vehicleTopic, health=health))
            elif sensor in ['bt', 'executing_tasks']:
                # explicitly unhandled sensors
                ...
            else:
                # unsupported sensor!
                print(f'unsupported sensor', sensor)
        elif vehicleSubtopic == '/direct_execution_info':
            data = json.loads(message.payload)
            knownSignals = {signal.value for signal in TaskSignal}
            tasksExecuting = [
                WaraPsExecutingTask(
                    description=task['description'],
                    type=task['task-name'],
                    # WARA-PS 1.1.2 says task-status; older officers say status.
                    status=task.get('task-status') or task['status'],
                    uuid=UUID(task['task-uuid'])
                ) for task in data['tasks-executing']
            ]
            event = VehicleTaskStateEvent(
                # TODO
                vehicleTopic=vehicleTopic,
                tasksAvailable=[
                    WaraPsAvailableTask(
                        name=row['name'],
                        # WARA-PS has only these four; anything else could not be sent from here.
                        signals=[TaskSignal(name) for name in row['signals'] if name in knownSignals],
                    ) for row in data['tasks-available']
                ],
                tasksExecuting=tasksExecuting,
            )
            self.vehicleTaskStateEvent.emit(event)
        elif vehicleSubtopic in ('/tst/response', '/exec/response'):
            self._readReply(vehicleTopic, message.payload)
        else:
            # unsupported vehicle subtopic!
            ...

    def _publishCommand(
        self,
        vehicleTopic: str,
        topic: str,
        data: dict,
        refusalWords: str | None,
    ) -> None:
        """Publish a command; with refusalWords, a refusal of it is shown in those words."""
        if refusalWords is not None:
            awaiting = self._commandsAwaitingReply.setdefault(vehicleTopic, {})
            awaiting[data['com-uuid']] = refusalWords
        self._client.publish(topic, json.dumps(data))

    @pyqtSlot(str)
    def forgetCommandsAwaitingReply(self, vehicleTopic: str) -> None:
        """A silent vehicle may never answer; its replies would otherwise be awaited forever.

        A plan it already runs is kept: a vehicle that dives goes silent, and its plan
        can still fail when it is heard again.
        """
        awaiting = self._commandsAwaitingReply.pop(vehicleTopic, {})
        plans = self._plansSent.get(vehicleTopic, {})
        for comUuid in awaiting:
            plans.pop(comUuid, None)

    def _readReply(self, vehicleTopic: str, payload: bytes) -> None:
        """Report a refusal of one of our commands, or a failure of a plan we started.

        WARA-PS 1.1.2 refuses with "failed" and a fail-reason; officers before it
        put the reason itself in the response.
        """
        data = json.loads(payload)
        # A start-task reply has no "response", only the started task's status.
        if 'response' not in data:
            return
        response = data['response']
        awaiting = self._commandsAwaitingReply.get(vehicleTopic, {})
        plans = self._plansSent.get(vehicleTopic, {})
        # 1.1.2's running and finished name no command, only the tst-uuid our start-tst
        # sent; an officer that adds response-to names it too. After running, a failed
        # for that command is the plan or one of its tasks failing.
        if response in ('running', 'finished'):
            for comUuid, plan in list(plans.items()):
                if data.get('task-uuid') != plan.tstUuid and data.get('response-to') != comUuid:
                    continue
                awaiting.pop(comUuid, None)
                # One of its tasks finishing leaves the plan running; no task-uuid is the plan.
                if response == 'finished' and data.get('task-uuid') in (None, plan.tstUuid):
                    del plans[comUuid]
            # Whatever other command of ours it answers was not refused either. An
            # accepted signal names itself in com-uuid and has no response-to.
            awaiting.pop(data.get('response-to', data.get('com-uuid')), None)
            return
        comUuid = data.get('response-to')
        words = awaiting.pop(comUuid, None)
        if words is not None:
            # A refusal, or an officer before 1.1.2 accepting: nothing more comes for it.
            plans.pop(comUuid, None)
            if response not in ACCEPTED_RESPONSES:
                self.commandRefused.emit(vehicleTopic, words, data.get('fail-reason', response))
            return
        plan = plans.get(comUuid)
        if plan is None:
            return
        taskUuid = data.get('task-uuid')
        failedWhat = plan.names.get(taskUuid)
        if failedWhat is None:
            return
        if response == 'failed':
            self.commandFailed.emit(vehicleTopic, failedWhat, data.get('fail-reason', response))
        if taskUuid == plan.tstUuid:
            del plans[comUuid]

    @pyqtSlot(MissionPlan, set)
    def onPublishMissionPlan(self, plan: MissionPlan, vehicleTopics: set[str]):
        if self._client is None:
            # TODO
            return
        for vehicleTopic in vehicleTopics:
            self.publishMissionPlan(plan, vehicleTopic)

    def publishMissionPlan(self, plan: MissionPlan, vehicleTopic: str):
        if self._client is None:
            # TODO
            return
        topic = f'{vehicleTopic}/tst/command'
        receiver = vehicleTopic.split('/')[-1]
        data = {
            "receiver": receiver,
            "command": "start-tst",
            "tst": plan.toJson() | {
                "common-params": {
                    "execunit": f"/{receiver}",
                    "node-uuid": str(uuid4()),
                },
            },
            "com-uuid": str(uuid4()),
            "sender": self._senderId,
        }
        names = {str(task.uuid): f'task "{task.description or task.type}"' for task in plan.leaves()}
        names[str(plan.uuid)] = 'mission plan'
        sent = self._plansSent.setdefault(vehicleTopic, {})
        sent[data['com-uuid']] = SentPlan(str(plan.uuid), names)
        self._publishCommand(vehicleTopic, topic, data, refusalWords='the mission plan')

    @pyqtSlot(set)
    def onEmergencySignal(self, vehicleTopics: set[str]):
        if self._client is None:
            # TODO
            return
        for vehicleTopic in vehicleTopics:
            self.publishEmergencySignal(vehicleTopic)

    def publishEmergencySignal(self, vehicleTopic: str):
        if self._client is None:
            # TODO
            return
        topic = f'{vehicleTopic}/tst/command'
        receiver = vehicleTopic.split('/')[-1]
        data = {
            'receiver': receiver,
            'signal': '$abort',
            'unit': f'/{receiver}',
            'command': 'signal-unit',
            'com-uuid': str(uuid4()),
            'sender': self._senderId,
        }
        self._publishCommand(vehicleTopic, topic, data, refusalWords=None)

    @pyqtSlot(set)
    def onResetEmergencySignal(self, vehicleTopics: set[str]):
        if self._client is None:
            # TODO
            return
        for vehicleTopic in vehicleTopics:
            self.publishResetEmergencySignal(vehicleTopic)

    def publishResetEmergencySignal(self, vehicleTopic: str):
        if self._client is None:
            # TODO
            return
        topic = f'{vehicleTopic}/tst/command'
        receiver = vehicleTopic.split('/')[-1]
        data = {
            'receiver': receiver,
            'signal': '$cancel_abort',
            'unit': f'/{receiver}',
            'command': 'signal-unit',
            'com-uuid': str(uuid4()),
            'sender': self._senderId,
        }
        self._publishCommand(vehicleTopic, topic, data, refusalWords=None)

    @pyqtSlot(set)
    def onSkipTaskSignal(self, targets: dict):
        if self._client is None:
            # TODO
            return
        for vehicleTopic, taskUuid in targets.items():
            self.publishSkipTaskSignal(vehicleTopic, taskUuid)

    def publishSkipTaskSignal(self, vehicleTopic: str, taskUuid: UUID):
        self.publishTaskSignal(vehicleTopic, taskUuid, TaskSignal.ENOUGH, 'the skip')

    @pyqtSlot(dict)
    def onAbortTasksSignal(self, targets: dict[str, list[UUID]]) -> None:
        for vehicleTopic, taskUuids in targets.items():
            for taskUuid in taskUuids:
                self.publishTaskSignal(vehicleTopic, taskUuid, TaskSignal.ABORT, 'the abort')

    @pyqtSlot(str, WaraPsExecutingTask, TaskSignal)
    def onTaskSignal(self, vehicleTopic: str, task: WaraPsExecutingTask, signal: TaskSignal) -> None:
        # A task started without a description (start-task allows it) goes by its type.
        what = f'\u201c{task.description}\u201d' if task.description else task.type
        # The operator's word for it ("Abort"), as the menu shows it, not the wire value ("$abort").
        self.publishTaskSignal(vehicleTopic, task.uuid, signal, f'{SIGNAL_WORDS[signal]} on {what}')

    def publishTaskSignal(
        self,
        vehicleTopic: str,
        taskUuid: UUID,
        signal: TaskSignal,
        refusalWords: str,
    ) -> None:
        """Send one WARA-PS task signal ($enough, $abort, ...) to one executing task."""
        if self._client is None:
            # TODO
            return
        topic = f'{vehicleTopic}/exec/command'
        data = {
            'signal': signal,
            'task-uuid': str(taskUuid),
            'command': 'signal-task',
            'com-uuid': str(uuid4()),
            'sender': self._senderId,
        }
        self._publishCommand(vehicleTopic, topic, data, refusalWords=refusalWords)

    @pyqtSlot(set)
    def onAbortMissionSignal(self, vehicleTopics: set[str]):
        if self._client is None:
            # TODO
            return
        for vehicleTopic in vehicleTopics:
            self.publishAbortMissionSignal(vehicleTopic)

    def publishAbortMissionSignal(self, vehicleTopic: str):
        if self._client is None:
            # TODO
            return
        topic = f'{vehicleTopic}/tst/command'
        receiver = vehicleTopic.split('/')[-1]
        data = {
            'receiver': receiver,
            'signal': '$enough',
            'unit': f'/{receiver}',
            'command': 'signal-unit',
            'com-uuid': str(uuid4()),
            'sender': self._senderId,
        }
        self._publishCommand(vehicleTopic, topic, data, refusalWords=None)

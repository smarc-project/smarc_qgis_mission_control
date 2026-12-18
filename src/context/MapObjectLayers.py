import math
import time
from dataclasses import dataclass

from qgis.core import (
    Qgis,
    QgsDistanceArea,
    QgsFeature,
    QgsField,
    QgsFillSymbol,
    QgsGeometry,
    QgsLayerTreeGroup,
    QgsLineSymbol,
    QgsMarkerSymbol,
    QgsMessageLog,
    QgsPointXY,
    QgsProject,
    QgsProperty,
    QgsSingleSymbolRenderer,
    QgsSymbol,
    QgsSymbolLayer,
    QgsVectorLayer,
)

from qgis.PyQt import sip
from qgis.PyQt.QtCore import QObject, QTimer, QVariant, pyqtSlot
from qgis.PyQt.QtGui import QColor

from ..domain.mapobjects import MapObject, MapObjectShape, parseMapObject
from ..projectdirty import keepProjectDirtyFlag
from .FleetMapManager import VEHICLE_PROPERTY, FleetMapManager

# Red is kept for no-go zones; a message's own `color` still wins.
DEFAULT_MAP_OBJECT_COLOR = '#1e90ff'
# Area fill opacity (0-255), so the map and the vehicles show through.
AREA_FILL_ALPHA = 60
POINT_SIZE_MM = 3.0
LINE_WIDTH_MM = 0.8
# Corners of the polygon a circle is drawn as.
CIRCLE_SEGMENTS = 72
EXPIRY_CHECK_INTERVAL_MS = 1000
LOG_TAG = 'SMaRC Mission Control'
# The colour a feature is drawn in: its own, or the default.
COLOR_EXPRESSION = f'coalesce("color", \'{DEFAULT_MAP_OBJECT_COLOR}\')'
# Marks a map-objects layer group. The value is the agent's name, or 'Unassigned'
# when the object named no vehicle. An empty string does not survive a drag or a
# saved project, so the group is named and marked with that word. A vehicle whose
# name is Unassigned is this same group. The Layers panel moves a dragged group by inserting
# a copy read back from the drag data and deleting the old node, so a held group node goes
# stale; the group is looked up by this mark whenever it is needed. The mark travels with
# the copy, stays when the user renames the group, and is saved with the project, so a
# saved project's group is adopted and removed on the next map object.
# Earlier commits of this change set the mark to True on the one shared group. A project
# saved then still has that group, and it is not any vehicle's.
MAP_OBJECTS_GROUP_PROPERTY = 'smarc_qgis_mission_control/mapObjects'
LEGACY_GROUP_MARK = True
# Marks a layer the plugin made for map objects, apart from the user's own layers that land
# in its group. Saved with the project too, so a saved project's empty map-object layers are
# removed with its group instead of being moved out with the user's. The mark is the layer's
# own id, and a layer is ours only while the two match: Duplicate Layer copies custom
# properties to a clone with a new id, and that copy is the user's. A saved project keeps
# layer ids, so its layers still match.
MAP_OBJECTS_LAYER_PROPERTY = 'smarc_qgis_mission_control/mapObjectLayer'


@dataclass
class _DrawnMapObject:
    # The mark: 'Unassigned', or the agent's name. Inside a vehicle the group is
    # titled "Map objects"; this string is only the mark.
    owner: str
    layer: QgsVectorLayer
    fid: int
    # time.monotonic() at which it leaves the map; None stays until replaced or cleared.
    expiresAt: float | None
    objectId: int | None = None


class MapObjectLayers(QObject):
    """Draws WARA-PS map objects, one layer group per vehicle.

    An object with no `agent` goes in the Unassigned group, which stays visible.
    Unchecking a vehicle in the live view hides the group of that vehicle's name.
    """

    UNASSIGNED_GROUP_NAME = 'Unassigned'
    # Inside a vehicle group the objects are "Map objects". On their own, before that
    # vehicle exists, the group keeps the agent's name so it can be told apart.
    MAP_OBJECTS_GROUP_NAME = 'Map objects'
    POINT_LAYER_NAME = 'Map points'
    PATH_LAYER_NAME = 'Map paths'
    AREA_LAYER_NAME = 'Map areas'

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        # Mark ('Unassigned', or the agent name) -> the three layers. Circle and polygon share one.
        self._owners: dict[str, dict[MapObjectShape, QgsVectorLayer]] = {}
        self._drawn: dict[str, _DrawnMapObject] = {}
        # Agent names whose live-view checkbox is off. Remembered before their group exists,
        # so the first object for that vehicle arrives hidden.
        self._hiddenAgents: set[str] = set()
        # One timer for every object with a duration; a timer each would pile up
        # when something republishes markers at a high rate.
        self._expiryTimer = QTimer(self)
        self._expiryTimer.setInterval(EXPIRY_CHECK_INTERVAL_MS)
        self._expiryTimer.timeout.connect(self._removeExpiredNow)

    @pyqtSlot(str, bytes)
    def onMapObjectMessage(self, name: str, payload: bytes) -> None:
        """Draw, replace or (on an empty payload) clear the map object of that name."""
        if not payload:
            self.removeMapObject(name)
            return
        try:
            mapObject = parseMapObject(name, payload)
        except ValueError as e:
            QgsMessageLog.logMessage(
                f'Ignored map object {name}: {e}',
                LOG_TAG,
                Qgis.MessageLevel.Warning,
            )
            return
        self.showMapObject(mapObject, time.monotonic())

    def showMapObject(self, mapObject: MapObject, receivedAt: float) -> None:
        """Draw a map object, replacing the one this message updates.

        The same topic replaces, which is how a retained MQTT message works. The same
        `id` from the same vehicle replaces too, even when the topic name changed, so
        a vehicle can keep one planned path and send a new line for it.
        """
        mark = self._mark(mapObject.agent)
        for key, drawn in list(self._drawn.items()):
            sameId = (
                mapObject.objectId is not None
                and drawn.objectId == mapObject.objectId
                and drawn.owner == mark
            )
            if key == mapObject.name or sameId:
                self.removeMapObject(key)
        layer = self._layerFor(mark, mapObject.shape)

        feature = QgsFeature(layer.fields())
        feature.setGeometry(self._geometryOf(mapObject))
        feature['name'] = mapObject.name
        feature['color'] = mapObject.color
        _, [added] = layer.dataProvider().addFeatures([feature])
        layer.triggerRepaint()

        expiresAt = receivedAt + mapObject.duration if mapObject.duration > 0 else None
        self._drawn[mapObject.name] = _DrawnMapObject(
            mark, layer, added.id(), expiresAt, mapObject.objectId,
        )
        if expiresAt is not None and not self._expiryTimer.isActive():
            self._expiryTimer.start()

    @pyqtSlot(str, bool)
    def onShowOnMapChanged(self, vehicleTopic: str, shown: bool) -> None:
        """Hide or show the map objects that named this vehicle.

        The live view speaks the vehicle's whole topic. The payload's `agent` is only
        its name, the last segment, so that is what the group is marked with.
        """
        agent = FleetMapManager.agentName(vehicleTopic)
        if not agent:
            return
        if shown:
            self._hiddenAgents.discard(agent)
        else:
            self._hiddenAgents.add(agent)
        group = self._findGroup(agent)
        if group is not None:
            group.setItemVisibilityChecked(shown)

    def removeMapObject(self, name: str) -> None:
        drawn = self._drawn.pop(name, None)
        # Its layer is gone if the user removed it or started a new project.
        if drawn is None or sip.isdeleted(drawn.layer):
            return
        drawn.layer.dataProvider().deleteFeatures([drawn.fid])
        drawn.layer.triggerRepaint()

    @pyqtSlot()
    def clearMapObjects(self) -> None:
        for name in list(self._drawn):
            self.removeMapObject(name)

    def removeExpired(self, now: float) -> None:
        """Remove the map objects whose duration has run out by `now` (time.monotonic())."""
        for name, drawn in list(self._drawn.items()):
            if drawn.expiresAt is not None and drawn.expiresAt <= now:
                self.removeMapObject(name)
        if not any(drawn.expiresAt is not None for drawn in self._drawn.values()):
            self._expiryTimer.stop()

    @pyqtSlot()
    def _removeExpiredNow(self) -> None:
        self.removeExpired(time.monotonic())

    def cleanup(self) -> None:
        self._expiryTimer.stop()
        self._removeLayers()

    def _removeLayers(self) -> None:
        """Take every map-objects group out of the project, also those of a saved project.

        The user's own layers in a group stay in the project, beside where it was.
        """
        self._drawn.clear()
        self._owners.clear()
        qgs = QgsProject.instance()
        with keepProjectDirtyFlag():
            # Ours wherever they are; those the user removed, or Project > New / Exit deleted
            # before plugins unload, are no longer in the project.
            qgs.removeMapLayers([
                layer.id()
                for layer in qgs.mapLayers().values()
                if layer.customProperty(MAP_OBJECTS_LAYER_PROPERTY) == layer.id()
            ])
            # A group left in the layer tree is removed during QGIS's own teardown,
            # after its layer panel is gone, and that crashes QGIS on quit (#148).
            # One lookup is not enough. findGroups lists a parent before a group the
            # user dragged into it, and releasing the parent deletes that child. The
            # clone just inserted is still marked, so look again until none are left.
            while (groups := self._markedGroups()):
                self._releaseGroup(groups[0])
            self._foldIdleMother()

    def _foldIdleMother(self) -> None:
        """Drop the vehicle group once it holds no vehicles and no map objects.

        A user's layer that was sitting in it moves out to the root, which is where
        it ended up when the map-objects group itself lived at the root.
        """
        mother = FleetMapManager.findMother()
        if mother is None or sip.isdeleted(mother):
            return
        for child in mother.children():
            if child.customProperty(VEHICLE_PROPERTY, None) is not None:
                return
            if self._isMarkedGroup(child):
                return
        self._releaseGroup(mother)

    def _markedGroups(self) -> list[QgsLayerTreeGroup]:
        """Every map-objects group, including one saved before groups were per vehicle."""
        root = QgsProject.instance().layerTreeRoot()
        return [group for group in root.findGroups(recursive=True) if self._isMarkedGroup(group)]

    def _mark(self, agent: str | None) -> str:
        """The group's name and its mark. No agent is the Unassigned group."""
        return agent if agent else self.UNASSIGNED_GROUP_NAME

    def _findGroup(self, mark: str) -> QgsLayerTreeGroup | None:
        """That group, wherever the user dragged it, or None."""
        root = QgsProject.instance().layerTreeRoot()
        for group in root.findGroups(recursive=True):
            if group.customProperty(MAP_OBJECTS_GROUP_PROPERTY, None) == mark:
                return group
        return None

    def _releaseGroup(self, group: QgsLayerTreeGroup) -> None:
        """Remove the group. Layers of the user's that landed in it move out beside it.

        QGIS adds a new layer next to the selected one, so a user's layer lands here
        while one of ours is selected. Removing the group would take it out of the
        project too.
        """
        # Releasing a parent already deleted a group that was dragged into it.
        if sip.isdeleted(group):
            return
        parent = group.parent()
        if parent is None or sip.isdeleted(parent):
            return
        index = parent.children().index(group)
        for node in list(group.children()):
            parent.insertChildNode(index, node.clone())
            index += 1
        parent.removeChildNode(group)

    def _dropLegacyGroups(self) -> None:
        """Drop the single shared group this change used to make (mark True)."""
        root = QgsProject.instance().layerTreeRoot()
        legacy = [
            group for group in root.findGroups(recursive=True)
            if group.customProperty(MAP_OBJECTS_GROUP_PROPERTY, None) is LEGACY_GROUP_MARK
        ]
        if not legacy:
            return
        qgs = QgsProject.instance()
        with keepProjectDirtyFlag():
            for group in legacy:
                qgs.removeMapLayers(self._ourLayerIds(group))
                self._releaseGroup(group)

    def _isMarkedGroup(self, group: QgsLayerTreeGroup) -> bool:
        mark = group.customProperty(MAP_OBJECTS_GROUP_PROPERTY, None)
        return isinstance(mark, str) or mark is LEGACY_GROUP_MARK

    def _ourLayerIds(self, group: QgsLayerTreeGroup) -> list[str]:
        """Our layers in this group, not those of a map-objects group dragged inside it."""
        ids = []
        for node in group.children():
            if isinstance(node, QgsLayerTreeGroup):
                # That group is removed on its own. Taking its layers here would
                # delete them and leave the empty group behind.
                if not self._isMarkedGroup(node):
                    ids.extend(self._ourLayerIds(node))
                continue
            layer = node.layer()
            if (
                layer is not None
                and not sip.isdeleted(layer)
                and layer.customProperty(MAP_OBJECTS_LAYER_PROPERTY) == layer.id()
            ):
                ids.append(layer.id())
        return ids

    def _dropOwner(self, mark: str) -> None:
        """Forget this group's drawings and take it out, keeping the user's layers."""
        for name, drawn in list(self._drawn.items()):
            if drawn.owner == mark:
                del self._drawn[name]
        layers = self._owners.pop(mark, {})
        group = self._findGroup(mark)
        qgs = QgsProject.instance()
        with keepProjectDirtyFlag():
            layerIds = [
                layer.id() for layer in layers.values() if not sip.isdeleted(layer)
            ]
            if group is not None:
                layerIds.extend(self._ourLayerIds(group))
            if layerIds:
                qgs.removeMapLayers(list(dict.fromkeys(layerIds)))
            if group is not None and not sip.isdeleted(group):
                self._releaseGroup(group)

    def _geometryOf(self, mapObject: MapObject) -> QgsGeometry:
        points = [QgsPointXY(lon, lat) for lat, lon in mapObject.latLons]
        if mapObject.shape == MapObjectShape.POINT:
            return QgsGeometry.fromPointXY(points[0])
        if mapObject.shape == MapObjectShape.PATH:
            return QgsGeometry.fromPolylineXY(points)
        if mapObject.shape == MapObjectShape.POLYGON:
            return QgsGeometry.fromPolygonXY([points])
        return QgsGeometry.fromPolygonXY([self._circleOutline(points[0], mapObject.radius)])

    def _circleOutline(self, centre: QgsPointXY, radius: float) -> list[QgsPointXY]:
        """A circle of `radius` metres on the WGS84 ellipsoid, as lon/lat corners."""
        ellipsoid = QgsDistanceArea()
        ellipsoid.setEllipsoid('WGS84')
        return [
            ellipsoid.computeSpheroidProject(
                centre,
                radius,
                2 * math.pi * corner / CIRCLE_SEGMENTS,
            )
            for corner in range(CIRCLE_SEGMENTS + 1)
        ]

    def _layerFor(self, mark: str, shape: MapObjectShape) -> QgsVectorLayer:
        # Made on the first object for that group, so a session without any adds no
        # empty layers, and nothing is added before QGIS has finished starting.
        # Made again if the user removed any of them or started a new project;
        # what was drawn for that group is gone then, and comes back as it is sent again.
        self._dropLegacyGroups()
        layers = self._owners.get(mark)
        if layers is None or self._ownerBroken(mark):
            self._dropOwner(mark)
            self._setupOwner(mark)
            layers = self._owners[mark]
        return layers[shape]

    def _ownerBroken(self, mark: str) -> bool:
        # A group the user removed takes our layers out of the project only on the next
        # event-loop turn, so its absence counts too.
        return self._findGroup(mark) is None or any(
            sip.isdeleted(layer) for layer in self._owners[mark].values()
        )

    def _hostFor(self, mark: str) -> QgsLayerTreeGroup:
        """Where this owner's group is created: inside its vehicle, or under the mother."""
        mother = FleetMapManager.ensureMother()
        if mark != self.UNASSIGNED_GROUP_NAME:
            vehicle = FleetMapManager.groupForAgent(mark)
            if vehicle is not None:
                return vehicle
        return mother

    def _labelFor(self, mark: str) -> str:
        if mark == self.UNASSIGNED_GROUP_NAME:
            return self.UNASSIGNED_GROUP_NAME
        if FleetMapManager.groupForAgent(mark) is not None:
            return self.MAP_OBJECTS_GROUP_NAME
        return mark

    def moveObjectsUnderVehicle(self, vehicleTopic: str) -> None:
        """Nest this agent's map objects under its vehicle, or bring them back out.

        One vehicle with that name: the group sits inside it, named Map objects.
        None, or a second one (real and simulation share the name): the payload
        cannot pick, so the group goes back under the mother and keeps the name.
        """
        agent = FleetMapManager.agentName(vehicleTopic)
        group = self._findGroup(agent)
        if group is None:
            return
        vehicle = FleetMapManager.groupForAgent(agent)
        if vehicle is None:
            if self._sitsInAVehicle(group):
                self._reparent(group, FleetMapManager.ensureMother(), agent)
            return
        if group.parent() is not vehicle:
            self._reparent(group, vehicle, self.MAP_OBJECTS_GROUP_NAME)

    def _sitsInAVehicle(self, group: QgsLayerTreeGroup) -> bool:
        parent = group.parent()
        while parent is not None and not sip.isdeleted(parent):
            if isinstance(parent.customProperty(VEHICLE_PROPERTY, None), str):
                return True
            parent = parent.parent()
        return False

    def _reparent(self, group: QgsLayerTreeGroup, parent: QgsLayerTreeGroup, name: str) -> None:
        # Insert the copy first. Removing the old node drops its layers otherwise.
        group.setName(name)
        parent.addChildNode(group.clone())
        oldParent = group.parent()
        if oldParent is not None:
            oldParent.removeChildNode(group)

    def _setupOwner(self, mark: str) -> None:
        qgs = QgsProject.instance()
        # Live map objects are not the user's work: adding their layers must not
        # make QGIS ask to save an otherwise untouched project on quit.
        with keepProjectDirtyFlag():
            group = self._hostFor(mark).addGroup(self._labelFor(mark))
            group.setCustomProperty(MAP_OBJECTS_GROUP_PROPERTY, mark)
            # Hidden when the live view has unchecked a vehicle of this name. Unassigned
            # is in that set only when a vehicle is itself named Unassigned.
            group.setItemVisibilityChecked(mark not in self._hiddenAgents)

            pointLayer = self._addLayer(group, 'Point', self.POINT_LAYER_NAME, self._pointSymbol())
            pathLayer = self._addLayer(group, 'LineString', self.PATH_LAYER_NAME, self._pathSymbol())
            areaLayer = self._addLayer(group, 'Polygon', self.AREA_LAYER_NAME, self._areaSymbol())
            self._owners[mark] = {
                MapObjectShape.POINT: pointLayer,
                MapObjectShape.PATH: pathLayer,
                MapObjectShape.POLYGON: areaLayer,
                # A circle is drawn as a polygon, and WARA-PS sends both on the same -A topic.
                MapObjectShape.CIRCLE: areaLayer,
            }

    def _addLayer(
        self,
        group: QgsLayerTreeGroup,
        geometryType: str,
        layerName: str,
        symbol: QgsSymbol,
    ) -> QgsVectorLayer:
        layer = QgsVectorLayer(f'{geometryType}?crs=EPSG:4326', layerName, 'memory')
        layer.dataProvider().addAttributes([
            QgsField('name', QVariant.String),
            QgsField('color', QVariant.String),
        ])
        layer.updateFields()
        layer.setRenderer(QgsSingleSymbolRenderer(symbol))
        layer.setMapTipTemplate('<b>Map object:</b> [% "name" %]')
        # Map objects come back from the broker (they are retained); skip QGIS's
        # "temporary scratch layers will be lost" warning for them.
        layer.setCustomProperty('skipMemoryLayersCheck', 1)
        layer.setCustomProperty(MAP_OBJECTS_LAYER_PROPERTY, layer.id())
        QgsProject.instance().addMapLayer(layer, False)
        group.addLayer(layer)
        return layer

    # The symbols' own colours are what the layer tree's legend shows; each feature
    # is drawn in the colour its `color` field gives.
    def _pointSymbol(self) -> QgsMarkerSymbol:
        symbol = QgsMarkerSymbol.createSimple({
            'name': 'circle',
            'size': str(POINT_SIZE_MM),
            'color': DEFAULT_MAP_OBJECT_COLOR,
            'outline_color': 'white',
        })
        symbol.symbolLayer(0).setDataDefinedProperty(
            QgsSymbolLayer.Property.FillColor,
            QgsProperty.fromExpression(COLOR_EXPRESSION),
        )
        return symbol

    def _pathSymbol(self) -> QgsLineSymbol:
        symbol = QgsLineSymbol.createSimple({
            'line_width': str(LINE_WIDTH_MM),
            'line_color': DEFAULT_MAP_OBJECT_COLOR,
        })
        symbol.symbolLayer(0).setDataDefinedProperty(
            QgsSymbolLayer.Property.StrokeColor,
            QgsProperty.fromExpression(COLOR_EXPRESSION),
        )
        return symbol

    def _areaSymbol(self) -> QgsFillSymbol:
        fillColor = QColor(DEFAULT_MAP_OBJECT_COLOR)
        fillColor.setAlpha(AREA_FILL_ALPHA)
        symbol = QgsFillSymbol.createSimple({
            'outline_width': str(LINE_WIDTH_MM),
            'outline_color': DEFAULT_MAP_OBJECT_COLOR,
        })
        symbolLayer = symbol.symbolLayer(0)
        symbolLayer.setFillColor(fillColor)
        symbolLayer.setDataDefinedProperty(
            QgsSymbolLayer.Property.FillColor,
            QgsProperty.fromExpression(
                f"set_color_part({COLOR_EXPRESSION}, 'alpha', {AREA_FILL_ALPHA})"
            ),
        )
        symbolLayer.setDataDefinedProperty(
            QgsSymbolLayer.Property.StrokeColor,
            QgsProperty.fromExpression(COLOR_EXPRESSION),
        )
        return symbol

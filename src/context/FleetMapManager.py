from collections import deque
from dataclasses import dataclass, field

from qgis.core import (
    QgsFeature,
    QgsField,
    QgsGeometry,
    QgsLayerTreeGroup,
    QgsLineSymbol,
    QgsMapUnitScale,
    QgsMarkerSymbol,
    QgsPointXY,
    QgsProject,
    QgsProperty,
    QgsSingleSymbolRenderer,
    QgsSvgMarkerSymbolLayer,
    QgsSymbol,
    QgsSymbolLayer,
    QgsUnitTypes,
    QgsVectorLayer,
)
from qgis.utils import iface

from qgis.PyQt import sip
from qgis.PyQt.QtCore import QObject, QVariant, pyqtSignal, pyqtSlot
from qgis.PyQt.QtGui import QColor

from ..projectdirty import keepProjectDirtyFlag
from .FleetState import FleetState, VehicleState

# The mother group. A legend category of one layer cannot hold child layers,
# so the vehicle, its marker, its track and its map objects are groups and layers.
MOTHER_PROPERTY = 'smarc_qgis_mission_control/vehicleLayer'
# Value is the vehicle's topic, so a renamed or dragged group is still found.
VEHICLE_PROPERTY = 'smarc_qgis_mission_control/vehicle'
# Marks a position or track layer this class made. The value is the layer's own id,
# so a Duplicate Layer copy (new id, copied property) is the user's.
FLEET_LAYER_PROPERTY = 'smarc_qgis_mission_control/fleetLayer'

POSITION_LAYER_NAME = 'Position marker'
TRACK_LAYER_NAME = 'Track'


@dataclass
class VehicleMapObject:
    vehicleTopic: str
    positionLayer: QgsVectorLayer
    trackLayer: QgsVectorLayer
    # Positions kept for the track line, oldest first. The last one is the marker.
    points: deque[QgsPointXY] = field(default_factory=deque)
    lastLongitude: float | None = None
    lastLatitude: float | None = None
    positionFid: int | None = None
    trackFid: int | None = None


# Positions kept per vehicle; at one position a second that is about a quarter of an hour.
DEFAULT_TRACK_LENGTH = 1000

# Markers are sized in meters so they grow and shrink with the map, but held
# between these sizes on screen: big enough to find a vehicle zoomed out, small
# enough that a few vehicles side by side do not cover the map zoomed in.
VEHICLE_MARKER_MIN_SIZE_MM = 4.0
VEHICLE_MARKER_MAX_SIZE_MM = 10.0


def _screenSizeLimits(minSizeMM: float, maxSizeMM: float) -> QgsMapUnitScale:
    """QGIS's own clamp for a map-unit size: never below or above these screen millimeters."""
    limits = QgsMapUnitScale()
    limits.minSizeMMEnabled = True
    limits.minSizeMM = minSizeMM
    limits.maxSizeMMEnabled = True
    limits.maxSizeMM = maxSizeMM
    return limits


class FleetMapManager(QObject):
    vehicleDiscovered = pyqtSignal(str)
    vehicleExpired = pyqtSignal(str)
    vehicleUpdated = pyqtSignal(str)

    # The layer tree group the vehicles live in. Other code finds it by this name
    # and by MOTHER_PROPERTY.
    LAYER_NAME = 'SMaRCVehicleLayer'

    def __init__(self, fleetState: FleetState, parent: QObject | None):
        super().__init__(parent)

        self._vehicles: dict[str, VehicleMapObject] = {}
        self._trackLength = DEFAULT_TRACK_LENGTH
        self._ready = False
        # If a layer is created at this point, it will mark QgsProject as dirty. This
        # will cause a popup to appear asking the user whether they want to save or
        # discard their project changes -- even if no project is loaded!
        # The solution is to wait until QGIS is fully initialized, and only _then_ add
        # any layers.
        # However, if QGIS is already open/initialized, the layer can be created right
        # away. This happens when the plugin is reloaded.
        if iface.mainWindow().isVisible():
            # Plugin reloaded
            self._setupVehicleLayer()
        else:
            # Fresh startup
            iface.initializationCompleted.connect(self._setupVehicleLayer)

        self._fleetState = fleetState
        self._fleetState.vehicleDiscovered.connect(self.onVehicleDiscovered)
        self._fleetState.vehicleUpdated.connect(self.onVehicleUpdated)
        QgsProject.instance().readProject.connect(self._onProjectRead)

    @staticmethod
    def agentName(topic: str) -> str:
        """The vehicle's name, the last segment of its topic (`sam1`)."""
        return topic.rpartition('/')[2]

    @staticmethod
    def vehicleGroupName(topic: str) -> str:
        """`lolo1 (real)` from `.../real/lolo1`, the same words as the live view."""
        agent = FleetMapManager.agentName(topic)
        mode = topic.rpartition('/')[0].rpartition('/')[2]
        return f'{agent} ({mode})' if mode else agent

    @classmethod
    def findMother(cls) -> QgsLayerTreeGroup | None:
        root = QgsProject.instance().layerTreeRoot()
        for group in root.findGroups(recursive=True):
            if group.customProperty(MOTHER_PROPERTY, False):
                return group
        return None

    @classmethod
    def ensureMother(cls) -> QgsLayerTreeGroup:
        found = cls.findMother()
        if found is not None:
            return found
        qgs = QgsProject.instance()
        with keepProjectDirtyFlag():
            group = qgs.layerTreeRoot().insertGroup(0, cls.LAYER_NAME)
            group.setCustomProperty(MOTHER_PROPERTY, True)
        return group

    @classmethod
    def groupForAgent(cls, agent: str) -> QgsLayerTreeGroup | None:
        """The one vehicle group for that agent, or None when there isn't exactly one.

        A map object only names the agent. A real vehicle and a simulated one with the
        same name are two groups, and the object cannot belong to both.
        """
        matches = []
        root = QgsProject.instance().layerTreeRoot()
        for group in root.findGroups(recursive=True):
            topic = group.customProperty(VEHICLE_PROPERTY, None)
            if isinstance(topic, str) and FleetMapManager.agentName(topic) == agent:
                matches.append(group)
        if len(matches) == 1:
            return matches[0]
        return None

    def _dropMother(self, mother: QgsLayerTreeGroup) -> None:
        """Remove the mother. Vehicle groups go with it. Anything else moves out."""
        parent = mother.parent()
        if parent is None or sip.isdeleted(parent):
            return
        index = parent.children().index(mother)
        for node in list(mother.children()):
            if isinstance(node.customProperty(VEHICLE_PROPERTY, None), str):
                for child in list(node.children()):
                    parent.insertChildNode(index, child.clone())
                    index += 1
                continue
            parent.insertChildNode(index, node.clone())
            index += 1
        parent.removeChildNode(mother)

    def _stripSavedFleet(self) -> None:
        """Drop fleet layers and vehicle groups a saved project brought back.

        A memory layer comes back empty, and a second discover would add another
        group with the same mark. User layers are hoisted out. `_vehicles` stays.
        """
        qgs = QgsProject.instance()
        with keepProjectDirtyFlag():
            qgs.removeMapLayers([
                layer.id()
                for layer in list(qgs.mapLayers().values())
                if layer.customProperty(FLEET_LAYER_PROPERTY) == layer.id()
            ])
            mother = self.findMother()
            if mother is not None and not sip.isdeleted(mother):
                self._dropMother(mother)

    def _rebuildLiveGroups(self) -> None:
        """The groups were just removed. Make them again for vehicles already known."""
        for topic, vehicle in list(self._vehicles.items()):
            state = self._fleetState.vehicleState(topic)
            color = state.mapColor if state is not None else QColor(127, 127, 127)
            fresh = self._addVehicleLayers(topic, color)
            fresh.points = vehicle.points
            fresh.lastLatitude = vehicle.lastLatitude
            fresh.lastLongitude = vehicle.lastLongitude
            self._vehicles[topic] = fresh
            if not fresh.points:
                continue
            if state is not None:
                self._drawPosition(fresh, state)
            self._drawTrack(fresh)

    def _onProjectRead(self, _document=None) -> None:
        if not self._ready:
            return
        self._stripSavedFleet()
        self.ensureMother()
        self._rebuildLiveGroups()

    @pyqtSlot()
    def _setupVehicleLayer(self) -> None:
        self._stripSavedFleet()
        self.ensureMother()
        self._ready = True
        self._rebuildLiveGroups()

    def _makeLayer(self, uri: str, name: str) -> QgsVectorLayer:
        layer = QgsVectorLayer(uri, name, 'memory')
        layer.setCustomProperty('skipMemoryLayersCheck', 1)
        layer.setCustomProperty(FLEET_LAYER_PROPERTY, layer.id())
        return layer

    def _positionSymbol(self, vehicleTopic: str, color: QColor) -> QgsMarkerSymbol:
        # Pick icon by vehicle type encoded in the topic
        if '/subsurface/' in vehicleTopic:
            svg = ':/custom_icons/auv_marker.svg'
            size = 6
        elif '/surface/' in vehicleTopic:
            svg = ':/custom_icons/usv_marker.svg'
            size = 8
        elif '/air/' in vehicleTopic:
            svg = ':/custom_icons/uav_marker.svg'
            size = 10
        else:
            svg = ':/custom_icons/vehicle_marker.svg'
            size = 6

        symbol = QgsMarkerSymbol()
        symbol.deleteSymbolLayer(0)
        svgLayer = QgsSvgMarkerSymbolLayer(svg)
        svgLayer.setSize(size)
        svgLayer.setSizeUnit(QgsUnitTypes.RenderMetersInMapUnits)
        # #161: the marker stays between a minimum and maximum size on screen.
        svgLayer.setSizeMapUnitScale(_screenSizeLimits(
            VEHICLE_MARKER_MIN_SIZE_MM,
            VEHICLE_MARKER_MAX_SIZE_MM,
        ))
        svgLayer.setFillColor(color)
        svgLayer.setStrokeColor(color.darker(150))
        svgLayer.setStrokeWidth(0.2)
        svgLayer.setDataDefinedProperty(
            QgsSymbolLayer.PropertyAngle,
            QgsProperty.fromField('heading'),
        )
        symbol.setScaleMethod(QgsSymbol.ScaleArea)
        symbol.appendSymbolLayer(svgLayer)
        return symbol

    def _trackSymbol(self) -> QgsLineSymbol:
        # The same grey the track line used when it was a canvas rubber band.
        return QgsLineSymbol.createSimple({
            'line_color': '127,127,127,200',
            'line_width': '0.8',
        })

    def _addVehicleLayers(self, topic: str, color: QColor) -> VehicleMapObject:
        qgs = QgsProject.instance()
        with keepProjectDirtyFlag():
            mother = self.ensureMother()
            # Above any map-object group already in the mother, so the marker draws on top.
            group = mother.insertGroup(0, self.vehicleGroupName(topic))
            group.setCustomProperty(VEHICLE_PROPERTY, topic)
            group.setExpanded(True)

            position = self._makeLayer('point?crs=epsg:4326', POSITION_LAYER_NAME)
            position.dataProvider().addAttributes([
                QgsField('vehicle-name', QVariant.String),
                QgsField('heading', QVariant.Double),
                QgsField('course', QVariant.Double),
                QgsField('depth', QVariant.Double),
                QgsField('altitude', QVariant.Double),
                QgsField('speed', QVariant.Double),
                QgsField('roll', QVariant.Double),
                QgsField('pitch', QVariant.Double),
            ])
            position.updateFields()
            position.setMapTipTemplate(
                '<b>Vehicle:</b> [% array_last(string_to_array("vehicle-name", \'/\')) %]<br>'
                '<b>Heading:</b> [% round("heading", 2) %]°<br>'
                '<b>Course:</b> [% round("course", 2) %]°<br>'
                '<b>Depth:</b> [% round("depth", 2) %] m<br>'
                '<b>Altitude:</b> [% round("altitude", 2) %] m<br>'
                '<b>Speed:</b> [% round("speed", 2) %] m/s<br>'
                '<b>Roll:</b> [% round("roll", 2) %]°<br>'
                '<b>Pitch:</b> [% round("pitch", 2) %]°'
            )
            position.setRenderer(QgsSingleSymbolRenderer(self._positionSymbol(topic, color)))
            flags = position.flags()
            flags &= ~position.LayerFlag.Removable
            position.setFlags(flags)

            track = self._makeLayer('linestring?crs=epsg:4326', TRACK_LAYER_NAME)
            track.setRenderer(QgsSingleSymbolRenderer(self._trackSymbol()))
            # Deleting the track must not stop the marker. Both layers stay with the group.
            trackFlags = track.flags()
            trackFlags &= ~track.LayerFlag.Removable
            track.setFlags(trackFlags)

            # Position first, so it draws above the track. Map objects are added later, below both.
            qgs.addMapLayer(position, False)
            qgs.addMapLayer(track, False)
            group.addLayer(position)
            group.addLayer(track)
        return VehicleMapObject(topic, position, track)

    def _vehicleGroup(self, topic: str) -> QgsLayerTreeGroup | None:
        root = QgsProject.instance().layerTreeRoot()
        for group in root.findGroups(recursive=True):
            if group.customProperty(VEHICLE_PROPERTY, None) == topic:
                return group
        return None

    @pyqtSlot(str)
    def onVehicleDiscovered(self, vehicleTopic: str) -> None:
        if vehicleTopic in self._vehicles or not self._ready:
            return
        state = self._fleetState.vehicleState(vehicleTopic)
        assert state
        self._vehicles[vehicleTopic] = self._addVehicleLayers(vehicleTopic, state.mapColor)
        self.vehicleDiscovered.emit(vehicleTopic)

    @pyqtSlot(str)
    def onVehicleUpdated(self, vehicleTopic: str) -> None:
        state = self._fleetState.vehicleState(vehicleTopic)
        if state is None or vehicleTopic not in self._vehicles:
            return
        vehicle = self._vehicles[vehicleTopic]
        # Project > New deletes the layers and does not discover the vehicle again.
        if sip.isdeleted(vehicle.positionLayer) or sip.isdeleted(vehicle.trackLayer):
            vehicle = self._replaceVehicle(vehicleTopic)
        if state.latitude is None or state.longitude is None:
            return
        # A vehicle that has not moved still sends a position, with a new heading.
        moved = (
            state.latitude != vehicle.lastLatitude
            or state.longitude != vehicle.lastLongitude
        )
        if moved:
            vehicle.lastLatitude = state.latitude
            vehicle.lastLongitude = state.longitude
            vehicle.points.append(QgsPointXY(state.longitude, state.latitude))
            self._trimTrack(vehicle)
            self._drawTrack(vehicle)
        if vehicle.points:
            self._drawPosition(vehicle, state)

    def _replaceVehicle(self, topic: str) -> VehicleMapObject:
        old = self._vehicles[topic]
        group = self._vehicleGroup(topic)
        if group is not None and not sip.isdeleted(group):
            parent = group.parent()
            if parent is not None:
                with keepProjectDirtyFlag():
                    parent.removeChildNode(group)
        state = self._fleetState.vehicleState(topic)
        color = state.mapColor if state is not None else QColor(127, 127, 127)
        fresh = self._addVehicleLayers(topic, color)
        fresh.points = old.points
        fresh.lastLatitude = old.lastLatitude
        fresh.lastLongitude = old.lastLongitude
        self._vehicles[topic] = fresh
        # The caller appends a point only when the coordinate changed, so the
        # line has to be drawn from the points already kept.
        if fresh.points:
            self._drawTrack(fresh)
        return fresh

    def _drawPosition(self, vehicle: VehicleMapObject, state: VehicleState) -> None:
        layer = vehicle.positionLayer
        geometry = QgsGeometry.fromPointXY(vehicle.points[-1])
        if vehicle.positionFid is None:
            feature = QgsFeature(layer.fields())
            feature.setGeometry(geometry)
            feature['vehicle-name'] = vehicle.vehicleTopic
            feature['heading'] = state.heading
            feature['course'] = state.course
            feature['depth'] = state.depth
            feature['altitude'] = state.altitude
            feature['speed'] = state.speed
            feature['roll'] = state.roll
            feature['pitch'] = state.pitch
            _, [added] = layer.dataProvider().addFeatures([feature])
            vehicle.positionFid = added.id()
        else:
            layer.dataProvider().changeGeometryValues({vehicle.positionFid: geometry})
            fields = layer.fields()
            layer.dataProvider().changeAttributeValues({
                vehicle.positionFid: {
                    fields.indexFromName('heading'): state.heading,
                    fields.indexFromName('course'): state.course,
                    fields.indexFromName('depth'): state.depth,
                    fields.indexFromName('altitude'): state.altitude,
                    fields.indexFromName('speed'): state.speed,
                    fields.indexFromName('roll'): state.roll,
                    fields.indexFromName('pitch'): state.pitch,
                }
            })
        layer.triggerRepaint()

    def _drawTrack(self, vehicle: VehicleMapObject) -> None:
        layer = vehicle.trackLayer
        # A line wants two positions. One point is only the marker.
        if len(vehicle.points) < 2:
            if vehicle.trackFid is not None:
                layer.dataProvider().deleteFeatures([vehicle.trackFid])
                vehicle.trackFid = None
                layer.triggerRepaint()
            return
        geometry = QgsGeometry.fromPolylineXY(list(vehicle.points))
        if vehicle.trackFid is None:
            feature = QgsFeature(layer.fields())
            feature.setGeometry(geometry)
            _, [added] = layer.dataProvider().addFeatures([feature])
            vehicle.trackFid = added.id()
        else:
            layer.dataProvider().changeGeometryValues({vehicle.trackFid: geometry})
        layer.triggerRepaint()

    def setTrackLength(self, length: int) -> None:
        """Keep at most `length` positions per vehicle; 0 keeps them all."""
        self._trackLength = max(0, int(length))
        for vehicle in self._vehicles.values():
            self._trimTrack(vehicle)
            if vehicle.points and not sip.isdeleted(vehicle.trackLayer):
                self._drawTrack(vehicle)

    def _trimTrack(self, vehicle: VehicleMapObject) -> None:
        if self._trackLength == 0:
            return
        excess = len(vehicle.points) - self._trackLength
        if excess <= 0:
            return
        for _ in range(excess):
            vehicle.points.popleft()

    def _isShownOnMap(self, vehicleTopic: str) -> bool:
        """Whether the vehicle is checked in the live view.

        The vehicle's renderer category keeps that, so the track reads it
        from there instead of keeping a second copy.
        """
        renderer = self._waypointLayer.renderer()
        catIdx = renderer.categoryIndexForLabel(vehicleTopic)
        return catIdx < 0 or renderer.categories()[catIdx].renderState()

    @pyqtSlot(str, bool)
    def onShowOnMapChanged(self, vehicleTopic: str, shown: bool) -> None:
        group = self._vehicleGroup(vehicleTopic)
        if group is not None:
            with keepProjectDirtyFlag():
                group.setItemVisibilityChecked(shown)

    @pyqtSlot(str, QColor)
    def onMapColorChanged(self, vehicleTopic: str, color: QColor) -> None:
        vehicle = self._vehicles.get(vehicleTopic)
        if vehicle is None or sip.isdeleted(vehicle.positionLayer):
            return
        state = self._fleetState.vehicleState(vehicleTopic)
        if state is not None:
            state.mapColor = color
        with keepProjectDirtyFlag():
            vehicle.positionLayer.setRenderer(
                QgsSingleSymbolRenderer(self._positionSymbol(vehicleTopic, color))
            )
        vehicle.positionLayer.triggerRepaint()

    @pyqtSlot(str)
    def onLookAtRequested(self, vehicleTopic: str) -> None:
        vehicle = self._vehicles.get(vehicleTopic)
        if vehicle is None or vehicle.positionFid is None:
            return
        if sip.isdeleted(vehicle.positionLayer):
            return
        iface.mapCanvas().zoomToFeatureIds(vehicle.positionLayer, [vehicle.positionFid])
        iface.mapCanvas().zoomScale(1000)

    def clearAllVehicleMarkers(self) -> None:
        for vehicle in self._vehicles.values():
            if not sip.isdeleted(vehicle.positionLayer):
                vehicle.positionLayer.dataProvider().truncate()
                vehicle.positionLayer.triggerRepaint()
            if not sip.isdeleted(vehicle.trackLayer):
                vehicle.trackLayer.dataProvider().truncate()
                vehicle.trackLayer.triggerRepaint()
            vehicle.points.clear()
            vehicle.lastLatitude = None
            vehicle.lastLongitude = None
            vehicle.positionFid = None
            vehicle.trackFid = None

    def cleanup(self) -> None:
        self._stripSavedFleet()
        self._vehicles.clear()
        self._ready = False

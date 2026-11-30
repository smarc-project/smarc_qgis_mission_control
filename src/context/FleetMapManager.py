from collections import deque
from dataclasses import dataclass, field

from qgis.core import (
    QgsCategorizedSymbolRenderer,
    QgsFeature,
    QgsFeatureRenderer,
    QgsField,
    QgsGeometry,
    QgsMapLayer,
    QgsMapUnitScale,
    QgsMarkerSymbol,
    QgsPointXY,
    QgsProject,
    QgsProperty,
    QgsRendererCategory,
    QgsSimpleMarkerSymbolLayer,
    QgsSvgMarkerSymbolLayer,
    QgsSymbol,
    QgsSymbolLayer,
    QgsUnitTypes,
    QgsVectorLayer,
)
from qgis.gui import QgsRubberBand
from qgis.utils import iface

from qgis.PyQt import sip
from qgis.PyQt.QtCore import QObject, QTimer, QVariant, pyqtSignal, pyqtSlot
from qgis.PyQt.QtGui import QColor

from .FleetState import FleetState


@dataclass
class VehicleMapObject:
    vehicleTopic: str
    trackRubberBand: QgsRubberBand
    lastLongitude: float | None = None
    lastLatitude: float | None = None
    # Feature ids of the track, oldest first. The rubber band has one point per id.
    fids: deque[int] = field(default_factory=deque)

    @property
    def lastFid(self) -> int | None:
        return self.fids[-1] if self.fids else None


# Positions kept per vehicle; at one position a second that is about a quarter of an hour.
DEFAULT_TRACK_LENGTH = 1000

# Markers are sized in meters so they grow and shrink with the map, but held
# between these sizes on screen: big enough to find a vehicle zoomed out, small
# enough that a few vehicles side by side do not cover the map zoomed in.
VEHICLE_MARKER_MIN_SIZE_MM = 4.0
VEHICLE_MARKER_MAX_SIZE_MM = 10.0
# Track points stay smaller than the vehicle, so a long track does not bury it.
TRACK_POINT_MIN_SIZE_MM = 1.5
TRACK_POINT_MAX_SIZE_MM = 4.0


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

    # Read it through _waypointLayer, which makes it again once QGIS deletes it.
    _positionLayer: QgsVectorLayer | None
    # The removed layer's categories: each vehicle's colour and checkbox.
    _removedLayerRenderer: QgsFeatureRenderer | None

    def __init__(self, fleetState: FleetState, parent: QObject | None):
        super().__init__(parent)

        self._vehicles: dict[str, VehicleMapObject] = {}
        self._trackLength = DEFAULT_TRACK_LENGTH
        self._positionLayer = None
        self._removedLayerRenderer = None
        # Project > Open clears the project and then reads the new one in the same call,
        # so a layer made during the clear would be wiped again. Rebuild on the next
        # event-loop turn, when QGIS is done.
        self._rebuildTimer = QTimer(self)
        self._rebuildTimer.setSingleShot(True)
        self._rebuildTimer.setInterval(0)
        self._rebuildTimer.timeout.connect(self._rebuildLayerIfDeleted)
        # Not the layer's willBeDeleted: that comes from its destructor, too late to read it.
        QgsProject.instance().layerWillBeRemoved[QgsMapLayer].connect(
            self._keepCategoriesAndQueueRebuild
        )
        # If a layer is created at this point, it will mark QgsProject as dirty. This
        # will cause a popup to appear asking the user whether they want to save or
        # discard their project changes -- even if no project is loaded!
        # The solution is to wait until QGIS is fully initialized, and only _then_ add
        # any layers.
        # However, if QGIS is already open/initialized, the layer can be created right
        # away. This happens when the plugin is reloaded.
        if iface.mainWindow().isVisible():
            # Plugin reloaded
            self._setupWaypointLayer()
        else:
            # Fresh startup
            iface.initializationCompleted.connect(self._setupWaypointLayer)

        self._fleetState = fleetState
        self._fleetState.vehicleDiscovered.connect(self.onVehicleDiscovered)
        self._fleetState.vehicleUpdated.connect(self.onVehicleUpdated)

    @property
    def _waypointLayer(self) -> QgsVectorLayer | None:
        """
        The vehicle-position layer, None until QGIS has finished starting. Project > New
        or Open, or removing the layer, deletes it while vehicles are live, so it is made
        again with each vehicle at its latest position.
        """
        # Read before the timer fires, e.g. by a vehicle update while QGIS reads a project.
        self._rebuildLayerIfDeleted()
        return self._positionLayer

    # No @pyqtSlot: this QGIS refuses a decorated slot for a QgsMapLayer* signal.
    def _keepCategoriesAndQueueRebuild(self, layer: QgsMapLayer) -> None:
        if layer is not self._positionLayer:
            return
        self._removedLayerRenderer = self._positionLayer.renderer().clone()
        self._rebuildTimer.start()

    @pyqtSlot()
    def _rebuildLayerIfDeleted(self) -> None:
        if self._positionLayer is None or not sip.isdeleted(self._positionLayer):
            return
        qgs = QgsProject.instance()
        # Our layer is not the user's work: drawing it into a new or opened project
        # must not make QGIS ask to save it.
        wasDirty = qgs.isDirty()
        self._setupWaypointLayer()
        self._positionLayer.setRenderer(self._removedLayerRenderer)
        self._removedLayerRenderer = None
        # The old track points went with the layer. Restart the tracks so the lines and
        # the points agree, from where each vehicle is now.
        self.clearAllVehicleMarkers()
        for vehicleTopic in self._vehicles:
            self.onVehicleUpdated(vehicleTopic)
        qgs.setDirty(wasDirty)

    @pyqtSlot()
    def _setupWaypointLayer(self):
        qgs = QgsProject.instance()
        # Our live layer is not the user's work: adding it must not make QGIS
        # ask to save an otherwise untouched project on quit.
        wasDirty = qgs.isDirty()
        # Remove any stale layers
        matching = qgs.mapLayersByName('SMaRCVehiclePositionLayer')
        qgs.removeMapLayers([l.id() for l in matching])

        # Setup our layer
        self._positionLayer = QgsVectorLayer(
            'point?crs=epsg:4326',
            'SMaRCVehiclePositionLayer',
            'memory'
        )
        self._waypointLayer.dataProvider().addAttributes([
            QgsField('vehicle-name', QVariant.String),
            QgsField('heading', QVariant.Double),
            QgsField('course', QVariant.Double),
            QgsField('depth', QVariant.Double),
            QgsField('altitude', QVariant.Double),
            QgsField('speed', QVariant.Double),
            QgsField('roll', QVariant.Double),
            QgsField('pitch', QVariant.Double),
            QgsField('is-current', QVariant.Bool),
        ])
        self._waypointLayer.updateFields()
        # Live positions are meant to be thrown away; skip QGIS's
        # "temporary scratch layers will be lost" warning for this layer.
        self._waypointLayer.setCustomProperty('skipMemoryLayersCheck', 1)

        self._waypointLayer.setMapTipTemplate(
            '<b>Vehicle:</b> [% array_last(string_to_array("vehicle-name", \'/\')) %]<br>' \
            '<b>Heading:</b> [% round("heading", 2) %]°<br>' \
            '<b>Course:</b> [% round("course", 2) %]°<br>' \
            '<b>Depth:</b> [% round("depth", 2) %] m<br>' \
            '<b>Altitude:</b> [% round("altitude", 2) %] m<br>' \
            '<b>Speed:</b> [% round("speed", 2) %] m/s<br>' \
            '<b>Roll:</b> [% round("roll", 2) %]°<br>' \
            '<b>Pitch:</b> [% round("pitch", 2) %]°'
        )

        # Customized renderer which will colorize points for each vehicle
        self._waypointLayer.setRenderer(QgsCategorizedSymbolRenderer("vehicle-name"))

        # Register layer with project
        qgs.addMapLayer(self._waypointLayer, False)

        # Make the layer non-removable (by users)
        flags = self._waypointLayer.flags()
        flags &= ~self._waypointLayer.LayerFlag.Removable
        self._waypointLayer.setFlags(flags)

        # Insert the layer at top of layer tree
        QgsProject.instance().layerTreeRoot().insertLayer(0, self._waypointLayer)
        qgs.setDirty(wasDirty)

        #TODO auto-select/highlight newly created layer

    def _createVehicleSymbol(self, vehicleTopic: str, color: QColor) -> QgsMarkerSymbol:
        # Pick icon by vehicle type encoded in the topic
        if '/subsurface/' in vehicleTopic:
            svg = ':/custom_icons/auv_marker.svg'
            size = 6
        elif '/surface/' in vehicleTopic:
            svg = ':/custom_icons/usv_marker.svg'
            size = 8
        elif '/air/' in vehicleTopic:
            svg = ':/custom_icons/uav_marker.svg' # can be improved!
            size = 10
        elif '/command/' in vehicleTopic:
            svg = ':/custom_icons/vehicle_marker.svg'
            size = 6
        else:
            svg = ':/custom_icons/vehicle_marker.svg'
            size = 6

        symbol = QgsMarkerSymbol()
        symbol.deleteSymbolLayer(0)  # remove default circle

        # --- Full custom SVG icon: only drawn for the vehicle's latest position ---
        svg_layer = QgsSvgMarkerSymbolLayer(svg)
        svg_layer.setSize(size)
        svg_layer.setSizeUnit(QgsUnitTypes.RenderMetersInMapUnits) # alt. QgsUnitTypes.RenderMillimeters
        svg_layer.setSizeMapUnitScale(_screenSizeLimits(
            VEHICLE_MARKER_MIN_SIZE_MM,
            VEHICLE_MARKER_MAX_SIZE_MM,
        ))
        svg_layer.setFillColor(color)
        svg_layer.setStrokeColor(color.darker(150))
        svg_layer.setStrokeWidth(0.2)

        svg_layer.setDataDefinedProperty(
            QgsSymbolLayer.PropertyLayerEnabled, QgsProperty.fromExpression('"is-current"')
        )

        svg_layer.setDataDefinedProperty(
            QgsSymbolLayer.PropertyAngle,
            QgsProperty.fromField('heading')
        )

        # --- Simple arrow: drawn for every older trail point ---
        trail_layer = QgsSimpleMarkerSymbolLayer(QgsSimpleMarkerSymbolLayer.Shape.Arrow)
        # or: trail_layer = QgsSimpleMarkerSymbolLayer(QgsSimpleMarkerSymbolLayer.Shape.Circle)
        trail_layer.setSize(6)
        trail_layer.setSizeUnit(QgsUnitTypes.RenderMetersInMapUnits)
        trail_layer.setSizeMapUnitScale(_screenSizeLimits(
            TRACK_POINT_MIN_SIZE_MM,
            TRACK_POINT_MAX_SIZE_MM,
        ))
        trail_layer.setColor(color)
        trail_layer.setStrokeColor(color.darker(150))
        trail_layer.setDataDefinedProperty(
            QgsSymbolLayer.PropertyAngle, QgsProperty.fromField('heading') # omit this property for circle shape
        )
        trail_layer.setDataDefinedProperty(
            QgsSymbolLayer.PropertyLayerEnabled, QgsProperty.fromExpression('NOT "is-current"')
        )

        # Only matters for a data-defined size; the screen limits above set the zoom behaviour.
        symbol.setScaleMethod(QgsSymbol.ScaleArea)

        symbol.appendSymbolLayer(svg_layer)
        symbol.appendSymbolLayer(trail_layer)

        return symbol

    @pyqtSlot(str)
    def onVehicleDiscovered(self, vehicleTopic: str):
        if vehicleTopic not in self._vehicles:
            rb = QgsRubberBand(iface.mapCanvas())
            rb.setColor(QColor(0x7F, 0x7F, 0x7F, 200))

            state = self._fleetState.vehicleState(vehicleTopic)
            assert(state)
            
            symbol = self._createVehicleSymbol(vehicleTopic, state.mapColor)

            category = QgsRendererCategory(vehicleTopic, symbol, vehicleTopic, True) # default render state off/false
            
            # do not explode if the layer doesnt exist...
            if self._waypointLayer is None:
                print("Error: Waypoint layer not initialized")
                return
            
            renderer = self._waypointLayer.renderer()
            if renderer is None:
                print("Error: Waypoint layer has no renderer")
                return 
            
            self._waypointLayer.renderer().addCategory(category)

            vehicle = VehicleMapObject(
                vehicleTopic=vehicleTopic,
                trackRubberBand=rb,
            )
            self._vehicles[vehicleTopic] = vehicle

    @pyqtSlot(str)
    def onVehicleUpdated(self, vehicleTopic: str):
        state = self._fleetState.vehicleState(vehicleTopic)
        if state is None:
            # TODO: invalid mapping
            return

        if vehicleTopic not in self._vehicles: 
            # update probably ran before discovery, ignore...
            return

        # Before the position check: a rebuild here draws this vehicle's latest position
        # itself, and the check below then skips drawing it twice.
        if self._waypointLayer is None:
            print("Error: Waypoint layer not initialized at vehicle update!")
            return

        vehicle = self._vehicles[vehicleTopic]
        if state.latitude == vehicle.lastLatitude and \
            state.longitude == vehicle.lastLongitude:
            # Position has not changed, no need for a new waypoint
            # TODO: ignore extremely small (sub-cm) changes?
            return

        assert(state.latitude)
        assert(state.longitude)

        vehicle.lastLatitude = state.latitude
        vehicle.lastLongitude = state.longitude

        point = QgsPointXY(state.longitude, state.latitude)
        feat = QgsFeature(self._waypointLayer.fields())
        feat.setGeometry(QgsGeometry.fromPointXY(point))
        feat['vehicle-name'] = vehicleTopic
        feat['heading'] = state.heading
        feat['course'] = state.course
        feat['depth'] = state.depth
        feat['altitude'] = state.altitude
        feat['speed'] = state.speed
        feat['roll'] = state.roll
        feat['pitch'] = state.pitch
        feat['is-current'] = True

        if vehicle.lastFid is not None:
            fieldIdx = self._waypointLayer.fields().indexFromName('is-current')
            self._waypointLayer.dataProvider().changeAttributeValues({
                vehicle.lastFid: {fieldIdx: False}
        })

        self._waypointLayer.dataProvider().addFeature(feat)
        vehicle.trackRubberBand.addPoint(point)
        # addPoint shows the band again; an unchecked vehicle's track stays hidden.
        vehicle.trackRubberBand.setVisible(self._isShownOnMap(vehicleTopic))
        vehicle.fids.append(feat.id())
        self._trimTrack(vehicle)
        self._waypointLayer.triggerRepaint()

    def setTrackLength(self, length: int) -> None:
        """Keep at most `length` positions per vehicle; 0 keeps them all."""
        self._trackLength = max(0, int(length))
        for vehicle in self._vehicles.values():
            self._trimTrack(vehicle)
        if self._waypointLayer is not None:
            self._waypointLayer.triggerRepaint()

    def _trimTrack(self, vehicle: VehicleMapObject) -> None:
        if self._trackLength == 0 or self._waypointLayer is None:
            return
        excess = len(vehicle.fids) - self._trackLength
        if excess <= 0:
            return
        dropped = [vehicle.fids.popleft() for _ in range(excess)]
        self._waypointLayer.dataProvider().deleteFeatures(dropped)
        for _ in range(excess):
            vehicle.trackRubberBand.removePoint(0, doUpdate=False)
        vehicle.trackRubberBand.updatePosition()
        vehicle.trackRubberBand.update()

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
        if self._waypointLayer is None:
            print("Error: Waypoint layer not initialized on map changed!")
            return
        
        catIdx = self._waypointLayer.renderer().categoryIndexForLabel(vehicleTopic)
        if catIdx < 0:
            # TODO: should this be logged?
            return
        # The category holds the marker and the older trail points.
        self._waypointLayer.renderer().updateCategoryRenderState(catIdx, shown)
        self._waypointLayer.triggerRepaint()
        # The track line is a canvas item, not a layer feature, so it hides apart.
        vehicle = self._vehicles.get(vehicleTopic)
        if vehicle is not None:
            vehicle.trackRubberBand.setVisible(shown)

    @pyqtSlot(str, QColor)
    def onMapColorChanged(self, vehicleTopic: str, color: QColor):
        if self._waypointLayer is None:
            print("Error: Waypoint layer not initialized on map color changed!")
            return
        
        catIdx = self._waypointLayer.renderer().categoryIndexForLabel(vehicleTopic)
        if catIdx < 0:
            # TODO: should this be logged?
            return

        # symbol = QgsSymbol.defaultSymbol(self._waypointLayer.geometryType()) # old
        # symbol.setColor(color) # old
        symbol = self._createVehicleSymbol(vehicleTopic, color)

        state = self._fleetState.vehicleState(vehicleTopic)
        if state is not None:
            state.mapColor = color

        self._waypointLayer.renderer().updateCategorySymbol(catIdx, symbol)
        self._waypointLayer.triggerRepaint()

    @pyqtSlot(str)
    def onLookAtRequested(self, vehicleTopic: str):
        if vehicleTopic not in self._vehicles: return

        vehicle = self._vehicles.get(vehicleTopic)
        if vehicle is None or vehicle.lastFid is None:
            return

        if self._waypointLayer is None:
            print("Error: Waypoint layer not initialized in onLookAtRequested!")
            return

        iface.mapCanvas().zoomToFeatureIds(self._waypointLayer, [vehicle.lastFid])
        iface.mapCanvas().zoomScale(1000) # zoom to fixed scale (e.g. 1:500)

    def clearAllVehicleMarkers(self):
        if self._waypointLayer is None:
            print("Error: Waypoint layer not initialized on clear all!")
            return

        # Clear all features from the vector layer
        self._waypointLayer.dataProvider().truncate()
        self._waypointLayer.triggerRepaint()

        # Clear all rubber band tracks and reset vehicle positions
        for vehicle in self._vehicles.values():
            vehicle.trackRubberBand.reset()
            vehicle.lastLatitude = None
            vehicle.lastLongitude = None
            vehicle.fids.clear()

    def cleanup(self) -> None:
        qgs = QgsProject.instance()
        # Unloading is not the user losing the layer: no rebuild.
        qgs.layerWillBeRemoved[QgsMapLayer].disconnect(self._keepCategoriesAndQueueRebuild)
        # A rebuild queued by QGIS shutdown or Project > New or Open would put the
        # layer back after we are gone.
        self._rebuildTimer.stop()
        # Read _positionLayer: the property would make a deleted layer again.
        # Deleted already by QGIS shutdown or Project > New or Open.
        if self._positionLayer is not None and not sip.isdeleted(self._positionLayer):
            qgs.removeMapLayer(self._positionLayer.id())

        self._positionLayer = None

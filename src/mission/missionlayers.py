from qgis.core import QgsLayerTreeGroup, QgsMapLayer, QgsProject

__all__ = ["MISSION_LAYER_PROPERTY", "addMissionLayer", "isMissionLayer"]

# Marks a layer the plugin made for a mission. A mission's group also holds the user's
# own layers (QGIS adds a new layer next to the selected one), and the mark is saved with
# the project, so the group in an opened project can be cleared of our old layers alone.
MISSION_LAYER_PROPERTY = "smarc_qgis_mission_control/missionLayer"


def addMissionLayer(group: QgsLayerTreeGroup, layer: QgsMapLayer) -> None:
    """Mark `layer` as the plugin's, add it to the project and put it in `group`."""
    layer.setCustomProperty(MISSION_LAYER_PROPERTY, True)
    QgsProject.instance().addMapLayer(layer, False)
    group.addLayer(layer)


def isMissionLayer(layer: QgsMapLayer) -> bool:
    return bool(layer.customProperty(MISSION_LAYER_PROPERTY, False))

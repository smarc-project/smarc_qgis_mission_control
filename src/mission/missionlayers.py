from uuid import UUID

from qgis.core import QgsLayerTreeGroup, QgsMapLayer, QgsProject

__all__ = [
    "MISSION_GROUP_PROPERTY",
    "MISSION_LAYER_PROPERTY",
    "addMissionLayer",
    "findMissionGroup",
    "isMissionLayer",
]

# Marks a mission's layer group with its plan's uuid. The Layers panel moves a dragged
# group by inserting a copy read back from the drag data and deleting the old node, so a
# held group node goes stale; the group is looked up by this mark whenever it is needed.
# The mark travels with the copy, stays when the user renames the group, and is saved with
# the project.
MISSION_GROUP_PROPERTY = "smarc_qgis_mission_control/missionPlan"

# Marks a layer the plugin made for a mission. A mission's group also holds the user's
# own layers (QGIS adds a new layer next to the selected one), and the mark is saved with
# the project, so the group in an opened project can be cleared of our old layers alone.
# The mark is the layer's own id, and a layer is ours only while the two match: Duplicate
# Layer copies custom properties to a clone with a new id, and that copy is the user's. A
# saved project keeps layer ids, so its layers still match.
MISSION_LAYER_PROPERTY = "smarc_qgis_mission_control/missionLayer"


def addMissionLayer(group: QgsLayerTreeGroup, layer: QgsMapLayer) -> None:
    """Mark `layer` as the plugin's, add it to the project and put it in `group`."""
    layer.setCustomProperty(MISSION_LAYER_PROPERTY, layer.id())
    QgsProject.instance().addMapLayer(layer, False)
    group.addLayer(layer)


def isMissionLayer(layer: QgsMapLayer) -> bool:
    return layer.customProperty(MISSION_LAYER_PROPERTY) == layer.id()


def findMissionGroup(planUuid: UUID) -> QgsLayerTreeGroup | None:
    """The layer group of the mission `planUuid`, wherever the user moved it, or None."""
    for group in QgsProject.instance().layerTreeRoot().findGroups(recursive=True):
        if group.customProperty(MISSION_GROUP_PROPERTY) == str(planUuid):
            return group
    return None

from uuid import UUID

from qgis.core import QgsLayerTreeGroup, QgsMapLayer, QgsProject

__all__ = [
    "MISSION_GROUP_PROPERTY",
    "MISSION_LAYER_PROPERTY",
    "SHARED_GROUP_PROPERTY",
    "addMissionLayer",
    "findMissionGroup",
    "findSharedGroup",
    "isMissionLayer",
    "missionLayerIds",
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

# Marks the group that holds the missions' groups (named SMaRCMissions when we make it).
# The user may rename it; looked up by name, the next load would make a second one, and
# the renamed one would be left empty in the layer tree, which crashes QGIS on quit.
SHARED_GROUP_PROPERTY = "smarc_qgis_mission_control/sharedGroup"


def addMissionLayer(group: QgsLayerTreeGroup, layer: QgsMapLayer) -> None:
    """Mark `layer` as the plugin's, add it to the project and put it in `group`."""
    layer.setCustomProperty(MISSION_LAYER_PROPERTY, layer.id())
    QgsProject.instance().addMapLayer(layer, False)
    group.addLayer(layer)


def isMissionLayer(layer: QgsMapLayer) -> bool:
    return layer.customProperty(MISSION_LAYER_PROPERTY) == layer.id()


def missionLayerIds(group: QgsLayerTreeGroup) -> list[str]:
    """The ids of the plugin's own layers anywhere in `group`, not the user's."""
    return [
        node.layerId() for node in group.findLayers()
        if node.layer() is not None and isMissionLayer(node.layer())
    ]


def findMissionGroup(planUuid: UUID) -> QgsLayerTreeGroup | None:
    """The layer group of the mission `planUuid`, wherever the user moved it, or None."""
    groups = [
        group for group in QgsProject.instance().layerTreeRoot().findGroups(recursive=True)
        if group.customProperty(MISSION_GROUP_PROPERTY) == str(planUuid)
    ]
    # A copy of the group the user pasted carries the group's mark, but its layers got new
    # ids, so they are not ours: the group that holds our layers is the original.
    for group in groups:
        if missionLayerIds(group):
            return group
    # No group holds our layers when the user removed them all, so there is no telling the
    # original from a copy; the first one is taken.
    return groups[0] if groups else None


def findSharedGroup() -> QgsLayerTreeGroup | None:
    """The group that holds the missions' groups, whatever the user named it, or None."""
    for group in QgsProject.instance().layerTreeRoot().findGroups(recursive=True):
        if group.customProperty(SHARED_GROUP_PROPERTY, False):
            return group
    return None

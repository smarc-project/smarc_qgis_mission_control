from uuid import UUID

from qgis.core import (
    QgsLayerTreeGroup,
    QgsLayerTreeLayer,
    QgsLayerTreeNode,
    QgsMapLayer,
    QgsProject,
)

__all__ = [
    "MISSION_GROUP_PROPERTY",
    "MISSION_LAYER_PROPERTY",
    "SMARC_GROUP_NAME",
    "SMARC_GROUP_PROPERTY",
    "addMissionGroup",
    "addMissionLayer",
    "findMissionGroup",
    "findSmarcGroup",
    "missionLayerIds",
    "moveUserNodesOutOfMissionGroups",
    "removeSavedMissionLayers",
]

# Marks a mission's layer group with its plan's uuid. The Layers panel moves a dragged
# group by inserting a copy read back from the drag data and deleting the old node, so a
# held group node goes stale; the group is looked up by this mark whenever it is needed.
# The mark travels with the copy, stays when the user renames the group, and is saved with
# the project.
MISSION_GROUP_PROPERTY = "smarc_qgis_mission_control/missionGroup"

# Marks a layer the plugin made for a mission, which tells it from a layer the user put in a
# mission's group. The mark is the layer's own id, and a layer is ours only while the two
# match: Duplicate Layer copies custom properties to a clone with a new id, and that copy is
# the user's. A saved project keeps layer ids, so its layers still match.
MISSION_LAYER_PROPERTY = "smarc_qgis_mission_control/missionLayer"

# Marks the group that holds the missions' groups (named SMARC_GROUP_NAME when we make it).
# The user may rename it; looked up by name, the next load would make a second one, and
# the renamed one would be left empty in the layer tree, which crashes QGIS on quit.
SMARC_GROUP_PROPERTY = "smarc_qgis_mission_control/smarcGroup"
SMARC_GROUP_NAME = "SMaRCMissions"


def addMissionGroup(planUuid: UUID) -> QgsLayerTreeGroup:
    """The layer group of the mission `planUuid`, made in the SMaRC group if it is missing.

    The SMaRC group is made at the top of the layer tree if it is missing too.
    """
    _markGroupsSavedWithoutMarks(planUuid)
    group = findMissionGroup(planUuid)
    if group is not None:
        return group
    smarcGroup = findSmarcGroup()
    if smarcGroup is None:
        smarcGroup = QgsProject.instance().layerTreeRoot().insertGroup(0, SMARC_GROUP_NAME)
        smarcGroup.setCustomProperty(SMARC_GROUP_PROPERTY, True)
    group = smarcGroup.insertGroup(0, f"{planUuid}")
    group.setCustomProperty(MISSION_GROUP_PROPERTY, str(planUuid))
    return group


def _markGroupsSavedWithoutMarks(planUuid: UUID) -> None:
    """Mark the SMaRC group and the plan's group in a project saved before they had marks.

    Those were found by name, so they are found by name here once, and marked. Their
    layers have no mark either: the plugin's were memory layers, so an unmarked memory
    layer in the plan's group is taken as ours, and is replaced when the mission loads.
    The user's other layers in it move out like any other.
    """
    root = QgsProject.instance().layerTreeRoot()
    smarcGroup = root.findGroup(SMARC_GROUP_NAME)
    if findSmarcGroup() is None and smarcGroup is not None:
        smarcGroup.setCustomProperty(SMARC_GROUP_PROPERTY, True)
    group = root.findGroup(str(planUuid))
    if findMissionGroup(planUuid) is not None or group is None:
        return
    group.setCustomProperty(MISSION_GROUP_PROPERTY, str(planUuid))
    for node in group.findLayers():
        if node.layer() is not None and node.layer().providerType() == "memory":
            node.layer().setCustomProperty(MISSION_LAYER_PROPERTY, node.layerId())


def addMissionLayer(group: QgsLayerTreeGroup, layer: QgsMapLayer) -> None:
    """Mark `layer` as the plugin's, add it to the project and put it in `group`."""
    layer.setCustomProperty(MISSION_LAYER_PROPERTY, layer.id())
    # A memory layer: QGIS would ask on quit whether to keep its features, and the plan
    # file already keeps them. The vehicle and map object layers say the same.
    layer.setCustomProperty('skipMemoryLayersCheck', 1)
    QgsProject.instance().addMapLayer(layer, False)
    group.addLayer(layer)


def _isMissionLayer(layer: QgsMapLayer | None) -> bool:
    return layer is not None and layer.customProperty(MISSION_LAYER_PROPERTY) == layer.id()


def missionLayerIds(group: QgsLayerTreeGroup) -> list[str]:
    """The ids of the plugin's own layers anywhere in `group`, not the user's."""
    return [node.layerId() for node in group.findLayers() if _isMissionLayer(node.layer())]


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


def findSmarcGroup() -> QgsLayerTreeGroup | None:
    """The group that holds the missions' groups, whatever the user named it, or None."""
    for group in QgsProject.instance().layerTreeRoot().findGroups(recursive=True):
        if group.customProperty(SMARC_GROUP_PROPERTY, False):
            return group
    return None


def _missionGroups() -> list[QgsLayerTreeGroup]:
    """One group per plan uuid marked in the project: the original, not a pasted copy."""
    planUuids = {
        group.customProperty(MISSION_GROUP_PROPERTY)
        for group in QgsProject.instance().layerTreeRoot().findGroups(recursive=True)
    } - {None}
    return [findMissionGroup(UUID(planUuid)) for planUuid in sorted(planUuids)]


def _nextUserNode() -> tuple[QgsLayerTreeNode, QgsLayerTreeGroup] | None:
    """A node the user put in one of our groups, and the outermost of our groups it is in."""
    missionGroups = _missionGroups()
    smarcGroup = findSmarcGroup()
    ourGroups = missionGroups + ([smarcGroup] if smarcGroup is not None else [])
    for group in ourGroups:
        for node in group.children():
            if group is smarcGroup:
                ours = any(node is missionGroup for missionGroup in missionGroups)
            else:
                ours = isinstance(node, QgsLayerTreeLayer) and _isMissionLayer(node.layer())
            if ours:
                continue
            outermost = group
            while any(outermost.parent() is ourGroup for ourGroup in ourGroups):
                outermost = outermost.parent()
            return node, outermost
    return None


def _dropOurMarks(group: QgsLayerTreeGroup) -> None:
    for node in [group, *group.findGroups(recursive=True)]:
        node.removeCustomProperty(MISSION_GROUP_PROPERTY)
        node.removeCustomProperty(SMARC_GROUP_PROPERTY)


def moveUserNodesOutOfMissionGroups() -> list[QgsLayerTreeNode]:
    """Move every layer and group the user put in one of our groups to just above it.

    Our groups hold only the plan: a layer in a mission's group would look like part of the
    mission, but it is not saved with it, and reloading or closing the mission clears the
    group. A node goes above the outermost of our groups it is in, which is where the user is
    looking, and is in the user's own group when they moved our group into one. QGIS puts a
    new layer next to the selected one, so this is called after layers are added. Returns
    the moved nodes.
    """
    moved = []
    while (found := _nextUserNode()) is not None:
        node, outermost = found
        clone = node.clone()
        if isinstance(clone, QgsLayerTreeGroup) and not missionLayerIds(clone):
            # A pasted copy of one of our groups carries our marks but none of our layers:
            # it is the user's, and keeping the marks would make it look like a mission's.
            _dropOurMarks(clone)
        parent = outermost.parent()
        # The copy goes in before the node is removed, so a layer stays in the project.
        parent.insertChildNode(parent.children().index(outermost), clone)
        node.parent().removeChildNode(node)
        moved.append(clone)
    return moved


def removeSavedMissionLayers() -> None:
    """Remove the mission layers and groups a saved project brought back.

    Our layers are memory layers: a project saved with a mission open brings them back
    empty, with no mission behind them, so nothing would ever clear them. The user's
    layers and groups in our groups move out first and stay. Call it only when no mission
    is open (after the project was cleared): it removes every mission layer, open
    missions' included.
    """
    moveUserNodesOutOfMissionGroups()
    project = QgsProject.instance()
    project.removeMapLayers([
        layer.id() for layer in project.mapLayers().values() if _isMissionLayer(layer)
    ])
    for group in _missionGroups():
        group.parent().removeChildNode(group)
    smarcGroup = findSmarcGroup()
    if smarcGroup is not None:
        smarcGroup.parent().removeChildNode(smarcGroup)

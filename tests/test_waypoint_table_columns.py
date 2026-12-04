from pathlib import Path
from typing import Type

import pytest
from qgis.core import QgsApplication
from test_mission_plan_widget import _open

from qgis.PyQt.QtCore import Qt

from src.domain.missionplan import GroupKind, MissionPlan
from src.domain.tasks import AUVDepthMovePathTask, MovePathTask, Task
from src.domain.waypoints import AUVWaypoint, GeoPoint, Waypoint
from src.ui.widgets.WaypointTableWidget import WaypointTableWidget

# What a map click puts in a waypoint: every digit of a double.
CLICKED_POINTS = [
    (59.32299861234567, 18.064893245678912),
    (59.32301234567891, 18.06512345678901),
]


@pytest.mark.parametrize(
    ("taskCls", "waypointCls", "lastFieldInView"),
    [
        (MovePathTask, GeoPoint, "tolerance"),
        # Seven columns don't fit beside each other in a dock; the ones after Depth scroll.
        (AUVDepthMovePathTask, AUVWaypoint, "target_depth"),
    ],
)
def test_waypoint_coordinates_are_not_cut_off_in_the_dock(
        qgis_app: QgsApplication,
        tmp_path: Path,
        taskCls: Type[Task],
        waypointCls: Type[Waypoint],
        lastFieldInView: str,
) -> None:
    task = taskCls(
        description="survey",
        waypoints=[waypointCls(latitude=lat, longitude=lon) for lat, lon in CLICKED_POINTS],
    )
    plan = MissionPlan(name=GroupKind.SEQ.value, description="out and back", tasks=[task])
    widget, _ = _open(plan, tmp_path)
    # About as wide as the dock is in use, on a 2560 px wide screen.
    widget.resize(360, 520)
    widget.show()
    root = widget.taskListModel.index(0, 0)
    widget.ui.taskList.setCurrentIndex(widget.taskListModel.index(0, 0, root))
    qgis_app.processEvents()

    [table] = [editor for editor in widget.findChildren(WaypointTableWidget)
               if editor.isVisible()]
    view = table.ui.waypointTable
    model = view.model()
    header = view.horizontalHeader()
    fieldNames = [field.name for field in model.schema().fields]
    latitude = model.index(0, fieldNames.index("latitude"))
    assert model.data(latitude, Qt.DisplayRole) == "59.3229986"
    # Editing starts from every digit, so the waypoint stays where it was clicked.
    assert model.data(latitude, Qt.EditRole) == "59.32299861234567"
    for column in range(header.count()):
        # Narrower than its widest value, a column elides it: 59.3229…
        assert header.sectionSize(column) >= view.sizeHintForColumn(column), \
            model.headerData(column, header.orientation())
    last = fieldNames.index(lastFieldInView)
    assert header.sectionViewportPosition(last) + header.sectionSize(last) \
        <= view.viewport().width()

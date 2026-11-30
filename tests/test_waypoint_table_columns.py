import json
from pathlib import Path
from typing import Type

import pytest

from src.domain.missionplan import MissionPlan
from src.domain.tasks import AUVDepthMovePathTask, MovePathTask, Task
from src.domain.waypoints import AUVWaypoint, GeoPoint, Waypoint
from src.mission.MissionContext import MissionContext
from src.ui.widgets.MissionPlanWidget import MissionPlanWidget
from src.ui.widgets.WaypointTableWidget import WaypointTableWidget

# What a map click puts in a waypoint: every digit of a double.
CLICKED_POINTS = [
    (59.32299861234567, 18.064893245678912),
    (59.32301234567891, 18.06512345678901),
]


@pytest.mark.parametrize(
    ("taskCls", "waypointCls"),
    [(MovePathTask, GeoPoint), (AUVDepthMovePathTask, AUVWaypoint)],
)
def test_every_column_fits_its_values_in_the_dock(
        qgis_app, tmp_path: Path, taskCls: Type[Task], waypointCls: Type[Waypoint]):
    task = taskCls(
        description="survey",
        waypoints=[waypointCls(latitude=lat, longitude=lon) for lat, lon in CLICKED_POINTS],
    )
    plan = MissionPlan(name="seq", description="out and back", tasks=[task])
    path = tmp_path / "mission.json"
    path.write_text(json.dumps(plan.toJson()))
    context = MissionContext()
    widget = MissionPlanWidget(context)
    context.activeMissionChanged.connect(widget.onActiveMissionChanged)
    context.loadMissionFromFile(path)
    context.changeActiveMission(plan.uuid)
    # About as wide as the dock is in use, on a 2560 px wide screen.
    widget.resize(360, 520)
    widget.show()
    root = widget.taskListModel.index(0, 0)
    widget.ui.taskList.setCurrentIndex(widget.taskListModel.index(0, 0, root))
    qgis_app.processEvents()

    [table] = [editor for editor in widget.findChildren(WaypointTableWidget)
               if editor.isVisible()]
    view = table.ui.waypointTable
    header = view.horizontalHeader()
    for column in range(header.count()):
        # Narrower than its widest value, a column elides it: 59.3229986…
        assert header.sectionSize(column) >= view.sizeHintForColumn(column), \
            view.model().headerData(column, header.orientation())
    # Both coordinates are in view without scrolling; the short columns may scroll.
    longitude = [field.name for field in view.model().schema().fields].index("longitude")
    assert header.sectionViewportPosition(longitude) + header.sectionSize(longitude) \
        <= view.viewport().width()

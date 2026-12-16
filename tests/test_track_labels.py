"""The length label's direction marks have to be arrows the label font contains."""

from qgis.core import QgsProject

from qgis.PyQt.QtGui import QRawFont

from src.domain.missionplan import MissionPlan
from src.domain.tasks import MovePathTask
from src.mission.MissionDocument import MissionDocument
import src.mission.MissionTracks as missiontracks
from src.mission.MissionTracks import (
    _ARROW_FONT_FAMILIES,
    LEFT_DIRECTION_SYMBOL,
    LEFT_FALLBACK_SYMBOL,
    RIGHT_DIRECTION_SYMBOL,
    RIGHT_FALLBACK_SYMBOL,
)


def test_track_length_arrows_are_in_the_label_font(qgis_app, tmp_path):
    plan = MissionPlan(name="seq", description="", tasks=[MovePathTask(description="go")])
    doc = MissionDocument(plan, tmp_path / "mission.json")
    try:
        settings = doc.layerBridge.tracks._layer.labeling().settings()
        assert settings.addDirectionSymbol
        assert settings.leftDirectionSymbol == LEFT_DIRECTION_SYMBOL == "\u2190"
        assert settings.rightDirectionSymbol == RIGHT_DIRECTION_SYMBOL == "\u2192"

        raw = QRawFont.fromFont(settings.format().font())
        assert raw.isValid()
        assert raw.familyName() in _ARROW_FONT_FAMILIES
        for arrow in (settings.leftDirectionSymbol, settings.rightDirectionSymbol):
            assert not 0xE000 <= ord(arrow) <= 0xF8FF
            indexes = raw.glyphIndexesForString(arrow)
            assert indexes and indexes[0] != 0
    finally:
        QgsProject.instance().clear()


def test_a_mission_still_opens_without_an_arrow_font(qgis_app, tmp_path, monkeypatch):
    monkeypatch.setattr(missiontracks, "_ARROW_FONT_FAMILIES", ("No Such Font",))
    plan = MissionPlan(name="seq", description="", tasks=[MovePathTask(description="go")])
    doc = MissionDocument(plan, tmp_path / "mission.json")
    try:
        settings = doc.layerBridge.tracks._layer.labeling().settings()
        assert settings.leftDirectionSymbol == LEFT_FALLBACK_SYMBOL
        assert settings.rightDirectionSymbol == RIGHT_FALLBACK_SYMBOL
    finally:
        QgsProject.instance().clear()

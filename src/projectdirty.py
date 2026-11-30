from collections.abc import Iterator
from contextlib import contextmanager

from qgis.core import QgsProject
from qgis.utils import iface


@contextmanager
def keepProjectDirtyFlag() -> Iterator[None]:
    """Leave QgsProject's dirty flag as it was before the block.

    For changes to the plugin's own layers (adding, rebuilding or editing them). They are
    not the user's work: they must not make QGIS ask to save an untouched project on quit,
    and must not clear the flag of a project the user did change.
    """
    project = QgsProject.instance()
    wasDirty = project.isDirty()
    try:
        yield
    finally:
        # QGIS hands layer-tree changes to the map canvas one event-loop turn later, and
        # the app marks the project changed when the canvas's layers change. Hand them
        # over now so that mark lands inside the block; the later turn finds nothing new.
        iface.layerTreeCanvasBridge().setCanvasLayers()
        project.setDirty(wasDirty)

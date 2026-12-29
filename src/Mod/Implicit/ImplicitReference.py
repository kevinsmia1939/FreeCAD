# SPDX-License-Identifier: LGPL-2.1-or-later
"""Create a live, conventional Part subshape from a native trim selection."""
import FreeCAD as App

from ImplicitConsumers import select
from ImplicitOperands import parents


def create(root, path):
    """Make one linked edge, vertex or conventional cap in document coordinates."""
    if App.getActiveTransaction():
        raise RuntimeError("Finish the current transaction before creating a reference")
    # Use the complete path so moving an enclosing Part triggers recompute.
    for parent in parents(root):
        path = root.Name + "." + path
        root = parent
    ref = select(root, path)
    ref.require("part")
    doc = root.Document
    doc.openTransaction(App.Qt.translate("Implicit", "Create native reference"))
    transaction = App.getActiveTransaction()[1]
    try:
        obj = doc.addObject("Implicit::NativeReference", "NativeReference")
        obj.Label = App.Qt.translate("Implicit", "Native reference")
        obj.NativeElementKey = ref.geometry.getElementName("Element1", 1)
        obj.Source = (root, [ref.path])
        doc.recompute()
        if not obj.isValid() or obj.Shape.isNull():
            raise ValueError(obj.ReferenceStatus or "Could not resolve the native subelement")
        if not App.getActiveTransaction() or App.getActiveTransaction()[1] != transaction:
            raise RuntimeError("The native reference transaction changed")
        doc.commitTransaction()
        return obj
    except BaseException:
        if App.getActiveTransaction() and App.getActiveTransaction()[1] == transaction:
            doc.abortTransaction()
        raise


def selected():
    import FreeCADGui as Gui
    items = Gui.Selection.getSelectionEx("", 0)
    if len(items) != 1 or len(items[0].SubElementNames) != 1:
        raise ValueError(App.Qt.translate("Implicit", "Select one native edge, vertex or conventional cap"))
    obj = create(items[0].Object, items[0].SubElementNames[0])
    Gui.Selection.clearSelection()
    Gui.Selection.addSelection(obj)
    return obj

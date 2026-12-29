# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save real Measure annotations on a linked, editable gyroid and reopen them."""
import math
import os
import tempfile
import time
import traceback

import FreeCAD as App
import FreeCADGui as Gui
import ImplicitOCCT as native
from ImplicitConsumers import select
import MeasureGui  # noqa: F401  Register Std_Measure and its annotation providers.
from PySide import QtCore, QtWidgets

buttons = QtWidgets.QDialogButtonBox


def wait(condition, why):
    deadline = time.monotonic() + 90
    while not condition():
        assert time.monotonic() < deadline, why()
        loop = QtCore.QEventLoop()
        QtCore.QTimer.singleShot(25, loop.quit)
        loop.exec()
    Gui.updateGui()


def button(role):
    return next((box.button(role) for box in Gui.getMainWindow().findChildren(buttons)
                 if box.isVisible() and box.button(role)), None)


def measure(parent, path, expected=None):
    doc = parent.Document
    Gui.Selection.clearSelection()
    Gui.Selection.addSelection(parent, path)
    Gui.updateGui()
    before = set(doc.Objects)
    Gui.runCommand("Std_Measure")
    wait(lambda: button(buttons.Abort) and button(buttons.Apply), lambda: "No Measure task")
    Gui.updateGui()
    save, close = button(buttons.Apply), button(buttons.Abort)
    if expected:
        wait(lambda: save.isEnabled(), lambda: ("Measure refused selection", path))
        save.click()
        Gui.updateGui()
    else:
        assert not save.isEnabled() and before == set(doc.Objects)
    close.click()
    wait(lambda: not Gui.Control.activeDialog(), lambda: "Measure did not close")
    Gui.Selection.clearSelection()
    if not expected:
        assert before == set(doc.Objects)
        return
    annotation, = [o for o in set(doc.Objects) - before if o.TypeId.startswith("Measure::")]
    assert annotation.isValid() and annotation.TypeId == "Measure::Measure" + expected
    return annotation.Name


def ready(obj):
    wait(lambda: obj.Geometry and obj.Proxy._recompute_request is None,
         lambda: (obj.State, obj.BackendStatus))


def main(folder):
    doc = App.newDocument()
    doc.UndoMode = 1
    Gui.runCommand("Implicit_GyroidBoundary")
    source = doc.GyroidBoundary
    ready(source)
    source.IsoValue = .23
    root = doc.addObject("App::Part", "Cell")
    instance = doc.addObject("App::Link", "Instance")
    instance.LinkedObject = source
    root.addObject(instance)
    source.ViewObject.Visibility = False
    root.Placement = App.Placement(App.Vector(-17., 3., 12.), App.Rotation(73., 21., 38.))
    instance.LinkPlacement = App.Placement(App.Vector(1., -15., 12.), App.Rotation(-20., 4., 7.))
    doc.recompute()
    doc.commitTransaction()
    ready(source)
    sources = native.inspect_trim(source.Geometry)["sources"]
    cap = next(i for i, n in enumerate(sources, 1) if n)
    implicit = sources.index(0) + 1
    references = [select(root, "Instance." + name).path
                  for name in ("Vertex2", "Edge1", "Face%d" % cap)]
    names = [measure(root, path, mode)
             for path, mode in zip(references, ("Position", "Length", "Area"))]
    measure(root, "Instance.Face%d" % implicit)
    measure(root, "Instance.")

    def verify():
        ready(source)
        position, length, area = (doc.getObject(name) for name in names)
        for obj in (position, length, area):
            assert obj.isValid() and "Touched" not in obj.State, (obj.Name, obj.State)
        vertex, edge, face = (select(root, path).part_copy()[0] for path in references)
        assert (position.Position - vertex.Point).Length < 1.e-7
        assert math.isclose(length.Length.Value, edge.Length, rel_tol=1.e-7)
        assert math.isclose(area.Area.Value, face.Area, rel_tol=1.e-7)
        return length.Length.Value, area.Area.Value

    initial = verify()
    measurements = [doc.getObject(name) for name in names]
    assert all(o.ViewObject.isVisible() for o in measurements)
    measurements[0].ViewObject.Visibility = False

    def missing():
        for i, obj in enumerate(measurements):
            assert not obj.isValid() and not obj.ViewObject.isVisible(), (obj.Name, obj.State)
            assert obj.ViewObject.Visibility == (i > 0)

    source.MaximumCells = 2
    doc.recompute()
    doc.commitTransaction()
    missing()
    wait(lambda: source.Proxy._recompute_request is None, lambda: source.BackendStatus)
    assert not source.isValid() and "cell_budget" in source.BackendStatus
    missing()
    source.MaximumCells = 4000000
    doc.recompute()
    doc.commitTransaction()
    assert verify() == initial
    assert [o.ViewObject.isVisible() for o in measurements] == [False, True, True]
    measurements[0].ViewObject.Visibility = True
    doc.openTransaction("Edit measured level")
    source.IsoValue = .24
    doc.recompute()
    doc.commitTransaction()
    assert source.Geometry is None
    assert all(not o.ViewObject.isVisible() and not o.isValid() for o in measurements)
    changed = verify()
    assert all(o.ViewObject.isVisible() for o in measurements)
    assert changed != initial
    doc.undo()
    doc.recompute()
    assert verify() == initial
    doc.redo()
    doc.recompute()
    assert verify() == changed
    path = os.path.join(folder, "Measured.FCStd")
    doc.saveAs(path)
    App.closeDocument(doc.Name)
    doc = App.openDocument(path)
    doc.recompute()
    source, root = doc.GyroidBoundary, doc.Cell
    verify()
    App.closeDocument(doc.Name)


try:
    Gui.activateWorkbench("ImplicitModelingWorkbench")
    with tempfile.TemporaryDirectory() as work:
        main(work)
    print("Native Measure GUI checks passed", flush=True)
except BaseException:
    traceback.print_exc()
    os._exit(1)
finally:
    Gui.getMainWindow().close()

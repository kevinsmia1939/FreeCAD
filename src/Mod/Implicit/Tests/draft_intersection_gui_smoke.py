# SPDX-License-Identifier: LGPL-2.1-or-later
"""Draft hover history across a nested native trim face and a Part line."""
import os
import time
import traceback

import FreeCAD as App
import FreeCADGui as Gui
import ImplicitOCCT as native
import ImplicitTrim
import Part
from PySide import QtCore


def wait_for(obj):
    deadline = time.monotonic() + 60.
    while obj.Proxy._recompute_request is not None:
        assert time.monotonic() < deadline, "Draft recompute timeout"
        loop = QtCore.QEventLoop()
        QtCore.QTimer.singleShot(20, loop.quit)
        loop.exec()
    Gui.updateGui()
    assert obj.isValid() and obj.Geometry is not None, obj.BackendStatus


def main():
    import lazy_loader.lazy_loader
    import SketcherGui
    import TechDrawGui
    Gui.activateWorkbench("ImplicitModelingWorkbench")
    doc = App.newDocument()
    doc.UndoMode = 1
    field = doc.addObject("Implicit::Feature", "Field")
    field.Function, field.Radius = "Sphere", 1.3
    field.Center = (0., 0., 1.4)
    field.DomainMin, field.DomainMax = (-5.,)*3, (5.,)*3
    stock = doc.addObject("Part::Box", "Stock")
    stock.Length = stock.Width = stock.Height = 4.
    stock.Placement = App.Placement(App.Vector(-2., -2., -2.), App.Rotation())
    doc.recompute()
    doc.commitTransaction()
    result = ImplicitTrim.create(field, stock, "Cut", build_solid=True, hide_operands=True)
    result.ViewObject.Visibility = False
    assert result.ViewObject.Proxy._mesh is None
    obj = doc.addObject("App::Part", "Assembly")
    obj.Placement = App.Placement(App.Vector(4., -12., 3.), App.Rotation(17., -20., 5.))
    link = doc.addObject("App::Link", "Instance")
    link.LinkedObject = result
    obj.addObject(link)
    link.LinkPlacement = App.Placement(App.Vector(12., -8., -3.), App.Rotation(-21., -5., 9.))
    line = doc.addObject("Part::Feature", "Line")
    line.Shape = Part.makeLine(App.Vector(-3., 0., 1.4), App.Vector(3., 0., 1.4))
    obj.addObject(line)
    line.Placement = link.LinkPlacement
    doc.recompute()
    doc.commitTransaction()
    wait_for(result)
    Gui.activateWorkbench("DraftWorkbench")
    view = Gui.activeDocument().activeView()
    view.viewAxonometric()
    view.fitAll()
    Gui.updateGui()
    assert not result.ViewObject.Visibility and result.ViewObject.Proxy._mesh is not None
    snapper = Gui.Snapper
    snapper.active_snaps = ["Lock", "Intersection"]

    def point(x):
        return obj.Placement.multVec(link.LinkPlacement.multVec(App.Vector(x, 0., 1.4)))

    def pick(x, prefix):
        center = point(x)
        pixel = tuple(int(v) for v in view.getPointOnScreen(center))
        rows = view.getObjectsInfo(pixel) or []
        for i, row in enumerate(rows):
            if (row.get("ParentObject") == obj
                    and row.get("SubName", "").startswith(prefix)):
                snapper.snapObjectIndex = i
                return snapper.snap(pixel, active=True, noTracker=True)
        raise AssertionError((prefix, center, pixel, rows))

    def face():
        i = native.inspect_trim(result.Geometry)["sources"].index(0) + 1
        return link.Name + ".Face%d" % i

    def close(actual, x):
        assert snapper.cursorMode == "intersection", (snapper.cursorMode, snapper.snapInfo)
        assert (point(x) - actual).Length < 1.e-6, (point(x), actual)

    edge = line.Name + ".Edge1"
    old = Part.getShape

    def checked(root, path, *args, **kwargs):
        assert root != result and not path.startswith(link.Name), path
        return old(root, path, *args, **kwargs)

    Part.getShape = checked
    try:
        # Multiple objects at the same pixel. Only the line and the selected
        # implicit face take part, in either hover order.
        pick(2.6, edge)
        close(pick(1.3, face()), 1.3)
        result.ViewObject.Visibility = True
        result.ViewObject.Visibility = False
        assert result.ViewObject.Proxy._mesh is not None
        snapper.lastObj.clear()
        snapper.lastObjSubelements.clear()
        pick(1.3, face())
        close(pick(-1.3, edge), -1.3)
        assert any(";ImplicitTrimV1_" in ref[1] for ref in snapper._intersectionRefs.values())
        link.ViewObject.Visibility = False
        Gui.updateGui()
        pick(-1.3, edge)
        assert snapper.cursorMode != "intersection"
        link.ViewObject.Visibility = True
        Gui.updateGui()
        close(pick(1.3, edge), 1.3)
        field.Radius = 1.36
        doc.recompute()
        wait_for(result)
        close(pick(1.36, edge), 1.36)
        result.Operation = "Common"
        doc.recompute()
        wait_for(result)
        pick(1.36, edge)
        assert snapper.cursorMode != "intersection"
        snapper.off()
        assert not snapper._intersectionRefs
    finally:
        Part.getShape = old
    doc.removeObject(link.Name)
    doc.recompute()
    Gui.updateGui()
    assert result.ViewObject.Proxy._mesh is None
    App.closeDocument(doc.Name)
    print("Native finite Draft intersection checks passed", flush=True)


try:
    main()
except BaseException:
    traceback.print_exc()
    os._exit(1)
finally:
    Gui.getMainWindow().close()

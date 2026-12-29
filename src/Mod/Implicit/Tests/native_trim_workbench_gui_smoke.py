# SPDX-License-Identifier: LGPL-2.1-or-later
"""Real Part commands and edit history through Part containers and mapped selections."""
import os
import tempfile
import traceback

import FreeCAD as App
import FreeCADGui as Gui
import ImplicitOCCT as native
import ImplicitPartBoolean as bridge
from ImplicitConsumers import select
from ImplicitTrimGui import scheduler
import Part
from PySide import QtWidgets

from native_trim_gui_tools import choose, edit, operation, ready, wait


def source_edits(folder):
    doc = App.newDocument("NestedNative")
    doc.UndoMode = 1
    group = doc.addObject("App::Part", "Assembly")
    group.Placement = App.Placement(App.Vector(17., -41., 31.), App.Rotation(20., 15., 40.))
    field = doc.addObject("Implicit::Feature", "Ball")
    field.Function, field.Radius = "Sphere", 1.3
    field.Center = (0., 0., 1.4)
    field.DomainMin, field.DomainMax = (-5.,)*3, (5.,)*3
    group.addObject(field)
    box = doc.addObject("Part::Feature", "Stock")
    raw = Part.makeBox(4., 4., 4., App.Vector(-2., -2., -2.))
    box.Shape = raw
    group.addObject(box)
    doc.recompute()
    doc.commitTransaction()
    Gui.activateWorkbench("PartWorkbench")
    cut = operation("Part_Cut", group, box, field)
    common = operation("Part_Common", group, field, box)
    assert cut.SolidValidated and common.SolidValidated
    assert cut.Field == common.Field == field and cut.Carrier == common.Carrier == box
    center = group.Placement.multVec(field.Center)
    assert select(cut).classify(center)["state"] == "outside"
    assert select(common).classify(center)["state"] == "inside"
    other = doc.addObject("Part::Box", "Ordinary")
    doc.recompute()
    doc.commitTransaction()
    count = len(doc.Objects)
    Gui.Selection.clearSelection()
    Gui.Selection.addSelection(group)
    Gui.Selection.addSelection(other)
    Gui.runCommand("Part_Common")
    assert "native solid/boundary" in bridge._error and not Gui.Control.activeDialog()
    assert len(doc.Objects) == count and Part.getShape(group, "").isNull()
    for command, first, second, reason in (
            ("Part_Cut", field, box, "solid first"), ("Part_Fuse", field, box, "not yet supported"),
            ("Part_Common", field, cut, "native solid/boundary")):
        choose(group, first.Name + ".", second.Name + ".")
        Gui.runCommand(command)
        assert not Gui.Control.activeDialog() and reason in bridge._error, (command, bridge._error)
        assert len(doc.Objects) == count

    Gui.activateWorkbench("ImplicitModelingWorkbench")
    old = [native.trim_inputs(o.Geometry) for o in (cut, common)]
    task = edit(cut)
    assert task.primitive == field and "Radius" in task.controls
    task.controls["Radius"].setValue(1.36)
    task.clicked(QtWidgets.QDialogButtonBox.Apply)
    wait(lambda: task.job is None, lambda: task.status.text())
    assert task.owner and not task.stale, task.status.text()
    assert field.Radius.Value == 1.3 and [native.trim_inputs(o.Geometry) for o in (cut, common)] == old
    before = doc.UndoCount
    task.accept()
    assert task.closed
    ready(cut, common)
    assert doc.UndoCount == before + 1 and field.Radius.Value == 1.36
    new = [native.trim_inputs(o.Geometry) for o in (cut, common)]
    assert all(a != b for a, b in zip(old, new))
    doc.undo()
    doc.recompute()
    ready(cut, common)
    assert field.Radius.Value == 1.3 and [native.trim_inputs(o.Geometry) for o in (cut, common)] == old
    doc.redo()
    doc.recompute()
    ready(cut, common)
    assert field.Radius.Value == 1.36 and [native.trim_inputs(o.Geometry) for o in (cut, common)] == new

    field.setExpression("Radius", "1.36 mm")
    doc.recompute()
    doc.commitTransaction()
    ready(cut, common)
    task = edit(cut)
    assert not task.controls["Radius"].isEnabled()
    task.controls["Radius"].setValue(2.)
    task.accept()
    assert not task.closed and not task.job and field.Radius.Value == 1.36
    assert "expression" in task.status.text()
    task.reject()
    field.setExpression("Radius", None)
    doc.recompute()
    doc.commitTransaction()
    ready(cut, common)
    task = edit(cut)
    task.controls["Radius"].setValue(1.34)
    task.clicked(QtWidgets.QDialogButtonBox.Apply)
    job = task.job
    assert job
    doc.openTransaction("External source change")
    field.Radius = 1.32
    doc.recompute()
    doc.commitTransaction()
    assert task.stale and task.job is None and not task.owner
    task.accept()
    assert not task.closed and field.Radius.Value == 1.32
    task.reject()
    ready(cut, common)
    assert native.native_job_status(job)["state"] in ("ready", "cancelled")

    prefix = cut.Name + "."
    choose(group, prefix + "Edge4")
    selected, = Gui.Selection.getSelectionEx(doc.Name, 0)
    mapped, = selected.SubElementNames
    assert mapped.startswith(prefix + ";ImplicitTrimV1_") and mapped.endswith(".Edge4"), mapped
    Gui.runCommand("Implicit_NativeReference")
    binder = doc.NativeReference
    assert binder.Source[0] == group
    choose(group, prefix + "Edge4")
    doc.openTransaction("Reorder conventional source faces")
    box.Shape = Part.makeSolid(Part.makeShell(raw.Faces[::-1]))
    doc.recompute()
    doc.commitTransaction()
    assert cut.Geometry is None and not Gui.Selection.getSelection()
    assert not binder.isValid() and binder.Shape.isNull(), binder.ReferenceStatus
    assert "Waiting" in binder.ReferenceStatus
    ready(cut, common)
    item, = Gui.Selection.getSelectionEx(doc.Name, 0)
    current, = item.SubElementNames
    assert item.Object == group and current != mapped and current.rsplit(".", 1)[0] == mapped.rsplit(".", 1)[0]
    assert binder.isValid() and binder.NativeElementKey in current and not binder.Shape.isNull()
    shape, _ = select(group, mapped).part_copy()
    assert (binder.Shape.Vertexes[0].Point - shape.Vertexes[0].Point).Length < 1.e-7
    cut.ViewObject.ShowEdges = False
    assert not Gui.Selection.getSelection()
    cut.ViewObject.ShowEdges = True

    path = os.path.join(folder, "nested.FCStd")
    names = [obj.Name for obj in (cut, common)]
    doc.saveAs(path)
    App.closeDocument(doc.Name)
    doc = App.openDocument(path)
    doc.recompute()
    cut, common = (doc.getObject(name) for name in names)
    ready(cut, common)
    group = doc.Assembly
    assert doc.NativeReference.isValid() and not doc.NativeReference.Shape.isNull()
    assert doc.NativeReference.Source[0] == group and select(group, mapped).path == current
    task = edit(cut)
    task.controls["BuildSolid"].setChecked(False)
    task.accept()
    wait(lambda: task.job is None, lambda: task.status.text())
    assert task.closed and not cut.BuildSolid and not cut.SolidCount
    assert common.SolidValidated and doc.NativeReference.isValid()
    cut.MaximumCells = 2
    doc.recompute()
    doc.commitTransaction()
    wait(lambda: cut.Proxy._recompute_request is None, lambda: cut.BackendStatus)
    assert not cut.isValid() and cut.Geometry is None
    assert not doc.NativeReference.isValid() and doc.NativeReference.Shape.isNull()
    cut.MaximumCells = 4000000
    doc.recompute()
    doc.commitTransaction()
    ready(cut, common)
    assert doc.NativeReference.isValid() and doc.NativeReference.Shape.ShapeType == "Edge"
    App.closeDocument(doc.Name)
    assert not scheduler().requests


def active_part():
    doc = App.newDocument("ActiveGyroid")
    doc.UndoMode = 1
    group = doc.addObject("App::Part", "Cell")
    group.Placement = App.Placement(App.Vector(-17., 3., 12.), App.Rotation(73., 21., 38.))
    doc.recompute()
    doc.commitTransaction()
    view = Gui.activeDocument().activeView()
    view.setActiveObject("part", group)
    Gui.runCommand("Implicit_GyroidBoundary")
    source, = group.Group
    ready(source)
    assert source.getParentGeoFeatureGroup() == group
    assert (source.FaceCount, source.EdgeCount, source.VertexCount) == (13, 30, 19)
    stock = doc.addObject("Part::Box", "Stock")
    group.addObject(stock)
    doc.recompute()
    doc.commitTransaction()
    common = operation("Implicit_TrimCommon", group, source, stock)
    Gui.activateWorkbench("PartWorkbench")
    cut = operation("Part_Cut", group, stock, source)
    assert common.Field == cut.Field == source and common.Carrier == cut.Carrier == stock
    # Decline before the generic command opens a transaction, including
    # for the qualified solid and a link to it.
    instance = doc.addObject("App::Link", "Alias")
    instance.LinkedObject = common
    group.addObject(instance)
    doc.recompute()
    doc.commitTransaction()
    count = len(doc.Objects), doc.UndoCount
    for cmd in ("Part_Compound", "Part_Section"):
        for operand in (source, cut, instance):
            choose(group, stock.Name + ".", operand.Name + ".")
            Gui.runCommand(cmd)
            Gui.updateGui()
            assert (len(doc.Objects), doc.UndoCount) == count
            assert not App.getActiveTransaction() and not Gui.Control.activeDialog()
            assert stock.Visibility and operand.Visibility
    Gui.Selection.clearSelection()
    assert all(o.VolumeLower.Value <= 500. <= o.VolumeUpper.Value for o in (common, cut))
    before = [native.trim_inputs(o.Geometry) for o in (source, common, cut)]
    Gui.activateWorkbench("ImplicitModelingWorkbench")
    task = edit(source)
    task.controls["IsoValue"].setValue(.23)
    task.controls["Period"].setValue(10.2)
    task.accept()
    wait(lambda: task.job is None, lambda: task.status.text())
    assert task.closed, task.status.text()
    ready(source, common, cut)
    assert all(o.SurfaceErrorBound.Value <= .1 for o in (source, common, cut))
    assert common.VolumeLower.Value > 500. and cut.VolumeUpper.Value < 500.
    assert common.VolumeLower.Value + cut.VolumeLower.Value <= 1000.
    assert common.VolumeUpper.Value + cut.VolumeUpper.Value >= 1000.
    after = [native.trim_inputs(o.Geometry) for o in (source, common, cut)]
    assert all(a != b for a, b in zip(before, after))
    assert after[0][0] == after[1][0] == after[2][0]
    doc.undo()
    doc.recompute()
    ready(source, common, cut)
    assert [native.trim_inputs(o.Geometry) for o in (source, common, cut)] == before
    doc.redo()
    doc.recompute()
    ready(source, common, cut)
    assert [native.trim_inputs(o.Geometry) for o in (source, common, cut)] == after
    # Two conventional children in the very same Part still use normal
    # OCCT intersection, even with native siblings in the tree.
    second = doc.addObject("Part::Box", "SecondStock")
    second.Placement.Base = App.Vector(4., 0., 0.)
    group.addObject(second)
    doc.recompute()
    doc.commitTransaction()
    Gui.activateWorkbench("PartWorkbench")
    existing = set(doc.Objects)
    choose(group, stock.Name + ".", second.Name + ".")
    Gui.runCommand("Part_Common")
    Gui.updateGui()
    assert not Gui.Control.activeDialog()
    result, = set(doc.Objects) - existing
    assert result.TypeId in ("Part::Common", "Part::MultiCommon") and result.isValid()
    assert abs(result.Shape.Volume - 600.) < 1.e-6
    App.closeDocument(doc.Name)
    assert not scheduler().requests


try:
    Gui.activateWorkbench("ImplicitModelingWorkbench")
    active_part()
    with tempfile.TemporaryDirectory() as work:
        source_edits(work)
    print("Native mixed workbench checks passed", flush=True)
except BaseException:
    traceback.print_exc()
    os._exit(1)
finally:
    Gui.getMainWindow().close()

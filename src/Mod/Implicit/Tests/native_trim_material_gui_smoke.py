# SPDX-License-Identifier: LGPL-2.1-or-later
"""Compose editable material through Part commands, including a linked source."""
import os
import tempfile
import traceback

import FreeCAD as App
import FreeCADGui as Gui
import Implicit
from ImplicitConsumers import select
import ImplicitOCCT as native
import ImplicitPartBoolean as bridge
from ImplicitTrim import create_gyroid
from ImplicitTrimGui import TrimTask, scheduler
from PySide import QtWidgets

from native_trim_gui_tools import choose, edit, operation, ready, wait


def request(group, *objects):
    choose(group, *(obj.Name + "." for obj in objects))
    Gui.runCommand("Part_Common")
    task = bridge.current_task()
    assert isinstance(task, TrimTask) and task.composition, bridge._error
    assert task.solid.isChecked() and Gui.Control.activeDialog()
    return task


def withdrawn(results):
    for obj in results:
        assert obj.Geometry is None and not obj.FaceCount and not obj.SolidValidated, (
            obj.Name, obj.State, obj.BackendStatus)
        assert not obj.ViewObject.Proxy._elements and not obj.getSubObject("Face1")


def snapshots(results):
    return [native.trim_inputs(obj.Geometry) for obj in results]


def run(path):
    doc = App.newDocument("NestedSolids")
    doc.UndoMode = 1
    group = doc.addObject("App::Part", "Cell")
    group.Placement = App.Placement(App.Vector(-34., 81., 11.), App.Rotation(21., -35., 7.))
    doc.recompute()
    doc.commitTransaction()
    g = create_gyroid(doc, build_solid=True, container=group)
    ready(g)
    inst = doc.addObject("App::Link", "Instance")
    inst.LinkedObject = g
    inst.LinkTransform = True
    left = doc.addObject("Part::Box", "Left")
    left.Length = 6.
    right = doc.addObject("Part::Box", "Right")
    right.Length = 6.
    right.Placement.Base = App.Vector(4., 0., 0.)
    for obj in (inst, left, right):
        group.addObject(obj)
    doc.recompute()
    doc.commitTransaction()
    Gui.activateWorkbench("PartWorkbench")
    count, history = len(doc.Objects), doc.UndoCount
    task = request(group, g, left)
    task.accept()
    job = task.job
    assert job
    task.reject()
    assert task.closed and not Gui.Control.activeDialog() and task.result is None
    assert native.native_job_status(job)["state"] in ("cancelling", "cancelled", "ready")
    assert len(doc.Objects) == count and doc.UndoCount == history
    task = request(group, left, g)
    task.accept()
    assert task.job
    task.tolerance.setValue(.09)
    wait(lambda: task.job is None, lambda: task.status.text())
    assert not task.result and "changed" in task.status.text(), task.status.text()
    task.reject()
    assert len(doc.Objects) == count and doc.UndoCount == history

    a = operation("Part_Common", group, g, left)
    b = operation("Part_Common", group, right, inst)
    union = operation("Part_Fuse", group, a, b)
    diff = operation("Part_Cut", group, a, b)
    assert a.Base == g and a.Tool == left and b.Base == right and b.Tool == inst
    assert union.Operation == "Fuse" and diff.Operation == "Cut"
    assert union.Base == diff.Base == a and union.Tool == diff.Tool == b
    results = [g, a, b, union, diff]
    names = [obj.Name for obj in results]
    before = snapshots(results)
    for result, exact in zip(results, (500., 300., 300., 500., 200.), strict=True):
        assert result.SolidValidated and result.VolumeLower.Value <= exact <= result.VolumeUpper.Value
    center = group.Placement.multVec(App.Vector(7., 8., 4.))
    assert select(g).classify(center)["state"] == select(union).classify(center)["state"]
    assert select(diff).classify(center)["state"] == "outside"
    choose(group, g.Name + ".", left.Name + ".")
    Gui.runCommand("Part_Fuse")
    assert "two solids" in bridge._error and not Gui.Control.activeDialog()
    assert len(doc.Objects) == count + 4

    Gui.activateWorkbench("ImplicitModelingWorkbench")
    task = edit(diff)
    assert task.primitive is None and "IsoValue" not in task.controls
    task.controls["Operation"].setCurrentText("Common")
    task.clicked(QtWidgets.QDialogButtonBox.Apply)
    wait(lambda: task.job is None, lambda: task.status.text())
    assert task.owner and snapshots(results) == before and diff.Operation == "Cut"
    history = doc.UndoCount
    task.accept()
    ready(*results)
    assert task.closed and diff.Operation == "Common" and doc.UndoCount == history + 1
    assert diff.VolumeLower.Value <= 100. <= diff.VolumeUpper.Value
    doc.undo()
    doc.recompute()
    ready(*results)
    assert diff.Operation == "Cut" and snapshots(results) == before
    doc.redo()
    doc.recompute()
    ready(*results)
    assert diff.Operation == "Common" and diff.VolumeUpper.Value < 101.

    doc.openTransaction("Edit the shared field")
    g.IsoValue = .23
    doc.recompute()
    doc.commitTransaction()
    withdrawn(results)
    ready(*results)
    after = snapshots(results)
    assert all(x != y for x, y in zip(before, after))
    assert union.VolumeLower.Value > 500. and all(obj.SolidValidated for obj in results)
    print("Chained native material update passed", flush=True)
    doc.openTransaction("Exercise the resource limit")
    g.MaximumCells = 2
    doc.recompute()
    doc.commitTransaction()
    withdrawn(results)
    wait(lambda: not scheduler().requests, lambda: g.BackendStatus)
    withdrawn(results)
    assert all(not obj.isValid() for obj in results), [
        (obj.Name, obj.State, obj.BackendStatus) for obj in results]
    doc.undo()
    doc.recompute()
    ready(*results)
    assert snapshots(results) == after
    doc.saveAs(path)
    App.closeDocument(doc.Name)
    doc = App.openDocument(path)
    doc.recompute()
    results = [doc.getObject(name) for name in names]
    ready(*results)
    g, a, b, union, diff = results
    assert snapshots(results) == after and b.Tool == doc.Instance and b.Tool.LinkedObject == g
    for obj in results:
        status = Implicit.nativeTrimStatus(obj)
        assert status["state"] == "restored" and status["verified"], status
    doc.Instance.Scale = 2.
    doc.recompute()
    doc.commitTransaction()
    withdrawn((b, union, diff))
    assert all(not obj.isValid() for obj in (b, union, diff)) and a.isValid() and g.isValid()
    doc.Instance.Scale = 1.
    doc.recompute()
    doc.commitTransaction()
    ready(*results)
    assert snapshots(results) == after
    g.IsoValue = 0.
    doc.recompute()
    doc.commitTransaction()
    ready(*results)
    assert snapshots(results[:-1]) == before[:-1] and diff.VolumeLower.Value <= 100. <= diff.VolumeUpper.Value
    App.closeDocument(doc.Name)
    assert not scheduler().requests


try:
    Gui.activateWorkbench("ImplicitModelingWorkbench")
    with tempfile.TemporaryDirectory() as work:
        run(os.path.join(work, "chained.FCStd"))
    print("Native material workbench checks passed", flush=True)
except BaseException:
    traceback.print_exc()
    os._exit(1)
finally:
    Gui.getMainWindow().close()

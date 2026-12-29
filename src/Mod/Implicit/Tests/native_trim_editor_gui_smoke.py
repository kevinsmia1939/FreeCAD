# SPDX-License-Identifier: LGPL-2.1-or-later
"""Actual task controls, private previews and the conventional reference command."""
import os
import tempfile
import time
import traceback

import FreeCAD as App
import FreeCADGui as Gui
import Implicit
import ImplicitOCCT as native
from ImplicitConsumers import select
from PySide import QtCore, QtWidgets
from pivy import coin


buttons = QtWidgets.QDialogButtonBox


def wait(condition, why):
    deadline = time.monotonic() + 90
    while not condition():
        assert time.monotonic() < deadline, why()
        loop = QtCore.QEventLoop()
        QtCore.QTimer.singleShot(20, loop.quit)
        loop.exec()
    Gui.updateGui()


def click(role):
    def active_buttons():
        boxes = Gui.getMainWindow().findChildren(buttons)
        return [b.button(role) for b in boxes if b.isVisible() and b.button(role)
                and b.button(role).isEnabled() and not b.button(role).visibleRegion().isEmpty()]

    wait(lambda: len(active_buttons()) == 1, lambda: ("Missing task button", role))
    active_buttons()[0].click()
    Gui.updateGui()


def ready(obj):
    wait(lambda: obj.Proxy._recompute_request is None and obj.Geometry is not None,
         lambda: (obj.State, obj.BackendStatus))
    assert obj.isValid() and obj.SurfaceErrorBound.Value <= .1
    assert obj.ViewObject.Proxy._mesh is not None


def edit(obj, command=False):
    Gui.Selection.clearSelection()
    if command:
        Gui.Selection.addSelection(obj)
        Gui.runCommand("Implicit_EditNative")
    else:
        assert obj.ViewObject.Proxy.doubleClicked(obj.ViewObject)
    Gui.updateGui()
    task = obj.ViewObject.Proxy._task
    assert task and task.form.objectName() == "ImplicitTrimEditor"
    assert Gui.Control.activeDialog() and not App.getActiveTransaction()
    return task


def apply(task):
    click(buttons.Apply)
    wait(lambda: task.job is None, lambda: task.status.text())
    assert not task.closed and not App.getActiveTransaction()


def finish(task, role):
    click(role)
    wait(lambda: task.closed or not task.job, lambda: task.status.text())
    assert task.closed and not Gui.Control.activeDialog(), task.status.text()
    assert task.view._task is task.view._preview is None


def pixel(obj):
    mesh = obj.ViewObject.Proxy._mesh
    view = Gui.activeDocument().activeView()
    origin = App.Vector(*mesh["origin"])
    for i, (row, _) in enumerate(mesh["faces"], 1):
        for j in range(0, len(row), 4 * max(1, len(row) // 40)):
            p = sum((App.Vector(*mesh["points"][k]) for k in row[j:j + 3]), App.Vector()) / 3.
            local = origin + p
            x, y = view.getPointOnScreen(obj.getGlobalPlacement().multVec(local))
            pos = int(x), int(y)
            if any(hit.get("Object") == obj.Name and hit.get("Component") == "Face%d" % i
                   for hit in view.getObjectsInfo(pos) or []):
                return pos
    raise AssertionError("No current native geometry at a real viewport pixel")


def single(folder):
    doc = App.newDocument()
    doc.UndoMode = 1
    Gui.updateGui()
    Gui.runCommand("Implicit_GyroidBoundary")
    obj, = doc.Objects
    ready(obj)
    pos = pixel(obj)
    view = Gui.activeDocument().activeView()
    original = native.trim_inputs(obj.Geometry)
    before = doc.UndoCount
    task = edit(obj, command=True)
    assert not Gui.Selection.getSelection()
    number = task.controls["IsoValue"]
    length = task.controls["Length"]
    length.setLocale(QtCore.QLocale("en_US"))
    assert length.text() == "10 mm"
    # Keep eight editable digits even with compact formatting and a decimal comma.
    number.setLocale(QtCore.QLocale("de_DE"))
    line = number.findChild(QtWidgets.QLineEdit)
    for text, value in (("0,12345678", .12345678), ("0,23000000", .23)):
        line.selectAll()
        line.insert(text)
        number.interpretText()
        assert number.value() == value, (number.value(), number.text())
    assert number.text() == "0,23"
    task.controls["BuildSolid"].setChecked(True)
    apply(task)
    assert task.owner and task.view._preview is task.owner, task.status.text()
    assert native.inspect_trim(task.owner)["solid_count"] == 2
    assert "Solids 2" in task.status.text() and "mm³" in task.status.text()
    assert not obj.BuildSolid and obj.IsoValue == 0. and doc.UndoCount == before
    assert native.trim_inputs(obj.Geometry) == original
    assert not task.view._picked and not task.view._elements
    assert not any(hit.get("Object") == obj.Name for hit in view.getObjectsInfo(pos) or [])
    finish(task, buttons.Cancel)
    assert Gui.Selection.getSelection() == [obj]
    assert native.trim_inputs(obj.Geometry) == original and doc.UndoCount == before
    assert obj.ViewObject.Proxy._elements and pixel(obj)

    task = edit(obj, command=True)
    task.controls["IsoValue"].setValue(1.)
    apply(task)
    assert not task.owner and task.view._preview is None
    assert "tangen" in task.status.text().lower(), task.status.text()
    assert task.view._elements and obj.isValid() and native.trim_inputs(obj.Geometry) == original
    task.controls["IsoValue"].setValue(.23)
    task.controls["BuildSolid"].setChecked(True)
    apply(task)
    assert task.owner
    finish(task, buttons.Ok)
    assert Gui.Selection.getSelection() == [obj]
    assert obj.IsoValue == .23 and obj.SolidValidated and obj.SolidCount == 2
    assert obj.getSubObject("Solid2") and doc.UndoCount == before + 1
    edited = native.trim_inputs(obj.Geometry)
    doc.undo()
    doc.recompute()
    ready(obj)
    assert not obj.BuildSolid and native.trim_inputs(obj.Geometry) == original
    doc.redo()
    doc.recompute()
    ready(obj)
    assert obj.SolidValidated and native.trim_inputs(obj.Geometry) == edited and pixel(obj)
    Gui.Selection.clearSelection()
    Gui.Selection.addSelection(obj, "Edge1")
    Gui.runCommand("Implicit_NativeReference")
    Gui.updateGui()
    binder = doc.NativeReference
    assert binder.TypeId == "Implicit::NativeReference" and binder.isValid()
    ref = select(obj, "Edge1").path
    assert binder.NativeElementKey in ref
    binder.ViewObject.Visibility = False
    task = edit(obj)
    task.controls["IsoValue"].setValue(.24)
    finish(task, buttons.Ok)
    assert obj.IsoValue == .24 and native.trim_inputs(obj.Geometry) != edited

    def check_ref():
        assert binder.isValid() and not binder.Shape.isNull(), binder.ReferenceStatus
        edge, _ = select(obj, ref).part_copy()
        assert abs(binder.Shape.Length - edge.Length) < 1.e-7
        for a, b in zip(binder.Shape.Vertexes, edge.Vertexes):
            assert (a.Point - b.Point).Length < 1.e-7
        mapped, indexed = coin.SoPath(), coin.SoPath()
        obj.ViewObject.getDetailPath(ref, mapped)
        obj.ViewObject.getDetailPath(binder.Source[1][0], indexed)
        assert mapped.getLength() == indexed.getLength() > 0
        assert mapped.getTail().getNodeId() == indexed.getTail().getNodeId()

    check_ref()
    filepath = os.path.join(folder, "edited.FCStd")
    doc.saveAs(filepath)
    App.closeDocument(doc.Name)
    doc = App.openDocument(filepath)
    obj, binder = doc.GyroidBoundary, doc.NativeReference
    doc.recompute()
    ready(obj)
    assert Implicit.nativeTrimStatus(obj)["state"] == "restored"
    assert obj.IsoValue == .24 and obj.SolidCount == 2 and pixel(obj)
    check_ref()
    # Previews can be cancelled even while the worker is running.
    task = edit(obj)
    task.controls["Period"].setValue(5.)
    task.clicked(buttons.Apply)
    job = task.job
    assert job is not None
    Gui.getDocument(doc.Name).resetEdit()
    wait(lambda: native.native_job_status(job)["state"] in ("ready", "cancelled"),
         lambda: native.native_job_status(job))
    assert task.closed and obj.Period.Value == 10. and not Gui.Control.activeDialog()
    check_ref()
    task = edit(obj)
    task.controls["Period"].setValue(5.)
    task.clicked(buttons.Apply)
    assert task.job
    task.controls["Period"].setValue(9.)
    assert task.job is None and task.owner is None
    doc.openTransaction("External edit")
    foreign = App.getActiveTransaction()[1]
    obj.IsoValue = .23
    task.accept()
    assert task.stale and not task.job and obj.Period.Value == 10.
    assert App.getActiveTransaction()[1] == foreign
    doc.abortTransaction()
    doc.recompute()
    finish(task, buttons.Cancel)
    ready(obj)
    assert obj.IsoValue == .24
    check_ref()

    # A save during recompute has a new recipe and no topology to certify.
    # An absent graph cannot yet decide whether the edge has disappeared.
    previous = binder.Shape.Length
    doc.openTransaction("Edit just before saving")
    obj.IsoValue = .23
    doc.recompute()
    doc.commitTransaction()
    assert obj.Proxy._recompute_request and obj.Geometry is None
    assert not binder.isValid() and binder.Shape.isNull()
    pending = os.path.join(folder, "pending.FCStd")
    doc.saveAs(pending)
    App.closeDocument(doc.Name)
    doc = App.openDocument(pending)
    obj, binder = doc.GyroidBoundary, doc.NativeReference
    assert obj.Geometry is None and not binder.isValid() and binder.Shape.isNull()
    ready(obj)
    assert obj.IsoValue == .23 and native.trim_inputs(obj.Geometry) == edited
    check_ref()
    assert abs(previous - binder.Shape.Length) > .01
    print("Mid-build save and native edge recovery passed", flush=True)

    task = edit(obj, command=True)
    task.controls["Period"].setValue(5.)
    task.clicked(buttons.Apply)
    job = task.job
    assert job
    App.closeDocument(doc.Name)
    wait(lambda: task.closed and native.native_job_status(job)["state"] in ("cancelled", "ready"),
         lambda: (task.closed, native.native_job_status(job)))
    assert not App.getActiveTransaction()


try:
    Gui.activateWorkbench("ImplicitModelingWorkbench")
    assert {"Implicit_EditNative", "Implicit_NativeReference"} <= set(Gui.listCommands())
    with tempfile.TemporaryDirectory() as work:
        single(work)
    print("Native trim editor workflow checks passed", flush=True)
except BaseException:
    traceback.print_exc()
    os._exit(1)
finally:
    Gui.getMainWindow().close()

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
from PySide6.QtTest import QTest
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


def double_click_tree(obj):
    # The tree asks the view provider about opening an undo transaction
    # before dispatching a double click. Calling the Python proxy skips it.
    flags = QtCore.Qt.MatchExactly | QtCore.Qt.MatchRecursive

    def rows():
        return [(tree, item) for tree in Gui.getMainWindow().findChildren(QtWidgets.QTreeWidget)
                if tree.isVisible() for item in tree.findItems(obj.Label, flags, 0)
                if not tree.visualItemRect(item).isEmpty()]

    wait(rows, lambda: ("Missing tree item", obj.Label))
    tree, item = rows()[0]
    tree.scrollToItem(item)
    rect = tree.visualItemRect(item)
    point = rect.center()
    point.setX(min(rect.right() - 2, rect.left() + 90))
    assert tree.columnAt(point.x()) == 0 and tree.itemAt(point) == item
    click = tree.viewport(), QtCore.Qt.LeftButton, QtCore.Qt.NoModifier, point
    QTest.mouseClick(*click)
    QTest.mouseDClick(*click)
    QTest.mouseRelease(*click)
    Gui.updateGui()
    assert obj.ViewObject.Proxy._task is not None, (obj.Label, App.getActiveTransaction())
    assert not any(e.isVisible() for e in tree.findChildren(QtWidgets.QLineEdit))


def edit(obj, command=False, from_tree=False):
    Gui.Selection.clearSelection()
    if from_tree:
        double_click_tree(obj)
    elif command:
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
    mesh, face, preview = task.view._mesh, task.view._faces["Face1"], task.owner
    assert not native.same_trim(obj.Geometry, preview)
    finish(task, buttons.Ok)
    assert native.same_trim(obj.Geometry, preview)
    assert task.view._mesh is mesh and task.view._faces["Face1"] is face
    assert task.view._preview_style is None and pixel(obj)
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


def repeated_solid(folder):
    doc = App.newDocument()
    doc.UndoMode = 1
    Gui.updateGui()
    view = Gui.activeDocument().activeView()
    view.setAnimationEnabled(False)
    Gui.runCommand("Implicit_GyroidBoundary")
    obj, = doc.Objects
    ready(obj)
    assert not view.isAnimationEnabled()
    before = doc.UndoCount
    task = edit(obj, from_tree=True)
    assert doc.UndoCount == before
    task.controls["Period"].setValue(1.)
    task.controls["BuildSolid"].setChecked(True)
    apply(task)
    assert task.owner and task.view._preview is task.owner, task.status.text()
    mesh = task.view._mesh
    assert "points" not in mesh and "faces" not in mesh and "normals" not in mesh
    assert not task.view._elements and obj.Period.Value == 10.
    finish(task, buttons.Ok)
    assert doc.UndoCount == before + 1 and not App.getActiveTransaction()
    assert mesh is task.view._mesh and "faces" not in mesh
    assert obj.SolidValidated and obj.SolidCount == 1
    assert native.inspect_trim(obj.Geometry)["periodic_gyroid"]
    assert obj.VolumeLower.Value <= 500. <= obj.VolumeUpper.Value
    assert 0 < obj.SurfaceErrorBound.Value <= .1
    scene = obj.ViewObject.Proxy
    assert sum(node.coordIndex.getNum() // 4 for node in scene._faces.values()) == obj.DisplayTriangles
    refs = [select(obj, name).path for name in ("Face1", "Edge1", "Vertex1", "Shell1", "Solid1")]

    def paths():
        for ref in refs:
            path = coin.SoPath()
            obj.ViewObject.getDetailPath(ref, path)
            assert path.getLength() and obj.getSubObject(ref), ref
        assert "faces" not in obj.ViewObject.Proxy._mesh

    paths()
    before = doc.UndoCount
    unchanged = edit(obj)
    unchanged.accept()
    assert unchanged.closed and not unchanged.job
    assert before == doc.UndoCount and scene._mesh is mesh
    doc.undo()
    doc.recompute()
    ready(obj)
    assert not obj.BuildSolid and obj.Period.Value == 10.
    doc.redo()
    doc.recompute()
    ready(obj)
    assert obj.SolidValidated and obj.Period.Value == 1.
    paths()
    filename = os.path.join(folder, "repeated.FCStd")
    doc.saveAs(filename)
    App.closeDocument(doc.Name)
    doc = App.openDocument(filename)
    doc.recompute()
    obj, = doc.Objects
    ready(obj)
    assert Implicit.nativeTrimStatus(obj)["state"] == "restored"
    assert obj.SolidValidated and obj.SolidCount == 1
    assert native.inspect_trim(obj.Geometry)["periodic_gyroid"]
    paths()
    # A full 20 x 20 x 20 preview can be discarded. Exceeding the limit
    # on the following Apply must leave the reopened 1,000 periods intact.
    saved, before = obj.Geometry, doc.UndoCount
    task = edit(obj, from_tree=True)
    task.controls["Period"].setValue(.5)
    apply(task)
    assert task.owner and task.view._preview is task.owner, task.status.text()
    preview = native.inspect_trim(task.owner)
    assert preview["solid_validated"] and preview["surface_bound"] <= .1
    assert preview["face_count"] == 241 and preview["triangle_count"] <= 600000
    assert not task.view._elements and "faces" not in task.view._mesh
    for name in ("Length", "Width", "Height"):
        task.controls[name].setValue(10.5)
    apply(task)
    assert "triangle_budget" in task.status.text(), task.status.text()
    assert not task.owner and not task.view._preview and task.view._elements
    finish(task, buttons.Cancel)
    assert obj.isValid() and obj.SolidValidated and native.same_trim(saved, obj.Geometry)
    assert obj.Period.Value == 1. and doc.UndoCount == before
    paths()

    # The undo stack owns the previous solid. An exact revisit can reuse
    # it, even after a different volume request started a private worker.
    original = native._weak_trim(saved)
    del saved
    task = edit(obj)
    task.controls["Period"].setValue(2.)
    finish(task, buttons.Ok)
    assert obj.Period.Value == 2. and doc.UndoCount == before + 1
    alternate = native._weak_trim(obj.Geometry)
    task = edit(obj)
    task.controls["Period"].setValue(1.)
    task.controls["VolumeTolerance"].setValue(1.)
    task.clicked(buttons.Apply)
    assert task.job and not task.owner
    task.controls["VolumeTolerance"].setValue(0.)
    task.clicked(buttons.Apply)
    assert not task.job and native.same_trim(task.owner, native._lock_trim(original))
    assert not task.view._elements and obj.Period.Value == 2.
    finish(task, buttons.Ok)
    assert native.same_trim(obj.Geometry, native._lock_trim(original))
    assert obj.SolidValidated and doc.UndoCount == before + 2
    paths()
    doc.undo()
    doc.recompute()
    ready(obj)
    assert native.same_trim(obj.Geometry, native._lock_trim(alternate))
    doc.redo()
    doc.recompute()
    ready(obj)
    paths()
    # Clearing this disposable document's undo history must release the
    # other result. The next request for it needs a new worker.
    doc.clearUndos()
    assert native._lock_trim(alternate) is None
    task = edit(obj)
    task.controls["Period"].setValue(2.)
    task.clicked(buttons.Apply)
    assert task.job and not task.owner
    finish(task, buttons.Cancel)
    paths()
    App.closeDocument(doc.Name)


try:
    Gui.activateWorkbench("ImplicitModelingWorkbench")
    assert {"Implicit_EditNative", "Implicit_NativeReference"} <= set(Gui.listCommands())
    with tempfile.TemporaryDirectory() as work:
        single(work)
        repeated_solid(work)
    print("Native trim editor workflow checks passed", flush=True)
except BaseException:
    traceback.print_exc()
    os._exit(1)
finally:
    Gui.getMainWindow().close()

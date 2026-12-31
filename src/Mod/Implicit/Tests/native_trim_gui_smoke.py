# SPDX-License-Identifier: LGPL-2.1-or-later
"""Actual Part commands, linked recompute, Coin ray picks and save/reopen."""
import os
import struct
import tempfile
import time
import traceback

from PySide import QtCore, QtWidgets
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from pivy import coin
import FreeCAD as App
import FreeCADGui as Gui
import Part
import ImplicitOCCT as native
import ImplicitPartBoolean as bridge
import ImplicitTrim
from ImplicitTrimGui import TrimTask, scheduler


def wait(condition, message):
    deadline = time.monotonic() + 120
    while not condition():
        assert time.monotonic() < deadline, message()
        loop = QtCore.QEventLoop()
        QtCore.QTimer.singleShot(15, loop.quit)
        loop.exec()


def select(*objects):
    Gui.Selection.clearSelection()
    for obj in objects:
        Gui.Selection.addSelection(obj)


def task_for(command, a, b):
    select(a, b)
    Gui.runCommand(command)
    task = bridge.current_task()
    assert isinstance(task, TrimTask) and Gui.Control.activeDialog(), bridge._error
    assert App.getActiveTransaction() is None
    return task


def published(task):
    task.accept()
    assert task.job is not None, task.status.text()
    wait(lambda: task.job is None, lambda: task.status.text())
    if not task.closed:
        raise AssertionError(task.status.text())
    assert task.result is not None and task.result.isValid()
    return task.result


def ready(obj):
    wait(lambda: obj.Proxy._recompute_request is None, lambda: obj.BackendStatus)
    assert obj.isValid() and obj.Geometry is not None, obj.BackendStatus
    assert obj.ViewObject.PreviewState == "Checked native boundary", obj.ViewObject.PreviewState


def check_camera_depth(obj):
    # Geometry publication can precede the first rendered frame. Coin
    # updates both clipping planes during drawing. A single event pump
    # can still report the empty scene's 1..10 range on a throttled view.
    view = Gui.activeDocument().activeView()
    widgets = Gui.getMainWindow().findChildren(QOpenGLWidget)
    viewport = max((w for w in widgets if w.isVisible()), key=lambda w: w.width() * w.height())
    rendered = False

    def swapped():
        nonlocal rendered
        rendered = True

    viewport.frameSwapped.connect(swapped)
    try:
        view.redraw()
        wait(lambda: rendered, lambda: "No frame after native geometry publication")
    finally:
        viewport.frameSwapped.disconnect(swapped)
    camera = view.getCameraNode()
    eye = App.Vector(*camera.position.getValue().getValue())
    forward = view.getCameraOrientation().multVec(App.Vector(0, 0, -1))
    near, far = camera.nearDistance.getValue(), camera.farDistance.getValue()
    mesh = obj.ViewObject.Proxy._mesh
    origin = App.Vector(*mesh["origin"])
    placement = obj.Placement
    for xyz in mesh["points"]:
        depth = (placement.multVec(origin + App.Vector(*xyz)) - eye).dot(forward)
        assert near <= depth <= far, (near, depth, far)


def check_coin_buffers(renderer):
    """Check that the scene uses the audited positions and analytic normals."""
    scene = renderer._root.getChild(0)
    mesh = renderer._mesh
    assert scene.getChild(0).translation.getValue().getValue() == tuple(mesh["origin"])
    points = scene.getChild(1).point
    surface = scene.getChild(2)
    normals = surface.getChild(0).vector
    binding = surface.getChild(1)
    assert binding.value.getValue() == coin.SoNormalBinding.PER_VERTEX_INDEXED
    assert points.getNum() == len(mesh["points"])
    assert normals.getNum() == len(mesh["normals"])
    for i, point in enumerate(mesh["points"]):
        assert points[i].getValue() == tuple(point)
    for i, normal in enumerate(mesh["normals"]):
        assert normals[i].getValue() == struct.unpack("fff", struct.pack("fff", *normal))
    for i, (coords, indices) in enumerate(mesh["faces"], 1):
        node = renderer._elements["Face%d" % i]
        assert tuple(node.coordIndex.getValues()) == tuple(coords)
        assert tuple(node.normalIndex.getValues()) == tuple(indices)
    for i, chain in enumerate(mesh["edges"], 1):
        node = renderer._elements.get("Edge%d" % i)
        if node is not None:
            assert tuple(node.coordIndex.getValues()) == (*chain, -1)
    for i, index in enumerate(mesh["vertices"], 1):
        node = renderer._elements.get("Vertex%d" % i)
        if node is not None:
            assert node.startIndex.getValue() == index and node.numPoints.getValue() == 1


def picks(obj, curved=True):
    view = Gui.activeDocument().activeView()
    view.viewAxonometric()
    view.fitAll()
    Gui.updateGui()
    renderer = obj.ViewObject.Proxy
    info = native.inspect_trim(obj.Geometry)
    mesh = renderer._mesh
    assert mesh and not obj.ViewObject.ShowChartEdges
    check_coin_buffers(renderer)
    for i, chart in enumerate(info["chart_edges"], 1):
        assert ("Edge" + str(i) in renderer._elements) != chart
    assert any(info["chart_edges"]) == curved
    for name in renderer._elements:
        detail = coin.SoPath()
        obj.ViewObject.getDetailPath(name, detail)
        assert detail.getLength() and obj.getSubObject(name) is not None, name
    # Coin stores binary32 coordinates. Include the same translation node
    # before projecting a real scene point back to a viewport pixel.
    origin = App.Vector(*mesh["origin"])

    def hit(name, target):
        x, y = view.getPointOnScreen(obj.Placement.multVec(origin + target))
        for dx, dy in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)):
            hits = view.getObjectsInfo((int(x)+dx, int(y)+dy)) or []
            if any(row.get("Object") == obj.Name and row.get("Component") == name for row in hits):
                return True
        return False

    points = [App.Vector(*p) for p in mesh["points"]]
    selected = []
    for field in (True, False):
        face_found = False
        for index, (coords, _) in enumerate(mesh["faces"], 1):
            if (info["sources"][index-1] == 0) != field:
                continue
            name = "Face" + str(index)
            # Sample centroids of multiple interior triangles. A back-facing
            # patch can be occluded at some angles of the axonometric view.
            for j in range(0, len(coords), 4*max(1, len(coords)//256)):
                a, b, c = (points[k] for k in coords[j:j+3])
                if hit(name, (a+b+c)*(1./3.)):
                    selected.append(name)
                    face_found = True
                    break
            if face_found:
                break
        assert face_found, ("missing native face pick", field)
    targets = {}
    for kind in ("Edge", "Vertex"):
        for name in renderer._elements:
            if not name.startswith(kind):
                continue
            index = int(name[len(kind):])-1
            if kind == "Edge":
                chain = mesh["edges"][index]
                middle = len(chain)//2
                target = (points[chain[middle-1]] + points[chain[middle]])*.5
            else:
                target = points[mesh["vertices"][index]]
            if hit(name, target):
                selected.append(name)
                targets[kind] = name, target
                break
        else:
            raise AssertionError("Missing native viewport pick for " + kind)
    select()
    for name in selected:
        Gui.Selection.addSelection(obj, name)
    entries = Gui.Selection.getSelectionEx()
    assert len(entries) == 1 and set(entries[0].SubElementNames) == set(selected)
    assert len(entries[0].SubObjects) == 4
    assert all(value.getElementTypes() == ["Element"] for value in entries[0].SubObjects)
    # Appearance changes must preserve the audited surface and its pick paths.
    # Hiding a layer retires its picks and just those selection highlights.
    before = renderer._elements.copy()
    display = obj.ViewObject
    for prop, node in (("SurfaceColor", renderer._material.diffuseColor),
                       ("EdgeColor", renderer._edge_color.rgb)):
        original = getattr(display, prop)
        setattr(display, prop, (.75, .25, .5))
        assert node[0].getValue() == (.75, .25, .5)
        setattr(display, prop, original)
    remaining = set(selected)
    for kind, prop in (("Edge", "ShowEdges"), ("Vertex", "ShowVertices")):
        name, target = targets[kind]
        setattr(display, prop, False)
        Gui.updateGui()
        assert not hit(name, target) and name not in renderer._elements
        assert int(before[name].this) not in renderer._picked
        remaining.remove(name)
        assert set(Gui.Selection.getSelectionEx()[0].SubElementNames) == remaining
    display.ShowEdges, display.ShowVertices = True, True
    Gui.updateGui()
    for name, target in targets.values():
        assert hit(name, target)
    select()
    obj.ViewObject.ShowChartEdges = True
    assert len(renderer._elements) == obj.FaceCount + obj.EdgeCount + obj.VertexCount
    obj.ViewObject.ShowChartEdges = False
    assert mesh is renderer._mesh
    assert all(renderer._elements[name] is node for name, node in before.items())
    obj.ViewObject.Visibility = False
    assert not renderer._elements and renderer._mesh is None
    obj.ViewObject.Visibility = True
    assert renderer._mesh is not None
    path = os.environ.get("IMPLICIT_TRIM_SCREENSHOT")
    if path:
        Gui.Selection.clearPreselection()
        Gui.updateGui()
        if not curved:
            suffix = "-gyroid.png" if obj.Placement.isIdentity() else "-placed.png"
            path = os.path.splitext(path)[0] + suffix
        view.saveImage(path, 1024, 832, "White")
    print("Native trim Coin picks passed", selected, flush=True)


def edit_during_rebuild(obj):
    doc, name = obj.Document, obj.Name
    before = native.trim_inputs(obj.Geometry)
    doc.openTransaction("Edit period")
    obj.Period = 5.
    doc.recompute()
    doc.commitTransaction()
    request = obj.Proxy._recompute_request
    assert request and obj.Geometry is None and not obj.DisplayTriangles
    wait(lambda: request.job is not None, lambda: obj.BackendStatus)
    old_job = request.job
    doc.undo()
    doc.recompute()
    ready(obj)
    assert obj.Period.Value == 10. and native.trim_inputs(obj.Geometry) == before
    wait(lambda: native.native_job_status(old_job)["state"] in ("cancelled", "ready"),
         lambda: native.native_job_status(old_job))
    doc.redo()
    doc.recompute()
    request = obj.Proxy._recompute_request
    assert request and obj.Period.Value == 5.
    wait(lambda: request.job is not None, lambda: obj.BackendStatus)
    doc.openTransaction("Delete while rebuilding")
    doc.removeObject(name)
    doc.commitTransaction()
    assert not doc.Objects and not scheduler().requests
    doc.undo()
    doc.recompute()
    obj = doc.getObject(name)
    ready(obj)
    assert obj.Period.Value == 5. and native.trim_inputs(obj.Geometry) != before
    assert obj.DisplayTriangles == native.inspect_trim(obj.Geometry)["triangle_count"]
    doc.undo()
    doc.recompute()
    ready(obj)
    assert obj.Period.Value == 10. and native.trim_inputs(obj.Geometry) == before
    return obj


def default_gyroid():
    doc = App.newDocument("EditableGyroid")
    doc.UndoMode = 1
    Gui.updateGui()
    view = Gui.activeDocument().activeView()
    view.setAnimationEnabled(True)
    bar = Gui.getMainWindow().findChild(QtWidgets.QToolBar, "Implicit Modelling")
    assert bar and bar.isVisible()
    button = bar.widgetForAction(next(action for action in bar.actions()
                                      if action.objectName() == "Implicit_AddGyroid"))
    assert [bytes(a.property("CommandName")) for a in button.menu().actions()] == [
        b"Implicit_GyroidBoundary", b"Implicit_NativeGyroid", b"Implicit_Gyroid"]
    button.click()
    assert len(doc.Objects) == 1
    obj = doc.Objects[0]
    assert obj.Proxy._recompute_request and not obj.OutList
    ready(obj)
    assert view.isAnimationEnabled()
    assert obj.Length.Value == obj.Width.Value == obj.Height.Value == obj.Period.Value == 10.
    assert obj.IsoValue == 0 and obj.PointContacts == 2
    assert (obj.FaceCount,obj.EdgeCount,obj.VertexCount) == (13,30,19)
    assert obj.SurfaceErrorBound.Value <= .1
    check_camera_depth(obj)
    picks(obj, False)
    name = obj.Name
    doc.undo()
    assert not doc.Objects
    doc.redo()
    doc.recompute()
    obj = doc.getObject(name)
    ready(obj)
    obj = edit_during_rebuild(obj)
    obj.ViewObject.ShowContacts = True
    info = native.inspect_trim(obj.Geometry)
    renderer = obj.ViewObject.Proxy
    for i, point in enumerate(info["point_contacts"], 1):
        assert ("ContactVertex%d" % i in renderer._elements) == (point["vertex"] == 0)
    obj.Operation, obj.IsoValue = "Cut", 1.5
    doc.recompute()
    wait(lambda: obj.Proxy._recompute_request is None, lambda: obj.BackendStatus)
    assert obj.isValid() and obj.Geometry is not None, obj.BackendStatus
    assert not obj.FaceCount and not obj.DisplayTriangles and obj.PointContacts == 8
    assert obj.ViewObject.PreviewState == obj.BackendStatus == "Analytic contact only"
    assert set(renderer._elements) == {"ContactVertex%d" % i for i in range(1, 9)}
    obj.ViewObject.ShowContacts = False
    obj.Operation = "Common"
    obj.IsoValue = .21
    obj.Period = 11.
    obj.Length = 9.
    doc.recompute()
    assert obj.Geometry is None and not obj.ViewObject.Proxy._elements
    ready(obj)
    with tempfile.TemporaryDirectory() as work:
        path = os.path.join(work,"EditableGyroid.FCStd")
        doc.saveAs(path)
        App.closeDocument(doc.Name)
        doc = App.openDocument(path)
        obj = doc.getObject(name)
        wait(lambda: obj.Geometry is not None,lambda: obj.BackendStatus)
        ready(obj)
        assert len(doc.Objects) == 1 and obj.Period.Value == 11. and obj.IsoValue == .21
        check_camera_depth(obj)
        obj.Placement = App.Placement(App.Vector(17.,-11.,4.),
                                      App.Rotation(App.Vector(.2,.3,.1),23.))
        doc.recompute()
        ready(obj)
        picks(obj, False)
        # Select the one-object gyroid itself as a finite field, including
        # its edited placement, using a cylinder entirely in its domain.
        carrier = doc.addObject("Part::Cylinder", "InnerCylinder")
        carrier.Placement = obj.Placement.multiply(
            App.Placement(App.Vector(5., 5., 1.), App.Rotation()))
        carrier.Radius, carrier.Height = 2., 8.
        doc.recompute()
        doc.commitTransaction()
        common = published(task_for("Part_Common", carrier, obj))
        assert common.Field == obj and common.Carrier == carrier
        ready(common)
        assert common.FaceCount > 1 and common.SurfaceErrorBound.Value <= .1
        # A failed upstream worker must also invalidate linked geometry whose
        # mathematical inputs did not change. Only the source work limit changed.
        original = native.trim_inputs(common.Geometry)
        obj.MaximumCells = 3
        doc.recompute()
        wait(lambda: not scheduler().requests, lambda: obj.BackendStatus)
        assert not obj.isValid() and not common.isValid()
        assert common.Geometry is None and not common.ViewObject.Proxy._elements
        assert not common.SurfaceErrorBound.Value and not common.FaceCount
        obj.MaximumCells = 4000000
        doc.recompute()
        wait(lambda: obj.Proxy._recompute_request is None, lambda: obj.BackendStatus)
        assert obj.isValid() and obj.Geometry is not None
        assert not obj.ViewObject.Visibility and obj.ViewObject.PreviewState == "Hidden"
        ready(common)
        assert native.trim_inputs(common.Geometry) == original
        App.closeDocument(doc.Name)
    assert not scheduler().requests


def contact_picks():
    doc = App.newDocument("TrimContactPicks")
    field = doc.addObject("Implicit::Feature", "Ball")
    field.Function, field.Radius = "Sphere", 1.
    field.DomainMin, field.DomainMax = (-4.,)*3, (4.,)*3
    carrier = doc.addObject("Part::Feature", "Tool")
    carrier.Shape = Part.makeCylinder(1., 2., App.Vector(0, 0, -1.))
    doc.recompute()
    doc.commitTransaction()
    result = ImplicitTrim.create(field, carrier, hide_operands=True)
    proxy = result.ViewObject.Proxy
    view = Gui.activeDocument().activeView()
    view.viewTop()

    def pick(name, sample):
        overlay = proxy._mesh["contacts"]
        world = App.Vector(*overlay["points"][sample]) + App.Vector(*overlay["origin"])
        x, y = view.getPointOnScreen(world)
        assert any(row.get("Object") == result.Name and row.get("Component") == name
                   for dx in range(-2, 3) for dy in range(-2, 3)
                   for row in view.getObjectsInfo((int(x)+dx, int(y)+dy)) or []), name
        path = coin.SoPath()
        result.ViewObject.getDetailPath(name, path)
        assert path.getLength() and result.getSubObject(name)
        select()
        Gui.Selection.addSelection(result, name)
        entry, = Gui.Selection.getSelectionEx()
        assert list(entry.SubElementNames) == [name] and entry.SubObjects[0]

    assert not result.ViewObject.ShowContacts and not result.EdgeCount and not result.VertexCount
    original = native.trim_inputs(result.Geometry)
    result.ViewObject.ShowContacts = True
    view.fitAll()
    Gui.updateGui()
    assert result.CurveContacts == 1 and result.PointContacts == 2
    chain, = proxy._mesh["contacts"]["curves"]
    pick("ContactEdge1", chain[len(chain)//8])
    result.ViewObject.ShowContacts = False
    assert not Gui.Selection.getSelection() and "contacts" not in proxy._mesh
    assert native.trim_inputs(result.Geometry) == original

    # A purely exterior tangency has a pickable point and no material,
    # including after a worker recompute that replaces all previous picks.
    carrier.Shape = Part.makeBox(1., 2., 2., App.Vector(1., -1., -1.))
    doc.recompute()
    wait(lambda: result.Proxy._recompute_request is None, lambda: result.BackendStatus)
    assert result.isValid() and result.Geometry is not None, result.BackendStatus
    assert result.PointContacts == 1 and not result.CurveContacts
    assert not result.FaceCount and not result.DisplayTriangles and not proxy._elements
    assert "Show Contacts" in result.ViewObject.PreviewState
    result.ViewObject.ShowContacts = True
    assert set(proxy._elements) == {"ContactVertex1"}
    assert result.ViewObject.PreviewState == "Analytic contact only"
    Gui.updateGui()
    pick("ContactVertex1", 0)
    result.ViewObject.ShowContacts = False
    assert not proxy._elements and not Gui.Selection.getSelection()
    App.closeDocument(doc.Name)


def qualified_solids():
    import Implicit
    doc = App.newDocument("QualifiedGyroid")
    doc.UndoMode = 1
    Gui.updateGui()
    Gui.runCommand("Implicit_GyroidBoundary")
    obj, = doc.Objects
    ready(obj)
    name = obj.Name
    assert not obj.BuildSolid and not obj.SolidValidated
    doc.openTransaction("Build material")
    obj.BuildSolid = True
    doc.recompute()
    doc.commitTransaction()
    assert obj.Geometry is None and not obj.ViewObject.Proxy._elements
    ready(obj)
    assert obj.SolidValidated and obj.SolidCount == obj.ShellCount == 1
    assert obj.VolumeLower.Value < 500. < obj.VolumeUpper.Value
    assert obj.getSubObject("Shell1") and obj.getSubObject("Solid1")
    picks(obj, False)
    doc.undo()
    doc.recompute()
    ready(obj)
    assert not obj.BuildSolid and obj.getSubObject("Solid1") is None
    assert not obj.SolidValidated and not obj.VolumeUpper.Value
    doc.redo()
    doc.recompute()
    ready(obj)
    assert obj.SolidValidated and obj.getSubObject("Solid1")
    # Supersede an active solid build with a build that cannot qualify.
    # Neither worker may leave the former solid or its view in the document.
    obj.Period = 5.
    doc.recompute()
    request = obj.Proxy._recompute_request
    wait(lambda: request.job is not None, lambda: obj.BackendStatus)
    job = request.job
    obj.Period, obj.MaximumVolumeCells = 10., 1
    doc.recompute()
    wait(lambda: obj.Proxy._recompute_request is None, lambda: obj.BackendStatus)
    wait(lambda: native.native_job_status(job)["state"] in ("cancelled", "ready"),
         lambda: native.native_job_status(job))
    assert "body_volume_budget" in obj.BackendStatus, obj.BackendStatus
    assert not obj.isValid() and obj.Geometry is None and not obj.ViewObject.Proxy._elements
    assert not obj.SolidValidated and not obj.SolidCount and not obj.VolumeUpper.Value
    assert obj.getSubObject("Shell1") is None and obj.getSubObject("Solid1") is None
    obj.MaximumVolumeCells, obj.IsoValue = 1000000, .21
    obj.Placement = App.Placement(App.Vector(17., -11., 4.),
                                  App.Rotation(App.Vector(.2, .3, .1), 23.))
    doc.recompute()
    ready(obj)
    assert obj.SolidValidated and obj.SolidCount == 2
    inputs = native.trim_inputs(obj.Geometry)
    with tempfile.TemporaryDirectory() as work:
        path = os.path.join(work, "QualifiedGyroid.FCStd")
        doc.saveAs(path)
        App.closeDocument(doc.Name)
        doc = App.openDocument(path)
        obj = doc.getObject(name)
        wait(lambda: obj.Geometry is not None, lambda: obj.BackendStatus)
        ready(obj)
        assert obj.BuildSolid and obj.SolidValidated and obj.SolidCount == 2
        assert inputs == native.trim_inputs(obj.Geometry) and not obj.Placement.isIdentity()
        solids = native.inspect_trim(obj.Geometry)["solids"]
        for index in (1, 2):
            element = obj.getSubObject(f"Solid{index}")
            for j, other in enumerate(solids, 1):
                point = obj.Placement.multVec(App.Vector(*other["interior"]))
                q = Implicit.classifyNative(element, tuple(point), .00001)
                assert q["state"] == ("inside" if index == j else "outside"), q
                assert q["material_validated"] and q["solid_validated"]
                assert q["selected_solid"] == index and q["region"] == (j if j == index else 0)
        check_coin_buffers(obj.ViewObject.Proxy)
        obj.IsoValue = 0.
        doc.recompute()
        assert scheduler().requests
        App.closeDocument(doc.Name)
        assert not scheduler().requests


def linked_solids():
    from math import pi
    doc = App.newDocument("QualifiedCylinder")
    doc.UndoMode = 1
    field = doc.addObject("Implicit::Feature", "Gyroid")
    field.Function, field.Period, field.IsoValue = "Gyroid", 10., 0.
    field.DomainMin, field.DomainMax = (0, 0, 0), (10, 10, 10)
    carrier = doc.addObject("Part::Cylinder", "Cylinder")
    carrier.Placement.Base = App.Vector(5., 5., 0.)
    carrier.Radius, carrier.Height = 3., 10.
    doc.recompute()
    doc.commitTransaction()
    Gui.activateWorkbench("PartWorkbench")
    task = task_for("Part_Common", field, carrier)
    assert not task.solid.isChecked()
    task.accept()
    assert task.job
    # Change the qualification requested while the boundary job runs.
    task.solid.click()
    wait(lambda: task.job is None, lambda: task.status.text())
    assert task.result is None and not task.closed and "Inputs changed" in task.status.text()
    assert len(doc.Objects) == 2 and carrier.Visibility and field.Visibility
    result = published(task)
    ready(result)
    assert result.SolidValidated and result.BuildSolid and result.SolidCount == 1
    assert result.VolumeLower.Value < 45.*pi < result.VolumeUpper.Value
    assert not carrier.Visibility and not field.Visibility
    select()
    picks(result)
    result.ViewObject.Visibility = False
    field.Visibility = carrier.Visibility = True
    task = task_for("Part_Cut", carrier, field)
    task.solid.click()
    cut = published(task)
    ready(cut)
    assert cut.BuildSolid and cut.SolidValidated and cut.Operation == "Cut"
    assert cut.getSubObject("Solid1") and cut.getSubObject("Shell1")
    assert cut.VolumeLower.Value < 45.*pi < cut.VolumeUpper.Value
    carrier.Radius = 2.
    doc.recompute()
    for obj in (result, cut):
        assert obj.Geometry is None and not obj.SolidValidated and not obj.VolumeUpper.Value
    ready(cut)
    wait(lambda: result.Proxy._recompute_request is None, lambda: result.BackendStatus)
    assert result.SolidValidated and result.ViewObject.PreviewState == "Hidden"
    assert not result.ViewObject.Proxy._elements
    cut.Visibility, result.Visibility = False, True
    ready(result)
    check_coin_buffers(result.ViewObject.Proxy)
    for obj in (result, cut):
        assert obj.SolidValidated and obj.VolumeLower.Value < 20.*pi < obj.VolumeUpper.Value
    App.closeDocument(doc.Name)
    assert not scheduler().requests


def main():
    Gui.activateWorkbench("ImplicitModelingWorkbench")
    assert {"Implicit_TrimCommon", "Implicit_TrimCut", "Implicit_AddGyroid",
            "Implicit_GyroidBoundary"} <= set(Gui.listCommands())
    if os.environ.get("IMPLICIT_TEST_SOLIDS") == "1":
        qualified_solids()
        linked_solids()
        print("native body FreeCAD GUI smoke test passed", flush=True)
        return
    default_gyroid()
    contact_picks()
    doc = App.newDocument("NativeTrimGUI")
    doc.UndoMode = 1
    field = doc.addObject("Implicit::Feature", "Gyroid")
    field.Function, field.Period, field.IsoValue = "Gyroid", 10., 0.
    field.DomainMin, field.DomainMax = (0, 0, 0), (10, 10, 10)
    carrier = doc.addObject("Part::Cylinder", "Cylinder")
    carrier.Placement.Base = App.Vector(5., 5., 0.)
    carrier.Radius, carrier.Height = 3., 10.
    doc.recompute()
    doc.commitTransaction()
    original = {obj.Name for obj in doc.Objects}
    task = task_for("Implicit_TrimCommon", field, carrier)
    task.accept()
    interrupted = task.job
    assert interrupted is not None, task.status.text()
    task.reject()
    wait(lambda: native.native_job_status(interrupted)["state"] == "cancelled",
         lambda: native.native_job_status(interrupted))
    assert {obj.Name for obj in doc.Objects} == original
    assert field.ViewObject.Visibility and carrier.ViewObject.Visibility
    Gui.activateWorkbench("PartWorkbench")
    task = task_for("Part_Common", field, carrier)
    result = published(task)
    assert result.TypeId == "Implicit::NativeTrimFeaturePython"
    assert result.Field == field and result.Carrier == carrier and result.Operation == "Common"
    assert not field.ViewObject.Visibility and not carrier.ViewObject.Visibility
    assert not hasattr(result, "Shape") and result.BackgroundRecompute
    assert result.SurfaceErrorBound.Value <= .1
    ready(result)
    select()
    picks(result)
    name = result.Name
    doc.undo()
    assert {obj.Name for obj in doc.Objects} == original
    assert field.ViewObject.Visibility and carrier.ViewObject.Visibility
    doc.redo()
    doc.recompute()
    result = doc.getObject(name)
    ready(result)
    Gui.Selection.addSelection(result, "Face1")
    field.IsoValue = .27
    doc.recompute()
    assert result.Geometry is None and not result.ViewObject.Proxy._elements
    assert not any(obj == result for obj in Gui.Selection.getSelection())
    assert result.Proxy._recompute_request is not None
    field.IsoValue = .21
    carrier.Radius = 2.
    doc.recompute()
    ready(result)
    assert native.trim_inputs(result.Geometry)[0] == native.dumps(
        native.gyroid(10., .21, (0, 0, 0), (10, 10, 10)))
    result.MaximumCells = 3
    doc.recompute()
    wait(lambda: result.Proxy._recompute_request is None, lambda: result.BackendStatus)
    assert result.Geometry is None and not result.ViewObject.Proxy._elements
    assert not result.isValid() and not result.FaceCount and not result.SurfaceErrorBound.Value
    assert "cell_budget" in result.BackendStatus, result.BackendStatus
    assert "Maximum Cells" in result.BackendStatus, result.BackendStatus
    result.MaximumCells = 4000000
    doc.recompute()
    ready(result)
    result.ViewObject.Visibility = False
    field.ViewObject.Visibility = carrier.ViewObject.Visibility = True
    select(field, carrier)
    Gui.runCommand("Part_Cut")
    assert not Gui.Control.activeDialog() and "solid first" in bridge._error
    task = task_for("Part_Cut", carrier, field)
    cut = published(task)
    assert cut.Operation == "Cut"
    ready(cut)
    assert native.classify_trim(cut.Geometry, (5, 5, 5), .001) == "outside"
    with tempfile.TemporaryDirectory() as work:
        path = os.path.join(work, "NativeTrim.FCStd")
        doc.saveAs(path)
        cut_name = cut.Name
        App.closeDocument(doc.Name)
        doc = App.openDocument(path)
        doc.recompute()
        cut = doc.getObject(cut_name)
        ready(cut)
        assert cut.ViewObject.Proxy._elements and cut.getSubObject("Face1")
        cut.Field.IsoValue = .25
        doc.recompute()
        assert scheduler().requests
        App.closeDocument(doc.Name)
        assert not scheduler().requests
    print("native trim FreeCAD GUI smoke test passed", flush=True)


try:
    main()
except BaseException:
    traceback.print_exc()
    os._exit(1)
finally:
    Gui.getMainWindow().close()

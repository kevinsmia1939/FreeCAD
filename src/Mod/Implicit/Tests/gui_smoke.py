# SPDX-License-Identifier: LGPL-2.1-or-later
"""Run with the fork GUI, optionally under Xvfb. Exits nonzero on failure."""
import json
import itertools
import os
import tempfile
import traceback

import FreeCAD as App
import FreeCADGui as Gui
import Implicit
import ImplicitGui  # noqa: F401
from pivy import coin


def named(root, name):
    search = coin.SoSearchAction()
    search.setName(coin.SbName(name))
    search.setInterest(coin.SoSearchAction.FIRST)
    search.setSearchingAll(True)
    search.apply(root)
    path = search.getPath()
    assert path is not None, "missing node: " + name
    return path.getTail()


def main():
    # Exercise the focused workbench and persisted dimensional expressions.
    Gui.activateWorkbench("ImplicitModelingWorkbench")
    # Both builds must be able to create a document from the field command.
    # OCCT 7 has no native-face module and must expose only that choice.
    if "Implicit_GyroidBoundary" in Gui.listCommands():
        Gui.runCommand("Implicit_Gyroid")
    else:
        from PySide import QtWidgets
        assert not {"Implicit_NativeGyroid", "Implicit_AddGyroid",
                    "Implicit_TrimCommon", "Implicit_TrimCut"}.intersection(Gui.listCommands())
        Gui.updateGui()
        bar = Gui.getMainWindow().findChild(QtWidgets.QToolBar, "Implicit Modelling")
        assert bar and bar.isVisible()
        field = next(action for action in bar.actions() if action.objectName() == "Implicit_Gyroid")
        bar.widgetForAction(field).click()
    gyroid_doc = App.ActiveDocument
    gyroid_doc.UndoMode = 1
    gyroid = gyroid_doc.Objects[-1]
    assert gyroid.TypeId == "Implicit::Feature" and not gyroid.FieldGraph
    assert gyroid.Function == "Gyroid" and gyroid.Period == 10
    assert gyroid.DomainMin == App.Vector(0, 0, 0)
    assert gyroid.DomainMax == App.Vector(10, 10, 10)
    assert all(getattr(gyroid, name).Value == 10 for name in ("Length", "Width", "Height"))
    import ImplicitCommands as commands
    from PySide import QtGui
    assert not QtGui.QIcon(commands.GYROID_ICON).isNull(), "missing gyroid toolbar icon"
    Gui.updateGui()
    assert gyroid.ViewObject.TriangleCount > 0
    assert Gui.Selection.getSelection() == [gyroid]
    gyroid_doc.openTransaction("Edit gyroid dimensions")
    gyroid.Length, gyroid.Width, gyroid.Height = 12, 8, 6
    gyroid.Period, gyroid.IsoValue = 5, 0.2
    gyroid_doc.recompute()
    gyroid_doc.commitTransaction()
    assert gyroid.DomainMax == App.Vector(12, 8, 6)
    assert abs(Implicit.evaluate(gyroid, 0, 0, 0) + 0.2) < 1e-12
    gyroid_doc.undo()
    gyroid_doc.recompute()
    assert gyroid.DomainMax == App.Vector(10, 10, 10)
    gyroid_doc.redo()
    gyroid_doc.recompute()
    assert gyroid.DomainMax == App.Vector(12, 8, 6)
    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, "gyroid.FCStd")
        gyroid_doc.saveAs(path)
        App.closeDocument(gyroid_doc.Name)
        gyroid_doc = App.openDocument(path)
        gyroid = gyroid_doc.getObject("Gyroid")
        gyroid.Height = 9
        gyroid_doc.recompute()
        Gui.updateGui()
        assert gyroid.DomainMax == App.Vector(12, 8, 9)
        assert gyroid.ViewObject.TriangleCount > 0
        Gui.runCommand("Implicit_Gyroid")
        assert len(gyroid_doc.Objects) == 2
        gyroid_doc.undo()
        assert len(gyroid_doc.Objects) == 1
        App.closeDocument(gyroid_doc.Name)
    document = App.newDocument("ImplicitNativeGuiSmoke")
    document.UndoMode = 1
    Gui.activateWorkbench("NativeImplicitWorkbench")
    baseline = len(document.Objects)
    Gui.runCommand("Implicit_Sphere")
    assert len(document.Objects) == baseline + 1, "workbench sphere command failed"
    created = document.Objects[-1]
    assert not created.FieldGraph, "primitive command masked its editable properties"
    created.Radius = 3
    document.recompute()
    assert Implicit.evaluate(created, 0, 0, 0) == -3
    import ImplicitCommands as commands
    # Probe mathematical fields with world rays, not rendered triangle IDs.
    created.Placement = App.Placement(App.Vector(10, 2, 1),
                                     App.Rotation(App.Vector(0, 0, 1), 90))
    document.recompute()
    hit = commands.probe_ray(created, (10, -5, 1), (0, 1, 0))
    assert hit and abs(hit["world_point"][1] + 1) < 1e-6, hit
    assert hit["residual"] < 1e-6
    assert commands.probe_ray(created, (100, -5, 1), (0, 1, 0)) is None
    assert commands.probe_ray(created, (10, 20, 1), (0, 1, 0), True) is None
    view = Gui.activeDocument().activeView()
    view.viewTop()
    for camera_type in ("Orthographic", "Perspective"):
        view.setCameraType(camera_type)
        view.fitAll()
        Gui.updateGui()
        screen = view.getPointOnScreen(App.Vector(10, 2, 1))
        viewport_hit = commands.probe_view(created, view, screen)
        assert viewport_hit and viewport_hit["residual"] < 1e-6, (camera_type, viewport_hit)
    view.setCameraType("Orthographic")
    # Starting again cancels the previous callback; explicit cancellation is safe.
    Gui.Selection.clearSelection()
    Gui.Selection.addSelection(created)
    commands.inspect_selected()
    count = len(document.Objects)
    commands.start_probe()
    first = commands._active_probe
    commands.start_probe()
    assert commands._active_probe is not None and commands._active_probe is not first
    commands.cancel_probe()
    commands.cancel_probe()
    assert commands._active_probe is None and len(document.Objects) == count
    commands.start_probe()
    Gui.Selection.clearSelection()
    document.undo()
    assert commands._active_probe is None, "deleting the target left a probe callback alive"
    assert len(document.Objects) == baseline, "workbench command was not undoable"
    left = document.addObject("Implicit::Feature", "LiveLeft")
    left.Function = "Sphere"
    left.Radius = 3
    right = document.addObject("Implicit::Feature", "LiveRight")
    right.Function = "Sphere"
    right.Radius = 1
    right.Placement.Base = (2, 0, 0)
    document.recompute()
    Gui.Selection.clearSelection()
    Gui.Selection.addSelection(left)
    Gui.Selection.addSelection(right)
    Gui.runCommand("Implicit_Difference")
    linked = document.Objects[-1]
    assert linked.Left == left and linked.Right == right
    assert linked.Operation == "Difference"
    before = linked.ViewObject.CacheBuildCount
    right.Radius = 2
    document.recompute()
    Gui.updateGui()
    assert linked.ViewObject.CacheBuildCount > before, "linked source edit did not update view"
    assert Implicit.evaluate(linked, 2, 0, 0) == 2
    right.Radius = -1
    document.recompute()
    Gui.updateGui()
    assert not linked.isValid() and linked.StatusMessage
    assert linked.ViewObject.TriangleCount == 0, "failed source left stale display geometry"
    right.Radius = 2
    document.recompute()
    Gui.updateGui()
    assert linked.isValid() and linked.ViewObject.TriangleCount > 0
    Gui.Selection.clearSelection()
    for obj in (linked, left, right):
        document.removeObject(obj.Name)
    if os.environ.get("IMPLICIT_TEST_PART_BRIDGE") == "1":
        import Part  # noqa: F401
        import PartGui  # noqa: F401
        box = document.addObject("Part::Box", "LiveBox")
        sphere = document.addObject("Implicit::Feature", "LiveSphere")
        sphere.Function = "Sphere"
        sphere.Radius = 3
        document.recompute()
        Gui.Selection.addSelection(box)
        Gui.Selection.addSelection(sphere)
        Gui.runCommand("Implicit_Intersection")
        mixed = document.Objects[-1]
        assert mixed.Left == box and mixed.Right == sphere
        assert Implicit.classify(mixed, 1, 1, 1) == "inside"
        builds = mixed.ViewObject.CacheBuildCount
        box.Length = 0.5
        document.recompute()
        assert mixed.ViewObject.CacheBuildCount > builds
        assert Implicit.classify(mixed, 1, 1, 1) == "outside"
        Gui.Selection.clearSelection()
        Gui.Selection.addSelection(box)
        Gui.runCommand("Implicit_BRep")
        distance_field = document.Objects[-1]
        assert distance_field.Operation == "BRep" and distance_field.Left == box
        assert distance_field.ViewObject.TriangleCount > 0
        Gui.Selection.clearSelection()
        for obj in (distance_field, mixed, sphere, box):
            document.removeObject(obj.Name)
    feature = document.addObject("Implicit::Feature", "NativeField")
    view = feature.ViewObject
    assert view.TypeId == "ImplicitGui::ViewProviderShape", view.TypeId
    graph = {"schema": 1, "root": {"type": "difference",
        "left": {"type": "sphere", "center": [0, 0, 0], "radius": 4},
        "right": {"type": "sphere", "center": [2, 0, 0], "radius": 3}}}
    view.Resolution = 12
    Implicit.setFieldGraph(feature, json.dumps(graph))
    document.recompute()
    Gui.updateGui()
    assert view.TriangleCount > 0
    coordinates = named(view.RootNode, "ImplicitCoordinates")
    faces = named(view.RootNode, "ImplicitFaces")
    coordinate_id = int(coordinates.this)
    assert faces.coordIndex.getNum() == view.TriangleCount * 4
    original_size = coordinates.point.getNum()
    builds = view.CacheBuildCount
    Gui.activeDocument().activeView().viewAxonometric()
    Gui.activeDocument().activeView().fitAll()
    feature.Placement = App.Placement(App.Vector(5, 6, 7), App.Rotation(App.Vector(0, 0, 1), 30))
    document.recompute()
    Gui.updateGui()
    assert view.CacheBuildCount == builds, "camera/placement rebuilt local geometry"
    assert int(named(view.RootNode, "ImplicitCoordinates").this) == coordinate_id
    bounds_action = coin.SoGetBoundingBoxAction(coin.SbViewportRegion(640, 480))
    bounds_action.apply(view.RootNode)
    bounds = bounds_action.getBoundingBox()
    local = Implicit.tessellateAdaptive(feature, 16)
    placed = [feature.Placement.multVec(App.Vector(*point)) for point in local["vertices"]]
    # Coin may transform a cached local AABB, which conservatively encloses the
    # transformed vertices rather than giving their tight rotated bounds.
    local_limits = [(min(p[i] for p in local["vertices"]), max(p[i] for p in local["vertices"]))
                    for i in range(3)]
    corners = [feature.Placement.multVec(App.Vector(*point))
               for point in itertools.product(*local_limits)]
    for axis in range(3):
        expected_min = min(tuple(point)[axis] for point in placed)
        expected_max = max(tuple(point)[axis] for point in placed)
        corner_min = min(tuple(point)[axis] for point in corners)
        corner_max = max(tuple(point)[axis] for point in corners)
        assert corner_min - 2e-5 <= bounds.getMin().getValue()[axis] <= expected_min + 2e-5
        assert expected_max - 2e-5 <= bounds.getMax().getValue()[axis] <= corner_max + 2e-5

    for mode in ("Shaded", "Wireframe", "Flat Lines"):
        view.DisplayMode = mode
    view.SurfaceColor = (0.9, 0.3, 0.1)
    view.Resolution = 8
    assert coordinates.point.getNum() < original_size, "coordinate buffer did not shrink"
    assert faces.coordIndex.getNum() == view.TriangleCount * 4
    assert int(named(view.RootNode, "ImplicitCoordinates").this) == coordinate_id, "Coin node was replaced"
    previous = view.CacheBuildCount
    view.AdaptiveSampling = False
    assert view.CacheBuildCount > previous
    assert faces.coordIndex.getNum() == view.TriangleCount * 4

    previous = view.CacheBuildCount
    graph["root"]["right"]["radius"] = 2
    Implicit.setFieldGraph(feature, json.dumps(graph))
    document.recompute()
    assert view.CacheBuildCount > previous, "graph edit did not invalidate display"

    # A bad graph clears the display; fixing it must upload a fresh cache.
    canonical = feature.FieldGraph
    feature.FieldGraph = "invalid"
    document.recompute()
    assert view.TriangleCount == 0
    feature.FieldGraph = canonical
    document.recompute()
    assert view.TriangleCount > 0

    with tempfile.TemporaryDirectory(prefix="implicit-native-gui-") as directory:
        path = os.path.join(directory, "native.FCStd")
        document.saveAs(path)
        App.closeDocument(document.Name)
        document = App.openDocument(path)
        restored = document.getObject("NativeField")
        view = restored.ViewObject
        Gui.updateGui()
        assert view.TypeId == "ImplicitGui::ViewProviderShape"
        assert view.TriangleCount > 0, "reload did not rebuild display"
        assert view.Resolution == 8 and view.DisplayMode == "Flat Lines"
        assert not view.AdaptiveSampling
        assert abs(view.SurfaceColor[0] - 0.9) < 0.005
        assert restored.Placement.Base == App.Vector(5, 6, 7)
        faces = named(view.RootNode, "ImplicitFaces")
        assert faces.coordIndex.getNum() == view.TriangleCount * 4
        App.closeDocument(document.Name)
    probe_doc = App.newDocument("ProbeCloseSmoke")
    probe_target = probe_doc.addObject("Implicit::Feature", "ProbeTarget")
    probe_doc.recompute()
    Gui.Selection.clearSelection()
    Gui.Selection.addSelection(probe_target)
    commands.start_probe()
    App.closeDocument(probe_doc.Name)
    assert commands._active_probe is None, "document close left a probe callback alive"
    print("native implicit GUI smoke test passed", flush=True)
    Gui.getMainWindow().close()


try:
    main()
except BaseException:
    traceback.print_exc()
    os._exit(1)

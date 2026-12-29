# SPDX-License-Identifier: LGPL-2.1-or-later
"""Exercise Draft viewport snaps on native solids and mixed trim boundaries."""
import math
import os
import time
import traceback
import FreeCAD as App
import FreeCADGui as Gui
import ImplicitMixed
import ImplicitSolid
import ImplicitTrim
import ImplicitOCCT as native
import Part
from PySide import QtCore


def until(predicate, seconds=90):
    deadline = time.monotonic() + seconds
    while not predicate():
        assert time.monotonic() < deadline, "Face snap GUI condition timed out"
        loop = QtCore.QEventLoop()
        QtCore.QTimer.singleShot(20, loop.quit)
        loop.exec()


def value(point):
    x, y, z = (2 * math.pi * coordinate / 10 for coordinate in point)
    return math.sin(x) * math.cos(y) + math.sin(y) * math.cos(z) + math.sin(z) * math.cos(x)


def forbidden(*args, **kwargs):
    raise AssertionError("Draft used Part conversion for native snapping")


def check_trim_snaps(field, view, snapper):
    """Verify real picks against the equations and stored OCCT subshapes."""
    doc = field.Document
    cylinder = doc.addObject("Part::Cylinder", "Cylinder")
    cylinder.Radius, cylinder.Height = 3, 10
    cylinder.Placement = App.Placement(App.Vector(5, 5, 0), App.Rotation())
    doc.recompute()
    doc.commitTransaction()
    result = ImplicitTrim.create(field, cylinder, hide_operands=True)
    view.viewAxonometric()
    view.fitAll()
    Gui.updateGui()
    mesh = result.ViewObject.Proxy._mesh
    info = native.inspect_trim(result.Geometry)
    origin = App.Vector(*mesh["origin"])
    points = [origin + App.Vector(*p) for p in mesh["points"]]
    fields = {i for i, source in enumerate(info["sources"], 1) if source == 0}
    walls = {
        i for i, source in enumerate(info["sources"], 1)
        if source and isinstance(native.trim_face(result.Geometry, i).Surface, Part.Cylinder)
    }
    seams = [
        i for i, faces in enumerate(info["edge_faces"], 1)
        if fields.intersection(faces) and walls.intersection(faces)
    ]

    def picks(name, target):
        pixel = tuple(int(v) for v in view.getPointOnScreen(target))
        for hit, row in enumerate(view.getObjectsInfo(pixel) or []):
            if row.get("Object") == result.Name and row.get("Component") == name:
                snapper.snapObjectIndex = hit
                yield pixel, App.Vector(row["x"], row["y"], row["z"])

    def radius(point):
        return math.hypot(point.x - 5, point.y - 5)

    def projected(index, indices, implicit):
        # Pick an interior triangle whose chord error is measurable. A hit on
        # the display triangle itself would fail the equation checks below.
        for j in range(0, len(indices), 4 * max(1, len(indices) // 360)):
            a, b, c = (points[k] for k in indices[j:j + 3])
            for pixel, cursor in picks("Face%d" % index, (a + b + c) / 3):
                if min(cursor.z, 10 - cursor.z) < .3:
                    continue
                if implicit:
                    if radius(cursor) > 2.8 or abs(value(cursor)) < 1.e-5:
                        continue
                elif abs(radius(cursor) - 3) < 1.e-5 or abs(value(cursor)) < .1:
                    continue
                candidate = snapper.snap(pixel, active=True, noTracker=True)
                if snapper.cursorMode != "passive":
                    continue
                assert 1.e-7 < (candidate - cursor).Length < .1, (cursor, candidate)
                if implicit:
                    assert abs(value(candidate)) < 1.e-5 and radius(candidate) < 3
                else:
                    assert abs(radius(candidate) - 3) < 1.e-7 and value(candidate) < 0
                return True
        return False

    def snap_element(kind, mode, indices):
        snapper.active_snaps = ["Lock", mode]
        for index in indices:
            if kind == "Vertex":
                expected = native.trim_vertex(result.Geometry, index).Point
            else:
                edge = native.trim_edge(result.Geometry, index)
                expected = edge.valueAt(edge.getParameterByLength(edge.Length / 2))
            for pixel, _ in picks("%s%d" % (kind, index), expected):
                candidate = snapper.snap(pixel, active=True, noTracker=True)
                assert snapper.cursorMode == mode.lower()
                assert (candidate - expected).Length < 1.e-6, (candidate, expected)
                return
        raise AssertionError("No mixed trim " + kind + " viewport snap")

    original = Part.getShape
    Part.getShape = forbidden
    try:
        snapper.active_snaps = ["Lock", "Near"]
        for name, faces in (("Gyroid", fields), ("Cylinder", walls)):
            assert any(projected(i, mesh["faces"][i - 1][0], i in fields)
                       for i in sorted(faces)), "No projected " + name + " snap"
        vertices = {v for i in seams for v in info["edge_vertices"][i - 1]}
        snap_element("Vertex", "Endpoint", sorted(vertices))
        snap_element("Edge", "Midpoint", seams)
    finally:
        Part.getShape = original


def main():
    import lazy_loader.lazy_loader
    import SketcherGui
    import TechDrawGui
    Gui.activateWorkbench("ImplicitModelingWorkbench")
    doc = App.newDocument("DraftFaceSnaps")
    field = doc.addObject("Implicit::Feature", "Gyroid")
    field.Function, field.Period = "Gyroid", 10
    field.DomainMin, field.DomainMax = (0, 0, 0), (10, 10, 10)
    box = doc.addObject("Part::Box", "Box")
    box.Length = box.Width = box.Height = 10
    doc.recompute()
    source = ImplicitMixed.create(field, box, corner_policy="Regularized")
    solid = ImplicitSolid.create(source)
    for obj in doc.Objects:
        obj.ViewObject.Visibility = obj is solid
    until(lambda: not solid.ViewObject.Proxy._display_pending)
    Gui.activateWorkbench("DraftWorkbench")
    snapper = Gui.Snapper
    snapper.active_snaps = ["Lock", "Near"]
    view = Gui.activeDocument().activeView()
    view.viewAxonometric(); view.fitAll(); Gui.updateGui()
    mesh = solid.ViewObject.Proxy._mesh
    triangles = mesh["implicit_triangles"]
    original = Part.getShape
    Part.getShape = forbidden
    try:
        found = False
        for triangle in triangles[::max(1, len(triangles) // 300)]:
            center = sum((App.Vector(*mesh["vertices"][i]) for i in triangle), App.Vector()) / 3
            pixel = tuple(int(v) for v in view.getPointOnScreen(center))
            for hit, info in enumerate(view.getObjectsInfo(pixel) or []):
                if info.get("Object") != solid.Name or not info.get("Component", "").startswith("NativeFace"):
                    continue
                cursor = App.Vector(info["x"], info["y"], info["z"])
                if min(cursor) < .2 or max(cursor) > 9.8 or abs(value(cursor)) < 1e-5:
                    continue
                snapper.snapObjectIndex = hit
                candidate = snapper.snap(pixel, active=True, noTracker=True)
                if snapper.cursorMode != "passive":
                    continue
                assert abs(value(candidate)) < 1e-5, (cursor, candidate, value(candidate))
                assert (candidate - cursor).Length > 1e-7
                assert (candidate - cursor).Length < .4
                found = True
                break
            if found:
                break
        assert found, "No projected mathematical-face viewport snap"
        caps = native.inspect_mixed(source.Geometry)["planar_caps"]
        found = False
        for cap in caps:
            vertices, cells = cap.tessellate(.1)
            for triangle in cells[::max(1, len(cells) // 20)]:
                center = sum((vertices[i] for i in triangle), App.Vector()) / 3
                pixel = tuple(int(v) for v in view.getPointOnScreen(center))
                for hit, info in enumerate(view.getObjectsInfo(pixel) or []):
                    component = info.get("Component", "")
                    if info.get("Object") != solid.Name or not component.startswith("Cap"):
                        continue
                    snapper.snapObjectIndex = hit
                    candidate = snapper.snap(pixel, active=True, noTracker=True)
                    assert snapper.cursorMode == "passive"
                    reference = caps[int(component[3:]) - 1]
                    assert Part.Vertex(candidate).distToShape(reference)[0] < 1e-7
                    found = True
                    break
                if found: break
            if found: break
        assert found, "No bounded-cap viewport snap"
    finally:
        Part.getShape = original
    assert solid.SolidValidated and "Shape" not in solid.PropertiesList
    solid.ViewObject.Visibility = False
    check_trim_snaps(field, view, snapper)
    App.closeDocument(doc.Name)
    print("native implicit Draft face snapping GUI smoke test passed", flush=True)


try:
    main()
except BaseException:
    traceback.print_exc()
    os._exit(1)
finally:
    Gui.getMainWindow().close()

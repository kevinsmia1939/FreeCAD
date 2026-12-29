# SPDX-License-Identifier: LGPL-2.1-or-later
"""Exercise real Measure objects without publishing an implicit Part shape."""
import math
import os
import tempfile
import traceback

import FreeCAD as App
import Implicit
import ImplicitOCCT as native
import ImplicitTrim
import Measure
import Part


def close(x, y):
    assert math.isclose(x, y, rel_tol=1.e-7, abs_tol=1.e-7), (x, y)


def mapped(obj, name):
    return ";" + obj.Geometry.getElementName(name, 1) + "." + name


def check_measurements(doc, root, result, pose, prefix, names):
    assert result.SolidValidated
    corner = native.trim_vertex(result.Geometry, 1).Point
    point = pose.multVec(corner)
    reference = doc.getObject("PositionMeasure")
    assert reference.isValid() and (reference.Position - point).Length < 1.e-7, reference.Position
    length = doc.getObject("LengthMeasure")
    assert length.isValid(), length.State
    edge = native.trim_edge(result.Geometry, 1)
    close(length.Length.Value, edge.Length)
    area = doc.getObject("AreaMeasure")
    face = native.trim_face(result.Geometry, names["cap"])
    assert area.isValid(), area.State
    close(area.Area.Value, face.Area)
    distance = doc.getObject("DistanceMeasure")
    assert distance.isValid(), distance.State
    close(distance.Distance.Value, (point - doc.Marker.Shape.Vertexes[0].Point).Length)
    # The returned shape is a disposable copy. Moving it cannot change the
    # stored vertex, the mapped selection or any later measurement.
    path = prefix + mapped(result, "Vertex1")
    independent = Measure.getLocatedTopoShape(root, path)
    direct = Measure.getLocatedTopoShape(doc.Instance, mapped(result, "Vertex1"))
    assert (direct.Vertexes[0].Point - point).Length < 1.e-7
    assert (independent.Vertexes[0].Point - point).Length < 1.e-7
    independent.translate(App.Vector(250., -80., 30.))
    assert (Measure.getLocatedTopoShape(root, path).Vertexes[0].Point - point).Length < 1.e-7
    assert (result.getSubObject("Vertex1", transform=False).getPoints(.1)[0][0] - corner).Length < 1.e-7
    for sub in ("", "Solid1", "Shell1", "Face" + str(names["field"]), ";stale.Edge1"):
        assert Measure.getLocatedTopoShape(root, prefix + sub).isNull(), sub
    assert Measure.getLocatedTopoShape(root, "Gone.Edge1").isNull()
    close(Measure.getLocatedTopoShape(doc.Box, "Edge1").Length, doc.Box.Shape.Edges[0].Length)
    assert not hasattr(result, "Shape")


def main(folder):
    doc = App.newDocument()
    doc.UndoMode = 1
    field = doc.addObject("Implicit::Feature", "Field")
    field.Function, field.Radius = "Sphere", 1.3
    field.Center = (0., 0., 1.4)
    field.DomainMin, field.DomainMax = (-5.,)*3, (5.,)*3
    box = doc.addObject("Part::Box", "Box")
    box.Length = box.Width = box.Height = 4.
    box.Placement = App.Placement(App.Vector(-2., -2., -2.), App.Rotation())
    doc.recompute()
    doc.commitTransaction()
    result = ImplicitTrim.create(field, box, "Cut", build_solid=True)
    result.Placement = App.Placement(App.Vector(10., -4., 8.), App.Rotation(27., 44., -48.))
    root = doc.addObject("App::Part", "Root")
    root.Placement = App.Placement(App.Vector(17., 4., -8.), App.Rotation(10., -28., 9.))
    link = doc.addObject("App::Link", "Instance")
    link.LinkedObject = result
    link.LinkTransform = True
    link.LinkPlacement = App.Placement(App.Vector(-3., 9., 7.), App.Rotation(11., 27., -30.))
    root.addObject(link)
    marker = doc.addObject("Part::Feature", "Marker")
    marker.Shape = Part.Vertex(2., 3., 15.)
    doc.recompute()
    prefix = link.Name + "."
    sources = native.inspect_trim(result.Geometry)["sources"]
    names = {"field": sources.index(0)+1, "cap": next(i for i, n in enumerate(sources, 1) if n)}
    position = doc.addObject("Measure::MeasurePosition", "PositionMeasure")
    position.Element = (root, [prefix + "Vertex1"])
    length = doc.addObject("Measure::MeasureLength", "LengthMeasure")
    length.Elements = [(root, [prefix + "Edge1"])]
    area = doc.addObject("Measure::MeasureArea", "AreaMeasure")
    area.Elements = [(root, [prefix + "Face%d" % names["cap"]])]
    distance = doc.addObject("Measure::MeasureDistance", "DistanceMeasure")
    distance.Element1 = position.Element
    distance.Element2 = (marker, ["Vertex1"])
    doc.recompute()
    doc.commitTransaction()

    def verify():
        pose = root.Placement.multiply(link.LinkPlacement)
        inner = doc.getObject("Inner")
        if inner:
            pose = pose.multiply(inner.LinkPlacement)
        pose = pose.multiply(result.Placement)
        check_measurements(doc, root, result, pose, prefix, names)

    verify()
    doc.openTransaction("Resize and reposition")
    field.Radius = 1.36
    root.Placement = App.Placement(App.Vector(-2., -8., -3.), App.Rotation(42., 15., 11.))
    doc.recompute()
    doc.commitTransaction()
    verify()
    doc.undo()
    doc.recompute()
    verify()
    doc.redo()
    doc.recompute()
    verify()
    # Unsupported references and scaled outputs must not fall through
    # to shape extraction on the link's conventional parent.
    link.Scale = 2.
    doc.recompute()
    assert Measure.getLocatedTopoShape(root, prefix + "Edge1").isNull()
    assert all(not obj.isValid() for obj in (position, length, area, distance))
    link.Scale = 1.
    doc.recompute()
    verify()
    inner = doc.addObject("App::Link", "Inner")
    inner.LinkedObject = result
    inner.LinkTransform = True
    link.LinkedObject = inner
    inner.Scale = .5
    link.Scale = 2.
    doc.recompute()
    assert Measure.getLocatedTopoShape(root, prefix + "Edge1").isNull()
    assert all(not obj.isValid() for obj in (position, length, area, distance))
    link.Scale = inner.Scale = 1.
    inner.LinkPlacement = App.Placement(App.Vector(7., -18., 3.), App.Rotation(11., 6., 23.))
    doc.recompute()
    verify()
    # A finite translation can collapse distinct points of this model
    # after rounding to world coordinates. No coordinate or zero-length
    # result should escape as a successful measurement.
    previous = root.Placement
    root.Placement = App.Placement(App.Vector(1.e17, 1.e17, 1.e17), App.Rotation())
    doc.recompute()
    assert not root.getSubObject(prefix + "Vertex1")
    assert Measure.getLocatedTopoShape(root, prefix + "Edge1").isNull()
    assert all(not obj.isValid() for obj in (position, length, area, distance))
    root.Placement = previous
    doc.recompute()
    verify()
    path = os.path.join(folder, "measures.FCStd")
    doc.saveAs(path)
    App.closeDocument(doc.Name)
    doc = App.openDocument(path)
    doc.recompute()
    root, link, result = doc.Root, doc.Instance, doc.NativeTrim
    verify()
    App.closeDocument(doc.Name)


try:
    with tempfile.TemporaryDirectory() as work:
        main(work)
    print("Native Measure dispatch checks passed", flush=True)
except BaseException:
    traceback.print_exc()
    raise

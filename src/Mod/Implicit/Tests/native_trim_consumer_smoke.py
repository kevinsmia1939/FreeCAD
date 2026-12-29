# SPDX-License-Identifier: LGPL-2.1-or-later
"""Native selection contracts, detached Mesh previews and live Part consumers."""
import math
import os
import tempfile
import traceback
import zipfile

import FreeCAD as App
import ImplicitOCCT as native
from ImplicitConsumers import select
import ImplicitReference
import ImplicitTrim
import Mesh
import Part


def rejects(call, *args):
    try:
        call(*args)
    except (TypeError, ValueError, RuntimeError, IndexError, OverflowError):
        return
    raise AssertionError((call, args))


def near(a, b):
    assert (a - b).Length < 1.e-7, (a, b)


def raw_mesh():
    # The indexed Mesh API takes Vectors and triangle indices. Passing
    # native display tuples directly used to discard all coordinates.
    vertices = [App.Vector(), App.Vector(0, 1, 0), App.Vector(1, 0, 0)]
    faces = [(0, 1, 2)]
    rejects(Mesh.Mesh, ([tuple(v) for v in vertices], faces))
    for bad in ((0, 1, 3), (0, 1, -1), (0, 1), (0, 1, 2, 1)):
        mesh = Mesh.Mesh()
        rejects(mesh.addFacets, (vertices, [bad]), False)
        assert not mesh.CountFacets and not mesh.CountPoints
    mesh = Mesh.Mesh((vertices, faces))
    assert mesh.CountPoints == 3 and mesh.CountFacets == 1


def preview(owner, choice, pose, expected):
    sample = choice.preview()
    assert sample.path == choice.path and 0 < sample.deviation <= .1
    assert sample.mesh.CountFacets == len(sample.face_numbers)
    display = native.trim_display(owner.Geometry)
    points, triangles = sample.mesh.Topology
    origin = App.Vector(*display["origin"])
    count = 0
    for i, (row, _) in enumerate(display["faces"], 1):
        if i not in expected:
            continue
        for j in range(0, len(row), 4):
            assert sample.face_numbers[count] == i
            for node, idx in zip(row[j:j + 3], triangles[count]):
                local = origin + App.Vector(*display["points"][node])
                near(points[idx], pose.multVec(local))
            count += 1
    assert count == len(triangles)
    return sample.mesh


def references(folder):
    doc = App.newDocument()
    doc.UndoMode = 1
    field = doc.addObject("Implicit::Feature", "Field")
    field.Function, field.Radius = "Sphere", 1.3
    field.Center = (0., 0., 1.4)
    field.DomainMin, field.DomainMax = (-5.,)*3, (5.,)*3
    box = doc.addObject("Part::Feature", "Box")
    raw = Part.makeBox(4., 4., 4., App.Vector(-2., -2., -2.))
    box.Shape = raw
    doc.recompute()
    doc.commitTransaction()
    result = ImplicitTrim.create(field, box, "Cut", build_solid=True)
    result.Placement = App.Placement(App.Vector(10., 1., -2.), App.Rotation(20., 6., 0.))
    root = doc.addObject("App::Part", "Root")
    root.Placement = App.Placement(App.Vector(14., 21., -2.), App.Rotation(30., 6., 0.))
    link = doc.addObject("App::Link", "Instance")
    link.LinkedObject = result
    link.LinkTransform = True
    link.LinkPlacement = App.Placement(App.Vector(-4., 3., 5.), App.Rotation(7., 10., 20.))
    root.addObject(link)
    ordinary = doc.addObject("Part::Box", "Ordinary")
    root.addObject(ordinary)
    assembly = doc.addObject("App::Link", "Assembly")
    assembly.LinkedObject = root
    doc.recompute()
    # An aggregate may never silently degrade to a compound of just its
    # conventional children, even in a hidden source or behind another link.
    for visible in (False, True):
        link.Visibility = visible
        doc.recompute()
        for parent in (root, assembly):
            assert Part.getShape(parent, "").isNull()
            child = Part.getShape(parent, "Ordinary.", needSubElement=True)
            assert child.ShapeType == "Solid" and len(child.Edges) == 12
            edge = Part.getShape(parent, "Ordinary.Edge4", needSubElement=True)
            assert edge.ShapeType == "Edge"
    doc.commitTransaction()
    prefix = link.Name + "."
    pose = root.Placement.multiply(link.LinkPlacement).multiply(result.Placement)
    sources = native.inspect_trim(result.Geometry)["sources"]
    index = sources.index(0) + 1
    bottom = next(i for i, n in enumerate(sources, 1)
                  if n and abs(native.trim_face(result.Geometry, i).CenterOfMass.z + 2.) < 1.e-6)
    face = select(root, prefix + "Face%d" % index)
    assert face.kind == "field" and "part" not in face.operations
    # Membership comes from face incidence even through a rotated link.
    solid = select(root, prefix + "Solid1")
    shell = select(root, prefix + "Shell1")
    for name in ("Face%d" % index, "Face%d" % bottom, "Edge4", "Vertex1"):
        picked = select(root, prefix + name)
        assert picked.containing_path("shell") == shell.path
        assert picked.containing_path("solid") == solid.path
    assert shell.containing_path("solid") == solid.path
    rejects(shell.containing_path, "shell")
    rejects(solid.containing_path, "solid")
    rejects(face.containing_path, "edge")
    before = len(doc.Objects)
    for target, path in ((root, prefix), (root, prefix + "Shell1"), (root, prefix + "Solid1"),
                         (root, face.path), (result, "")):
        assert Part.getShape(target, path, needSubElement=True).isNull()
        rejects(ImplicitReference.create, target, path)
        assert not App.getActiveTransaction() and len(doc.Objects) == before
    for sub in ("Missing.Vertex1", "Instance.?Edge4", "Instance.;bad.Edge4"):
        rejects(select, root, sub)
    rejects(select, box, "Edge1")
    rejects(select, field)
    assert "bounds" in face.operations and face.bounds.isValid()
    rejects(face.snap, "bounds", (0.,)*3)
    rejects(face.snap, "Endpoint", (0.,)*3)
    rejects(face.part_copy)
    rejects(face.volume_interval)
    rejects(face.preview, .000001)
    for bad in (0., -.1, .10001, math.inf, math.nan):
        rejects(face.intersect, (0.,)*3, (1.,)*3, bad)
        rejects(face.snap, "Near", (0.,)*3, bad)
        rejects(select(result).classify, (0.,)*3, bad)
        rejects(face.preview, bad)
    assert not preview(result, face, pose, {index}).isSolid()
    hits = face.intersect(pose.multVec(App.Vector(0, 0, 5)), pose.multVec(App.Vector(0, 0, -5)))
    assert len(hits) == 1
    near(App.Vector(*hits[0]), pose.multVec(App.Vector(0., 0., .1)))
    for parent, path in ((root, prefix), (link, ""), (root, prefix + "Solid1")):
        selected = select(parent, path)
        assert selected.kind in ("solid", "material")
        lo, hi = selected.volume_interval()
        # A spherical recess. Per-solid and total intervals have independent
        # outward rounding even for one connected component.
        exact = 64. - math.pi * (4 * 1.3**3 - .7**2 * (3 * 1.3 - .7)) / 3.
        assert lo <= exact <= hi, (lo, exact, hi)
        if selected.kind == "material":
            assert (lo, hi) == (result.VolumeLower.Value, result.VolumeUpper.Value)
        assert selected.classify(pose.multVec(App.Vector(0., 0., 1.4)))["state"] == "outside"
        assert selected.classify(pose.multVec(App.Vector(0., 0., -1.)))["state"] == "inside"
        mesh = preview(result, selected, pose, range(1, len(sources) + 1))
        assert mesh.isSolid()
        mesh.clear()
        assert result.SolidValidated and result.DisplayTriangles > 0
    edge = select(root, prefix + "Edge4")
    detached, error = edge.part_copy()
    assert detached.ShapeType == "Edge" and 0. < error <= .1
    near(detached.Vertexes[0].Point, App.Vector(*edge.snap("Endpoint", (0.,)*3)[0]))
    detached.translate(App.Vector(20., -50., 0.))
    rejects(edge.preview)
    binder = ImplicitReference.create(link, "Edge4")
    vertex = ImplicitReference.create(root, prefix + "Vertex1")
    cap = ImplicitReference.create(root, prefix + "Face%d" % bottom)
    names = [obj.Name for obj in (binder, vertex, cap)]
    assert binder.Source[0] == root and binder.Source[1][0] == prefix + "Edge4"
    assert (binder.Shape.Vertexes[0].Point - detached.Vertexes[0].Point).Length > 50.

    def verify():
        assert result.isValid() and result.SolidValidated
        for ref in (binder, vertex, cap):
            assert ref.isValid() and not ref.Shape.isNull(), ref.ReferenceStatus
            assert 0. < ref.ErrorBound.Value <= .1
            part = select(ref.Source[0], ref.Source[1][0])
            shape, _ = part.part_copy()
            assert ref.Shape.ShapeType == shape.ShapeType
            if ref == vertex:
                snap, = part.snap("Endpoint", (0., 0., 0.))
                near(ref.Shape.Vertexes[0].Point, App.Vector(*snap))
                near(shape.Vertexes[0].Point, part.geometry.getPoints(.1)[0][0])
            for a, b in zip(ref.Shape.Vertexes, shape.Vertexes):
                near(a.Point, b.Point)

    verify()
    doc.openTransaction("Reorder conventional source faces")
    box.Shape = Part.makeSolid(Part.makeShell(raw.Faces[::-1]))
    root.Placement = App.Placement(App.Vector(55., -7., 12.), App.Rotation(-16., 21., 38.))
    doc.recompute()
    doc.commitTransaction()
    verify()
    assert binder.Source[1][0] != prefix + "Edge4"
    assert select(root, edge.path).path.endswith("." + binder.Source[1][0].split(".")[-1])
    doc.undo()
    doc.recompute()
    verify()
    doc.redo()
    doc.recompute()
    verify()

    def invalid():
        for ref in (binder, vertex, cap):
            assert not ref.isValid() and ref.Shape.isNull() and not ref.ErrorBound.Value, ref.State
            assert ref.ReferenceStatus

    doc.openTransaction("Remove the reference family")
    result.Operation = "Common"
    doc.recompute()
    doc.commitTransaction()
    invalid()
    doc.undo()
    doc.recompute()
    verify()
    result.MaximumCells = 2
    doc.recompute()
    invalid()
    result.MaximumCells = 4000000
    doc.recompute()
    verify()
    for scale in ((1., 2., 1.), (-1., 1., 1.), (1.1,)*3):
        link.ScaleVector = scale
        doc.recompute()
        invalid()
        rejects(select, root, prefix)
        rejects(select, root, prefix + "Edge1")
    link.ScaleVector = (1.,)*3
    doc.recompute()
    verify()
    # Even if the composed matrix looks rigid, every link on the selected
    # path must individually be a supported instance.
    inner = doc.addObject("App::Link", "Inner")
    inner.LinkedObject = result
    inner.LinkTransform = True
    link.LinkedObject = inner
    inner.LinkPlacement = App.Placement(App.Vector(8., -3., 25.), App.Rotation(27., 19., 34.))
    doc.recompute()
    verify()
    for scale, inverse in (((2.,)*3, (.5,)*3), ((-1., 1., 1.), (-1., 1., 1.)),
                           ((2., 1., 1.), (.5, 1., 1.))):
        inner.ScaleVector = scale
        link.ScaleVector = inverse
        doc.recompute()
        invalid()
        rejects(select, root, prefix)
        rejects(select, root, prefix + "Edge1")
    inner.ScaleVector = (1.,)*3
    link.ScaleVector = (1.,)*3
    doc.recompute()
    verify()
    link.LinkedObject = result
    doc.removeObject(inner.Name)
    doc.recompute()
    verify()
    doc.commitTransaction()
    # A real Part operation can consume a linked conventional cap.
    extrude = doc.addObject("Part::Extrusion", "Extrude")
    extrude.Base = cap
    extrude.DirMode = "Normal"
    extrude.LengthFwd = 2.
    extrude.Solid = True
    doc.recompute()
    assert extrude.isValid() and extrude.Shape.isValid()
    assert abs(extrude.Shape.Volume - 32.) < 1.e-6, extrude.Shape.Volume
    path = os.path.join(folder, "consumers.FCStd")
    doc.saveAs(path)
    with zipfile.ZipFile(path) as archive:
        assert not any(file.endswith((".bms", ".ply", ".stl")) for file in archive.namelist())
        assert binder.NativeElementKey.encode() in archive.read("Document.xml")
    App.closeDocument(doc.Name)
    doc = App.openDocument(path)
    root, link, result = doc.Root, doc.Instance, doc.NativeTrim
    binder, vertex, cap = [doc.getObject(name) for name in names]
    # The reference's Shape is transient. A saved Part extrusion must not
    # become available before the referenced geometry is requalified.
    assert not result.Geometry
    invalid()
    assert not doc.Extrude.isValid() and doc.Extrude.Shape.isNull()
    doc.recompute()
    verify()
    assert doc.Extrude.isValid() and abs(doc.Extrude.Shape.Volume - 32.) < 1.e-6
    App.closeDocument(doc.Name)


def gyroid():
    doc = App.newDocument()
    result = ImplicitTrim.create_gyroid(doc)
    boundary = select(result)
    assert boundary.kind == "boundary" and "volume" not in boundary.operations
    rejects(boundary.volume_interval)
    contact = select(result, "ContactVertex1")
    assert contact.kind == "contact_vertex" and contact.bounds.isValid()
    vertex, allowance = contact.part_copy()
    assert vertex.ShapeType == "Vertex" and 0. < allowance <= .1
    point, = contact.snap("Endpoint", (0.,)*3)
    near(vertex.Point, App.Vector(*point))
    rejects(contact.snap, "Midpoint", point)
    rejects(contact.preview)
    rejects(contact.containing_path, "solid")
    rejects(select(result, "Face1").containing_path, "shell")
    result.Operation, result.IsoValue = "Cut", 1.42
    result.BuildSolid = True
    rejects(select, result)
    doc.recompute()
    assert result.SolidCount == 8
    info = native.inspect_trim(result.Geometry)
    for i, solid in enumerate(info["solids"], 1):
        choice = select(result, "Solid%d" % i)
        assert choice.volume_interval() == (solid["volume_lower"], solid["volume_upper"])
        assert choice.classify(solid["interior"], .001)["state"] == "inside"
        expected = {f for s in solid["shells"] for f in info["shells"][s - 1]["faces"]}
        mesh = preview(result, choice, result.Placement, expected)
        assert mesh.isSolid()
        for f in expected:
            assert select(result, "Face%d" % f).containing_path("solid") == choice.path
    # In Common the same eight components are now inner shells of one solid.
    result.Operation = "Common"
    doc.recompute()
    assert result.SolidCount == 1 and result.ShellCount == 9
    outer = select(result, "Solid1")
    info = native.inspect_trim(result.Geometry)
    assert sum(shell["cavity"] for shell in info["shells"]) == 8
    for i, record in enumerate(info["shells"], 1):
        shell = select(result, "Shell%d" % i)
        assert shell.containing_path("solid") == outer.path
        for f in record["faces"]:
            surface = select(result, "Face%d" % f)
            assert surface.containing_path("shell") == shell.path
            assert surface.containing_path("solid") == outer.path
    assert not hasattr(result, "Shape")
    App.closeDocument(doc.Name)


try:
    raw_mesh()
    with tempfile.TemporaryDirectory() as work:
        references(work)
    gyroid()
    print("Native consumer dispatch checks passed", flush=True)
except BaseException:
    traceback.print_exc()
    raise

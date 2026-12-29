# SPDX-License-Identifier: LGPL-2.1-or-later
"""Run in the matched FreeCADCmd. Check ownership, display, history and recompute."""
import math
import os
import struct
import tempfile
import time
import traceback
import xml.etree.ElementTree as ET
import zipfile

import FreeCAD as App
import Implicit
import Part
import ImplicitOCCT as native
import ImplicitTrim


def refused(callback, exception):
    try:
        callback()
    except exception:
        return
    raise AssertionError("Unexpected success")


def finish(job):
    limit = time.monotonic() + 90
    while time.monotonic() < limit:
        state = native.native_job_status(job)
        if state["state"] not in ("queued", "running", "cancelling"):
            return state
        time.sleep(.005)
    raise AssertionError("Native trim job stalled")


def validate(owner, field, carrier):
    info, mesh = native.inspect_trim(owner), native.trim_display(owner)
    assert 0 < info["transport_bound"] <= info["native_curve_bound"] <= info["native_surface_bound"]
    assert info["native_surface_bound"] + info["upload_bound"] == info["surface_bound"] <= .1
    assert 0 < info["contact_pairs"] <= info["contact_tests"] <= 50000000
    assert 0 < info["leaves"] <= info["cells"] and info["minimum_transversality"] > 0
    assert len(mesh["faces"]) == info["face_count"] == len(info["sources"])
    assert len(mesh["edges"]) == info["edge_count"] == len(info["edge_vertices"])
    assert len(mesh["vertices"]) == info["vertex_count"] == len(info["vertices"])
    assert len(mesh["faces"]) < 50 and info["triangle_count"] > 1000
    fields = [i for i, source in enumerate(info["sources"], 1) if not source]
    history = native.trim_history(owner, "Field", 1)
    assert fields and history["modified"] == ["Face%d" % i for i in fields]
    assert not history["removed"] and any(name.startswith("Edge") for name in history["generated"])
    for index in range(1, len(carrier.Faces)+1):
        history = native.trim_history(owner, "Face", index)
        expected = ["Face%d" % i for i, s in enumerate(info["sources"], 1) if s == index]
        assert history["modified"] == expected
        assert history["removed"] == (not expected)
    for index in range(1, len(carrier.Edges)+1):
        history = native.trim_history(owner, "Edge", index)
        assert history["removed"] or history["modified"]
        assert all(name.startswith("Vertex") for name in history["generated"])
    for index in range(1, len(carrier.Vertexes)+1):
        history = native.trim_history(owner, "Vertex", index)
        assert history["removed"] or history["modified"]
    refused(lambda: native.trim_history(owner, "Face", 0), ValueError)
    refused(lambda: native.trim_face(owner, info["face_count"]+1), ValueError)
    refused(lambda: native.trim_edge(owner, 0), ValueError)
    refused(lambda: native.trim_vertex(owner, info["vertex_count"]+1), ValueError)
    origin = App.Vector(*mesh["origin"])
    points = [origin + App.Vector(*p) for p in mesh["points"]]
    for p in mesh["points"]:
        assert struct.unpack("fff", struct.pack("fff", *p)) == tuple(p)
    for i, node in enumerate(mesh["vertices"]):
        assert (points[node] - App.Vector(*info["vertices"][i])).Length <= info["upload_bound"]
        vertex = native.trim_vertex(owner, i+1)
        assert isinstance(vertex, Part.Vertex) and vertex.isValid()
        assert (points[node] - vertex.Point).Length <= info["upload_bound"]
    incidence = {}
    seen = 0
    for face, (indices, normals) in enumerate(mesh["faces"], 1):
        surface = native.trim_face(owner, face)
        if face in fields:
            refused(lambda: native.dumps(surface), NotImplementedError)
            p = tuple(points[indices[0]])
            assert abs(native.value(surface, p) - native.value(field, p)) < 1.e-10
            a, b = App.Vector(*native.normal(surface, p)), App.Vector(*native.normal(field, p))
            assert abs(a.dot(b) - (1 if info["operation"] == "common" else -1)) < 1.e-10
        else:
            assert isinstance(surface, Part.Face) and surface.isValid()
        assert len(indices) == len(normals) and len(indices) % 4 == 0
        for offset in range(0, len(indices), 4):
            tri = indices[offset:offset+3]
            assert indices[offset+3] == normals[offset+3] == -1
            a, b, c = [points[node] for node in tri]
            n = (b-a).cross(c-a)
            assert n.Length > 0
            for j in range(3):
                g = App.Vector(*mesh["normals"][normals[offset+j]])
                assert abs(g.Length - 1.) < 1.e-10 and g.dot(n) > 0
                x, y = tri[j], tri[(j+1) % 3]
                assert (x, y) not in incidence
                incidence[x, y] = face
            seen += 1
    assert seen == info["triangle_count"]
    assert all((b, a) in incidence for a, b in incidence)
    transitions = set()
    for i, edge in enumerate(mesh["edges"]):
        curve = native.trim_edge(owner, i+1)
        assert isinstance(curve, Part.Edge) and curve.isValid()
        assert (points[edge[0]]-curve.valueAt(curve.FirstParameter)).Length <= info["upload_bound"]
        assert (points[edge[-1]]-curve.valueAt(curve.LastParameter)).Length <= info["upload_bound"]
        curve.translate(App.Vector(10.,0.,0.))
        original = native.trim_edge(owner, i+1)
        assert (original.valueAt(original.FirstParameter)-points[edge[0]]).Length <= info["upload_bound"]
        a, b = info["edge_vertices"][i]
        assert mesh["vertices"][a-1] == edge[0] and mesh["vertices"][b-1] == edge[-1]
        left, right = info["edge_faces"][i]
        assert info["chart_edges"][i] == (info["sources"][left-1] == info["sources"][right-1])
        for x, y in zip(edge, edge[1:]):
            assert incidence[x, y] == left and incidence[y, x] == right
            transitions.update(((x, y), (y, x)))
    assert transitions == {key for key, f in incidence.items() if incidence[key[::-1]] != f}
    return info


def kernel():
    a, b = native.sphere((0, 0, 0), 3.), native.sphere((3, 4, 0), 2.)
    assert native.sphere_contact(a, b) == "external_tangent"
    assert native.sphere_contact(a, a) == "coincident"
    assert native.sphere_contact(a, native.sphere((4.999999, 0, 0), 2.)) == "ambiguous"
    contact = native.sphere_contact(a, b, "common")
    assert contact["faces"] == [] and isinstance(contact["vertex"], Part.Vertex)
    assert (contact["vertex"].Point - App.Vector(1.8, 2.4, 0)).Length < 1.e-12
    assert len(native.sphere_contact(b, a, "fuse")["faces"]) == 2
    field = native.gyroid(10., .21, (-10, -10, -10), (10, 10, 10))
    cylinder = Part.makeCylinder(1.5, 3., App.Vector(0, 0, -1.5))
    before = cylinder.exportBrepToString(), native.dumps(field)
    common = native.native_trim(field, cylinder)
    reference = validate(common, field, cylinder)
    assert reference["field_first"]
    job = native.start_trim_job(cylinder, field)
    refused(lambda: native.take_solid_job(job), TypeError)
    refused(lambda: native.take_boundary_job(job), TypeError)
    refused(lambda: Implicit.takeCylinderJob(job), TypeError)
    state = finish(job)
    assert state["state"] == "ready", state
    other = native.take_trim_job(job)
    assert native.native_job_status(job)["state"] == "consumed"
    refused(lambda: native.take_trim_job(job), RuntimeError)
    assert native.inspect_trim(other) == dict(reference, field_first=False)
    assert native.trim_display(other) == native.trim_display(common)
    assert before == (cylinder.exportBrepToString(), native.dumps(field))
    # Freeze all geometry coefficients, excluding display triangles. The worker
    # accepts only snapshots made by the matched Part bridge.
    args = native.trim_arguments(cylinder, field)
    frozen = ImplicitTrim.signature(args)
    assert frozen == native.trim_inputs(other) and isinstance(frozen[1], bytes)
    refused(lambda: native._native_trim(args[0], b"bad", *args[2:]), ValueError)
    independent = cylinder.copy()
    independent.tessellate(.1)
    assert ImplicitTrim.signature(native.trim_arguments(independent, field)) == frozen
    fine = Part.makeCylinder(math.nextafter(1.5, 2.), 3., App.Vector(0, 0, -1.5))
    assert ImplicitTrim.signature(native.trim_arguments(fine, field)) != frozen
    cut = native.native_trim(cylinder, field, "cut")
    validate(cut, field, cylinder)
    assert native.classify_trim(common, (0, 0, 0), .001) == "inside"
    assert native.classify_trim(cut, (0, 0, 0), .001) == "outside"
    z = math.asin(.21)*5/math.pi
    for owner in (common, cut):
        assert native.classify_trim(owner, (0, 0, z), .001) == "boundary"
        assert native.classify_trim(owner, (4, 0, 0)) == "outside"
    refused(lambda: native.native_trim(field, cylinder, "cut"), ValueError)
    refused(lambda: native.native_trim(cylinder, field, tolerance=.11), ValueError)
    refused(lambda: native.native_trim(cylinder, field, maximum_cells=3), RuntimeError)
    refused(lambda: native.native_trim(cylinder, field, maximum_triangles=3), RuntimeError)
    refused(lambda: native.native_trim(Part.makeTorus(2., 1.), field), NotImplementedError)
    refused(lambda: native.native_trim(cylinder, cylinder), TypeError)
    refused(lambda: native.native_trim(field, field), TypeError)
    refused(lambda: native.inspect_trim(field), TypeError)
    shear = App.Matrix()
    shear.A13 = .1
    refused(lambda: native.placed_field(field, shear.A), ValueError)
    job = native.start_trim_job(cylinder, field, maximum_cells=1)
    status = finish(job)
    assert status["state"] == "failed" and "cell_budget" in status["error"], status
    job = native.start_trim_job(Part.makeSphere(4.), field)
    native.cancel_native_job(job)
    assert finish(job)["state"] == "cancelled"
    refused(lambda: native.take_trim_job(job), RuntimeError)
    assert before == (cylinder.exportBrepToString(), native.dumps(field))
    # Isolated extrema remain explicit points, even for an empty regularized cut.
    singular = native.gyroid(10., 1.5, (-1, -1, -1), (6, 6, 6))
    cube = Part.makeBox(1.5, 1.5, 1.5, App.Vector(.5, .5, .5))
    for op, count in (("common",6),("cut",0)):
        isolated = native.native_trim(cube, singular, op)
        info = native.inspect_trim(isolated)
        assert info["face_count"] == count and len(info["point_contacts"]) == 1
        assert native.trim_history(isolated, "Field", 1)["contacts"] == [1]
        point = native.trim_contact_vertex(isolated, 1)
        assert isinstance(point, Part.Vertex)
        assert tuple(point.Point) == info["point_contacts"][0]["point"]
        overlay = native.trim_contact_display(isolated)
        assert len(overlay["points"]) == 1 and not overlay["curves"]
        displayed = App.Vector(*overlay["points"][0]) + App.Vector(*overlay["origin"])
        assert (point.Point - displayed).Length <= overlay["bound"] <= .1
        refused(lambda: native.trim_contact_vertex(isolated, 2), ValueError)
    refused(lambda: native.native_trim(Part.makeBox(2.,2.,2.,App.Vector(1.25,0,0)), singular),
            RuntimeError)
    ball = native.bounded_sphere((0., 0., 0.), 1., (-4.,)*3, (4.,)*3)
    tool = Part.makeCylinder(1., 2., App.Vector(0, 0, -1.))
    inscribed = native.native_trim(ball, tool)
    info = native.inspect_trim(inscribed)
    assert info["edge_count"] == 0 and info["curve_contact_count"] == 1
    assert len(info["point_contacts"]) == 2
    assert native.trim_history(inscribed, "Field", 1)["curve_contacts"] == [1]
    circle = native.trim_contact_edge(inscribed, 1)
    assert isinstance(circle, Part.Edge) and circle.isClosed() and circle.isValid()
    assert abs(circle.Length-2*math.pi) < 1.e-10
    overlay = native.trim_contact_display(inscribed)
    chain, = overlay["curves"]
    points = [App.Vector(*p) + App.Vector(*overlay["origin"]) for p in overlay["points"]]
    assert 0. < overlay["bound"] <= .1 and min(chain) == 2 and chain[0] == chain[-1]
    assert len(set(chain)) == len(chain) - 1
    for i, j in zip(chain, chain[1:]):
        for sample in (points[i], (points[i] + points[j]) * .5):
            distance = math.hypot(math.hypot(sample.x, sample.y) - 1., sample.z)
            assert distance <= overlay["bound"]
    circle.translate(App.Vector(10.,0.,0.))
    assert abs(native.trim_contact_edge(inscribed, 1).CenterOfMass.x) < 1.e-10
    refused(lambda: native.trim_contact_edge(inscribed, 0), ValueError)
    refused(lambda: native.native_trim(tool, ball, "cut"), RuntimeError)
    # A true conventional drilling operation creates two cap wires and
    # a second, inward-facing cylindrical support.
    blank = Part.makeCylinder(3., 6., App.Vector(0,0,-3.))
    hole = Part.makeCylinder(.97, 8., App.Vector(0,0,-4.))
    stock = blank.cut(hole)
    refused(lambda: native.native_trim(Part.makeCompound([stock, hole]), ball), TypeError)
    refused(lambda: native.native_trim(Part.makeCompound([stock, Part.Vertex(0.,0.,0.)]), ball),
            TypeError)
    stock_before = stock.exportBrepToString()
    sphere = native.bounded_sphere((0., 0., 0.), 2.2, (-4.,)*3, (4.,)*3)
    for mode in ("common", "cut"):
        drilled = native.native_trim(stock, sphere, mode)
        validate(drilled, sphere, stock)
        assert native.classify_trim(drilled, (0.,0.,0.), .001) == "outside"
        assert native.classify_trim(drilled, (1.5,0.,0.), .001) == (
            "inside" if mode == "common" else "outside")
        assert stock_before == stock.exportBrepToString()
    print("Native trim kernel, display and worker checks passed", flush=True)


def document():
    doc = App.newDocument("TrimDocument")
    doc.UndoMode = 1
    field = doc.addObject("Implicit::Feature", "Field")
    field.Function, field.Period, field.IsoValue = "Gyroid", 10., .21
    field.DomainMin, field.DomainMax = (-10, -10, -10), (10, 10, 10)
    carrier = doc.addObject("Part::Cone", "Frustum")
    carrier.Radius1, carrier.Radius2, carrier.Height = 2., 1., 3.
    rotation = App.Rotation(App.Vector(1., .3, -.7), 27.)
    placement = App.Placement(App.Vector(15., -7., 8.), rotation)
    field.Placement = placement
    carrier.Placement = placement.multiply(App.Placement(App.Vector(0, 0, -1.5), App.Rotation()))
    doc.recompute()
    doc.commitTransaction()
    count = len(doc.Objects)
    result = ImplicitTrim.create(field, carrier)
    assert len(doc.Objects) == count + 1 and result.isValid()
    assert not hasattr(result, "Shape") and result.BackendStatus == "Native boundary ready"
    assert result.getTypeIdOfProperty("Geometry") == "Implicit::PropertyNativeTrimGeometry"
    assert result.Geometry is not None and result.RegionCount > 0
    assert 0 < result.CurveErrorBound.Value <= result.SurfaceErrorBound.Value <= .1
    assert native.classify_trim(result.Geometry, tuple(placement.Base), .001) == "inside"
    original = result.Geometry
    before = native.trim_inputs(original)
    snapshot = Implicit.nativeGeometry(result)
    assert snapshot.countSubElements("Solid") == 0
    points, faces = snapshot.getFaces(.1)
    assert points and len(faces) == result.DisplayTriangles
    assert len(snapshot.getPoints(.01)[0]) == result.VertexCount
    assert snapshot.getLines(.01)[1]
    assert snapshot.getElementTypes() == ["Face", "Edge", "Vertex"]
    assert result.getSubObject("").countSubElements("Face") == result.FaceCount
    for kind in ("Face", "Edge", "Vertex"):
        assert snapshot.countSubElements(kind) == getattr(result, kind+"Count")
        for index in range(1, snapshot.countSubElements(kind)+1):
            element = result.getSubObject(kind+str(index))
            assert element and element.getElementTypes() == ["Element"]
            assert element.countSubElements("Element") == 1
            if kind == "Face":
                assert element.getFaces(.1)[1]
            elif kind == "Edge":
                assert element.getLines(.01)[1]
            else:
                assert len(element.getPoints(.01)[0]) == 1
                assert element.BoundBox.XLength == 0
    for name in ("Face0", "Face01", "Vertex-1", "Face999", "Edge1x", "Solid1", "Face1.0"):
        assert result.getSubObject(name) is None, name
    # Change signs while retaining the independent snapshot.
    result.Operation = "Cut"
    doc.recompute()
    assert result.isValid() and result.Geometry is not None
    assert native.classify_trim(result.Geometry, tuple(placement.Base), .001) == "outside"
    assert native.classify_trim(original, tuple(placement.Base), .001) == "inside"
    result.Geometry = original
    assert result.Geometry is None and not result.FaceCount and not result.SurfaceErrorBound.Value
    doc.recompute()
    assert native.classify_trim(result.Geometry, tuple(placement.Base), .001) == "outside"
    field.IsoValue = .33
    doc.recompute()
    assert result.isValid() and native.trim_inputs(result.Geometry)[0] != before[0]
    assert before == native.trim_inputs(original)
    # A rejected rebuild has no stale subelements or prior numerical bounds.
    result.MaximumCells = 3
    doc.recompute()
    assert not result.isValid() and result.Geometry is None
    assert result.FaceCount == 0 and result.SurfaceErrorBound.Value == 0
    assert result.getSubObject("Face1") is None
    result.MaximumCells = 4000000
    doc.recompute()
    assert result.isValid() and result.Geometry is not None
    # Invalid source recompute can skip the feature's own execute() entirely.
    field.Period = 0.
    doc.recompute()
    assert not field.isValid() and result.Geometry is None
    assert result.FaceCount == 0 and result.SurfaceErrorBound.Value == 0
    field.Period = 10.
    doc.recompute()
    assert field.isValid() and result.isValid() and result.Geometry is not None
    carrier.Height = 2.8
    doc.recompute()
    assert result.isValid() and native.trim_inputs(result.Geometry)[1] != before[1]
    expected = native.inspect_trim(result.Geometry)
    archived_inputs = native.trim_inputs(result.Geometry)
    with tempfile.TemporaryDirectory() as work:
        path = os.path.join(work, "boundary.FCStd")
        doc.saveAs(path)
        with zipfile.ZipFile(path) as archive:
            xml = archive.read("Document.xml")
            assert b"NativeTrimFeaturePython" in xml
            assert b"NativeTrim recompute" not in xml
            assert b"NativeTrim.v1" not in xml and b"coordIndex" not in xml
            # Persist the recipe and native graph. Measurements and display
            # buffers must always come from a fresh qualification.
            path_in_doc = f"./ObjectData/Object[@name='{result.Name}']/Properties/*"
            props = {p.get("name"): p for p in ET.fromstring(xml).findall(path_in_doc)}
            for key in ("NativeTrimSchema", "Field", "Carrier", "Operation",
                        "GeometricTolerance", "MaximumDepth"):
                assert key in props and len(props[key]), key
            assert "Shape" not in props
            stored = props["Geometry"].find("NativeTrim")
            assert stored is not None and stored.get("schema") == "2"
            assert archive.read(stored.get("file")).startswith(b"OCCT_IMPLICIT_TRIM 1\n")
            for key, prop in props.items():
                if prop.get("group") == "Trim result":
                    assert not len(prop) and not (prop.text or "").strip(), key
                    assert "value" not in prop.attrib, key
        name = result.Name
        App.closeDocument(doc.Name)
        assert snapshot.getLines(.01)[1] and native.trim_inputs(original) == before
        doc = App.openDocument(path)
        pending = doc.getObject(name)
        assert Implicit.nativeTrimStatus(pending)["state"] == "pending"
        assert pending.Geometry is None and not pending.SolidValidated
        doc.recompute()
        # FreeCAD renormalizes this non-axis-aligned placement on load.
        # If either operand changes, even by one bit, requalify a fresh graph.
        result = doc.getObject(name)
        assert result is not None and result.isValid() and result.Geometry is not None
        state = "restored" if native.trim_inputs(result.Geometry) == archived_inputs else "rebuilt"
        assert Implicit.nativeTrimStatus(result)["state"] == state
        actual = native.inspect_trim(result.Geometry)
        for key in ("face_count", "edge_count", "vertex_count", "operation", "sources", "regions"):
            assert actual[key] == expected[key], (key, actual, expected)
        assert result.getSubObject("Edge1") is not None
        App.closeDocument(doc.Name)


def placed_lattice():
    doc = App.newDocument("TrimPlacement")
    field = doc.addObject("Implicit::Feature", "Gyroid")
    field.Function, field.Period, field.IsoValue = "Gyroid", 10., 0.
    field.DomainMin, field.DomainMax = (0,0,0), (10,10,10)
    cube = doc.addObject("Part::Box", "Cube")
    cube.Length = cube.Width = cube.Height = 10.
    frame = App.Placement(App.Vector(63.,-21.,14.),App.Rotation(App.Vector(.3,-.4,1.),32.66))
    field.Placement = cube.Placement = frame
    doc.recompute()
    doc.commitTransaction()
    result = ImplicitTrim.create(field, cube)
    assert native.trim_inputs(result.Geometry)[-1]
    assert result.FaceCount == 13 and result.EdgeCount == 30 and result.VertexCount == 19
    assert result.PointContacts == 2 and result.SurfaceErrorBound.Value <= .1
    for point, expected in ((1.,"outside"), (9.,"inside"), (5.,"boundary")):
        world = frame.multVec(App.Vector(point,point,point))
        assert native.classify_trim(result.Geometry,tuple(world),.01) == expected
        query = Implicit.classifyNative(result.getSubObject(""), tuple(world), .01)
        assert query["placement_resolved"] and not query["solid_validated"]
        assert not query["material_validated"] and query["region"] == query["selected_solid"] == 0
        if expected == "boundary":
            assert query["state"] == "near_boundary" and query["has_boundary_witness"]
            assert query["witness_distance_upper_bound"] <= .01
            assert query["witness_bracket_width"] <= .01/256
        else:
            assert query["state"] == expected and query["distance_lower_bound"] > .01
    # A moved source does not change a published snapshot. A mismatched
    # placement with the carrier outside the field rejects before publication.
    original = result.Geometry
    cube.Placement = App.Placement()
    doc.recompute()
    assert not result.isValid() and result.Geometry is None and not result.FaceCount
    assert native.inspect_trim(original)["edge_count"] == 30
    App.closeDocument(doc.Name)


def isolated_corner(owner):
    # For 0 <= x,y,z <= .5 the three derivatives are positive. On each
    # outer side even one term is >= sin(pi/11)*cos(pi/11) > .21.
    # The origin therefore belongs to its own sublevel component, with
    # intercepts given exactly by sin(2*pi*x/11) = .21 on each axis.
    info = native.inspect_trim(owner)
    assert len(set(info["regions"])) == 2
    corner = {
        i: App.Vector(*p) for i, p in enumerate(info["vertices"], 1)
        if max(map(abs, p)) < .5
    }
    radius = 11. * math.asin(.21) / (2. * math.pi)
    assert len(corner) == 4
    for axis in ((0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1)):
        target = App.Vector(*axis) * radius
        assert min((p - target).Length for p in corner.values()) <= info["transport_bound"]
    edges = [i for i, (a, b) in enumerate(info["edge_vertices"]) if a in corner or b in corner]
    assert len(edges) == 6 and all(set(info["edge_vertices"][i]) <= corner.keys() for i in edges)
    faces = {f for i in edges for f in info["edge_faces"][i]}
    assert len(faces) == 4 and sum(info["sources"][f-1] == 0 for f in faces) == 1
    region = info["regions"][min(faces)-1]
    assert faces == {i for i, r in enumerate(info["regions"], 1) if r == region}
    assert native.classify_trim(owner, (.05, .05, .05), .01) == "inside"
    assert native.classify_trim(owner, (.45, .45, .45), .01) == "outside"


def close_sheets(owner, level):
    """Analytic root pairs must stay on distinct native patches after a live edit."""
    sources = native.inspect_trim(owner)["sources"]
    patches = {
        i: native.trim_face(owner, i) for i, source in enumerate(sources, 1) if source == 0
    }
    k = 2 * math.pi / 10
    if level == .999:
        # Along the box edge the gyroid reduces to sin(k*x).
        assert len(patches) == 2
        x = math.acos(level) / k
        roots = [(2.5 - x, 0., 0.), (2.5 + x, 0., 0.)]
    else:
        # Along this diagonal the gyroid is sqrt(2)*cos(k*t) + sin(k*t)^2.
        assert level == 1.4143 and len(patches) == 8
        offset = math.acos(math.sqrt(.5) + math.sqrt(1.5 - level)) / k
        assert 2 * math.sqrt(2) * offset < .1
        roots = [(6.25, 5 + t, 7.5 - t) for t in (-offset, offset)]
    selected = set()
    for root in roots:
        faces = [i for i, patch in patches.items() if native.in_domain(patch, root)]
        assert len(faces) == 1
        selected.add(faces[0])
        assert native.classify_trim(owner, root, .001) == "boundary"
    assert len(selected) == 2


def single_gyroid():
    doc = App.newDocument("SingleGyroid")
    obj = ImplicitTrim.create_gyroid(doc)
    assert doc.Objects == [obj] and not obj.OutList
    assert not hasattr(obj, "Shape") and obj.isValid()
    for prop in ("Period", "IsoValue", "GeometricTolerance", "MaximumDepth",
                 "MaximumCells", "SurfaceErrorBound", "DisplayTriangles"):
        assert obj.getDocumentationOfProperty(prop), prop
    assert (obj.Length.Value, obj.Width.Value, obj.Height.Value, obj.Period.Value) == (10.,)*4
    assert obj.IsoValue == 0. and obj.PointContacts == 2
    assert (obj.FaceCount, obj.EdgeCount, obj.VertexCount) == (13,30,19)
    assert 0 < obj.SurfaceErrorBound.Value <= .1
    original = obj.Geometry
    triangles = obj.DisplayTriangles
    obj.GeometricTolerance = .025
    doc.recompute()
    assert obj.isValid() and obj.Geometry is not None, obj.BackendStatus
    assert (obj.FaceCount, obj.EdgeCount, obj.VertexCount) == (13, 30, 19)
    assert obj.DisplayTriangles > triangles
    assert 0. < obj.CurveErrorBound.Value <= obj.SurfaceErrorBound.Value <= .025
    obj.GeometricTolerance = .1
    # Level 1.3 has a cluster of tiny triangles that collapse on a uniform
    # 24-bit grid. Check the actual binary32 coordinates in the contact audit.
    # At 1.42 the first rounding frame collapses an edge near the outer wall.
    # Level 1.4 and the two-period cube also exercise the adaptive budget.
    for pitch, level in (
        (5., 0.), (10., .0001), (10., .999), (10., 1.3),
        (10., 1.4), (10., 1.4142), (10., 1.4143), (10., 1.42),
    ):
        obj.Period, obj.IsoValue = pitch, level
        doc.recompute()
        assert obj.isValid() and obj.Geometry is not None, obj.BackendStatus
        assert obj.DisplayTriangles <= obj.MaximumTriangles and obj.FaceCount > 1
        assert 0 < obj.SurfaceErrorBound.Value <= .1
        if level in (.999, 1.4143):
            close_sheets(obj.Geometry, level)
    # Several separated clusters need different rounding offsets at once.
    # At this sign two vertices with no common triangle also round to the
    # same point on the first otherwise outward-facing trial.
    obj.Operation, obj.IsoValue = "Cut", -1.4142
    doc.recompute()
    assert obj.isValid() and obj.Geometry is not None, obj.BackendStatus
    data = native.trim_display(obj.Geometry)
    assert len(set(data["points"])) == len(data["points"])
    assert native.inspect_trim(obj.Geometry)["sources"].count(0) == 2
    assert 0 < obj.CurveErrorBound.Value <= obj.SurfaceErrorBound.Value <= .1
    obj.Operation = "Common"
    obj.IsoValue = 1.
    doc.recompute()
    assert not obj.isValid() and obj.Geometry is None and not obj.DisplayTriangles
    assert "nontransverse" in obj.BackendStatus and "tangency" in obj.BackendStatus, obj.BackendStatus
    obj.IsoValue, obj.Period, obj.Length = .21, 11., 9.
    doc.recompute()
    assert obj.isValid() and obj.Geometry is not None, obj.BackendStatus
    assert native.trim_inputs(original) != native.trim_inputs(obj.Geometry)
    isolated_corner(obj.Geometry)
    obj.Placement = App.Placement(App.Vector(10.,-3.,5.), App.Rotation(App.Vector(1.,2.,3.),60.))
    doc.recompute()
    p = native.trim_vertex(obj.Geometry,1).Point
    placed = obj.getSubObject("Vertex1").getPoints(.1)[0][0]
    assert (App.Vector(*placed)-obj.Placement.multVec(p)).Length < 1.e-9
    snapped = Implicit.snapNative(obj.getSubObject("Vertex1"), "Endpoint", (0.,0.,0.))
    assert len(snapped) == 1 and (App.Vector(*snapped[0])-App.Vector(*placed)).Length < 1.e-9
    edge = native.trim_edge(obj.Geometry,1)
    selected = obj.getSubObject("Edge1")
    points = Implicit.snapNative(selected,"Endpoint",(0.,0.,0.))
    assert len(points) == len(edge.Vertexes)
    for vertex in edge.Vertexes:
        expected = obj.Placement.multVec(vertex.Point)
        assert min((expected-App.Vector(*x)).Length for x in points) < 1.e-9
    parameter = edge.getParameterByLength(edge.Length/2.)
    expected = obj.Placement.multVec(edge.valueAt(parameter))
    for mode in ("Near","Midpoint"):
        point = Implicit.snapNative(selected,mode,tuple(expected))
        assert len(point) == 1 and (expected-App.Vector(*point[0])).Length < 1.e-6
    refused(lambda: Implicit.classifyNative(selected,(0.,0.,0.)),NotImplementedError)
    local = App.Vector(1.,1.,1.)
    placed = obj.Placement.multVec(local)
    assert Implicit.classifyNative(obj.getSubObject(""),tuple(placed),.01)["state"] == "outside"
    # A finite gyroid recipe retains its own material sign and domain when
    # used in a subsequent Boolean. A larger tool must not extend the field.
    inner = doc.addObject("Part::Cylinder", "Inner")
    inner.Placement = obj.Placement.multiply(
        App.Placement(App.Vector(5., 5., 1.), App.Rotation()))
    inner.Radius, inner.Height = 2., 8.
    doc.recompute()
    doc.commitTransaction()
    check = tuple(obj.Placement.multVec(App.Vector(5.,5.,5.)))
    common = ImplicitTrim.create(obj, inner)
    cut = ImplicitTrim.create(obj, inner, "Cut")
    assert native.classify_trim(common.Geometry, check, .01) == "inside"
    assert native.classify_trim(cut.Geometry, check, .01) == "outside"
    obj.Operation = "Cut"
    doc.recompute()
    assert native.classify_trim(common.Geometry, check, .01) == "outside"
    assert native.classify_trim(cut.Geometry, check, .01) == "inside"
    inner.Radius = 6.
    doc.recompute()
    assert not common.isValid() and not cut.isValid()
    assert common.Geometry is None and cut.Geometry is None
    obj.Period = 0.
    doc.recompute()
    assert not obj.isValid() and obj.Geometry is None and not obj.FaceCount
    App.closeDocument(doc.Name)


def contact_elements():
    doc = App.newDocument("TrimContacts")
    field = doc.addObject("Implicit::Feature", "Ball")
    field.Function, field.Radius = "Sphere", 1.
    field.DomainMin, field.DomainMax = (-4.,)*3, (4.,)*3
    carrier = doc.addObject("Part::Feature", "Tool")
    carrier.Shape = Part.makeCylinder(1., 2., App.Vector(0., 0., -1.))
    doc.recompute()
    doc.commitTransaction()
    result = ImplicitTrim.create(field, carrier)
    snapshot = result.getSubObject("")
    assert snapshot.countSubElements("ContactEdge") == 1
    assert snapshot.countSubElements("ContactVertex") == 2
    assert result.VertexCount == result.EdgeCount == 0
    assert result.getSubObject("ContactVertex3") is None
    assert result.getSubObject("ContactEdge0") is None
    assert result.getSubObject("ContactEdge1x") is None
    points = [result.getSubObject("ContactVertex%d" % i).getPoints(.01)[0][0] for i in (1, 2)]
    assert sorted(p[2] for p in points) == [-1., 1.]
    circle = result.getSubObject("ContactEdge1")
    assert len(circle.getPoints(.01)[0]) == 1
    vertex, = Implicit.snapNative(circle, "Endpoint", (0., 0., 0.))
    midpoint, = Implicit.snapNative(circle, "Midpoint", (0., 0., 0.))
    assert (App.Vector(*vertex) + App.Vector(*midpoint)).Length < 1.e-12
    near, = Implicit.snapNative(circle, "Near", (3., -4., 1.))
    assert (App.Vector(*near) - App.Vector(.6, -.8, 0.)).Length < 1.e-12
    assert not Implicit.snapNative(circle, "Near", (0., 0., 2.))
    App.closeDocument(doc.Name)


def annulus():
    doc = App.newDocument("TrimRings")
    field = doc.addObject("Implicit::Feature", "Ball")
    field.Function, field.Radius = "Sphere", 1.1
    field.DomainMin, field.DomainMax = (-3., -3., -3.), (3., 3., 3.)
    carrier = doc.addObject("Part::Cylinder", "Cylinder")
    carrier.Radius, carrier.Height = 2., 1.
    carrier.Placement.Base = App.Vector(0., 0., -.5)
    doc.recompute()
    doc.commitTransaction()
    feature = ImplicitTrim.create(field, carrier, "Cut")
    info = native.inspect_trim(feature.Geometry)
    planar = []
    for index, source in enumerate(info["sources"], 1):
        if source:
            face = native.trim_face(feature.Geometry, index)
            if isinstance(face.Surface, Part.Plane):
                planar.append(face)
    assert len(planar) == 2 and all(len(face.Wires) == 2 and face.isValid() for face in planar)
    assert native.classify_trim(feature.Geometry, (1.3, 0, 0)) == "inside"
    assert native.classify_trim(feature.Geometry, (0, 0, 0)) == "outside"
    assert native.classify_trim(feature.Geometry, (math.sqrt(.96), 0, .5), .01) == "boundary"
    # A query on a cylinder must pick the correct chart. A field projection
    # beyond the flat cap has no admissible local foot on the trimmed sheet.
    for radius, field_side in ((1.1,True), (2.,False)):
        results = []
        for i, source in enumerate(info["sources"],1):
            if bool(source) == field_side:
                continue
            if source and not isinstance(native.trim_face(feature.Geometry,i).Surface,Part.Cylinder):
                continue
            element = feature.getSubObject("Face%d" % i)
            results.extend(Implicit.snapNative(element,"Near",(radius+.03,0.,0.)))
            if not source:
                assert not Implicit.snapNative(element,"Near",(0.,0.,1.15))
        assert len(results) == 1 and (App.Vector(*results[0])-App.Vector(radius,0,0)).Length < 1.e-5
    App.closeDocument(doc.Name)


try:
    kernel()
    document()
    placed_lattice()
    single_gyroid()
    contact_elements()
    annulus()
    print("native trim FreeCAD smoke test passed", flush=True)
except BaseException:
    traceback.print_exc()
    raise

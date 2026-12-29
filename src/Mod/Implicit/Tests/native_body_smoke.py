# SPDX-License-Identifier: LGPL-2.1-or-later
"""Validate the owned mixed-solid contract under the matched FreeCADCmd."""
from collections import Counter
import math
import os
import tempfile
import time
import traceback
import xml.etree.ElementTree as ET
import zipfile

import FreeCAD as App
import Implicit
import ImplicitOCCT as native
import ImplicitTrim
import Part


def refuses(call, exception):
    try:
        call()
    except exception:
        return
    raise AssertionError("Unexpected success")


def wait(job):
    limit = time.monotonic() + 120.
    while time.monotonic() < limit:
        state = native.native_job_status(job)
        if state["state"] not in ("queued", "running", "cancelling"):
            return state
        time.sleep(.005)
    raise AssertionError("Native solid build stalled")


def checked(owner):
    info = native.inspect_trim(owner)
    assert info["material_validated"] and info["solid_validated"]
    assert not info["solid_generic_occt_supported"]
    assert info["solid_count"] == len(info["solids"]) == len(set(info["regions"])) > 0
    assert info["shell_count"] == len(info["shells"]) == len(set(info["components"]))
    assert info["shell_count"] >= info["solid_count"]
    assert 0. < info["maximum_tolerance"] <= info["tolerance"] <= .1
    assert 0. <= info["maximum_pcurve_deviation"] <= info["native_curve_bound"]
    assert 0. < info["surface_bound"] <= info["tolerance"]
    assert 0. < info["volume_lower"] <= info["volume_upper"]
    assert info["volume_upper"] - info["volume_lower"] <= info["volume_tolerance"]
    assert info["volume_cells"] and info["region_cells"]
    assert info["face_witnesses"] == info["face_count"]
    assert info["seam_segments"] == sum(len(chain)-1 for chain in native.trim_display(owner)["edges"])
    assert info["native_contact_tests"] >= info["native_contact_pairs"] > 0
    seen = []
    for r, solid in enumerate(info["solids"], 1):
        assert solid["shape_type"] == "Solid" and solid["shells"]
        assert 0. < solid["volume_lower"] <= solid["volume_upper"]
        assert solid["clearance"] > 0.
        probe = native.query_trim_solid(owner, solid["interior"], solid["clearance"]*.5)
        assert probe["state"] == "inside" and probe["region"] == r
        assert probe["distance_lower_bound"] >= solid["clearance"]
        for j in range(1, info["solid_count"] + 1):
            probe = native.query_trim_solid(owner, solid["interior"], 0., solid=j)
            assert probe["state"] == ("inside" if j == r else "outside")
        for j, index in enumerate(solid["shells"]):
            seen.append(index)
            shell = info["shells"][index - 1]
            assert shell["closed"] and shell["region"] == r
            assert shell["cavity"] == (j > 0)
            if j:
                assert shell["parent"] == solid["shells"][0]
            assert shell["euler"] <= 2 and shell["euler"] % 2 == 0
            assert shell["faces"] == [f for f, c in enumerate(info["components"], 1) if c == index]
            assert all(info["regions"][f-1] == r for f in shell["faces"])
    assert sorted(seen) == list(range(1, info["shell_count"] + 1))
    return info


def api():
    f = native.bounded_sphere((0.,)*3, 1., (-3.,)*3, (3.,)*3)
    stock = Part.makeBox(4., 4., 4., App.Vector(-2., -2., -2.))
    boundary = native.native_trim(stock, f, "cut")
    old = native.inspect_trim(boundary)
    assert not old["material_validated"] and not old["solid_validated"]
    assert old["solid_count"] == old["shell_count"] == 0
    assert "solids" not in old and "volume_lower" not in old
    refuses(lambda: native.query_trim_solid(boundary, (0.,)*3), ValueError)
    direct = native.native_body(stock, f, "cut", volume_tolerance=.01)
    info = checked(direct)
    assert len(native.trim_inputs(boundary)) == 10
    assert native.trim_inputs(direct) == (*native.trim_inputs(boundary), (.01, 1000000, 80000000))
    assert native.trim_display(boundary) == native.trim_display(direct)
    assert info["shell_count"] == 2 and info["solid_count"] == 1
    assert info["volume_lower"] <= 64.-4.*math.pi/3 <= info["volume_upper"]
    assert info["volume_tolerance"] == .01
    q = native.query_trim_solid(direct, (1., 0., 0.), .001, 1)
    assert q["state"] == "boundary" and q["region"] == 1
    assert q["witness_width"] <= .001/256 and q["witness_distance"] <= .001
    for side in ("inside", "outside"):
        assert native.classify_trim(direct, q[side], 0.) == side
        assert native.query_trim_solid(direct, q[side], 0., 1)["state"] == side
    for i in (-1, 2):
        refuses(lambda: native.query_trim_solid(direct, (0.,)*3, solid=i), ValueError)
    refuses(lambda: native.query_trim_solid(direct, (0.,)*3, solid=True), TypeError)
    refuses(lambda: native.native_body(f, stock, "cut"), ValueError)
    refuses(lambda: native.native_trim(stock, f, volume_tolerance=.1), ValueError)
    refuses(lambda: native.native_trim(stock, f, build_solid=1), TypeError)
    refuses(lambda: native.native_body(stock, f, volume_tolerance=True), TypeError)
    refuses(lambda: native.native_body(stock, f, maximum_contact_tests=False), ValueError)
    refuses(lambda: native.native_body(stock, f, maximum_volume_cells=True), ValueError)
    for settings in (dict(volume_tolerance=-.1), dict(volume_tolerance=float("nan")),
                     dict(maximum_volume_cells=0), dict(maximum_contact_tests=400000001)):
        refuses(lambda: native.native_body(stock, f, **settings), ValueError)
    job = native.start_trim_job(stock, f, "cut", build_solid=True, volume_tolerance=.01)
    stock.Placement = App.Placement(App.Vector(10, 0, 0), App.Rotation())
    assert wait(job)["state"] == "ready"
    result = native.take_trim_job(job)
    assert checked(result) == info
    assert native.native_job_status(job)["state"] == "consumed"
    refuses(lambda: native.take_trim_job(job), RuntimeError)
    info["solids"][0]["shells"].clear()
    info["shells"][0]["faces"].clear()
    assert checked(direct) == checked(result)
    stock.Placement = App.Placement()
    for setting, reason in (("maximum_volume_cells", "volume"), ("maximum_contact_tests", "contact")):
        job = native.start_trim_job(stock, f, "cut", build_solid=True, **{setting: 1})
        state = wait(job)
        assert state["state"] == "failed" and f"body_{reason}_budget" in state["error"], state
        refuses(lambda: native.take_trim_job(job), RuntimeError)
    outside = native.bounded_sphere((2.5, 0., 0.), .5, (-3.,)*3, (3.,)*3)
    empty = native.native_body(outside, stock)
    info = native.inspect_trim(empty)
    assert info["material_validated"] and not info["solid_validated"]
    assert info["volume_lower"] == info["volume_upper"] == 0.
    assert not info["solids"] and not info["shells"] and len(info["point_contacts"]) == 1
    assert native.query_trim_solid(empty, (2., 0., 0.))["state"] == "outside"
    refuses(lambda: native.query_trim_solid(empty, (2., 0., 0.), solid=1), ValueError)
    print("Native solid owner and worker passed", flush=True)


def surface(element, count):
    # Check the caller-visible FreeCAD tessellation independently of the
    # native reports. The signed volume here is for orientation only.
    points, triangles = element.getFaces(.1)
    assert len(triangles) == count and points
    uses = Counter((t[j], t[(j+1) % 3]) for t in triangles for j in range(3))
    assert len(uses) == 3*len(triangles)
    assert all(i != j and uses[j, i] == 1 for i, j in uses)
    p = points[0]
    return math.fsum((points[i]-p).dot((points[j]-p).cross(points[k]-p))
                     for i, j, k in triangles)/6.


def elements(obj):
    report = checked(obj.Geometry)
    assert obj.BuildSolid and obj.SolidValidated
    assert obj.SolidCount == obj.RegionCount == report["solid_count"]
    assert obj.ShellCount == report["shell_count"]
    assert obj.VolumeLower.Value == report["volume_lower"]
    assert obj.VolumeUpper.Value == report["volume_upper"]
    assert obj.SurfaceErrorBound.Value == report["surface_bound"]
    assert not hasattr(obj, "Shape")
    whole = Implicit.nativeGeometry(obj)
    assert whole.countSubElements("Shell") == obj.ShellCount
    assert whole.countSubElements("Solid") == obj.SolidCount
    assert {"Face", "Edge", "Vertex", "Solid", "Shell"}.issubset(whole.getElementTypes())
    for bad in ("Solid", "Solid0", "Solid01", "Shell-1", "Shell2x",
                f"Solid{1+obj.SolidCount}", f"Shell{1+obj.ShellCount}"):
        assert obj.getSubObject(bad) is None, bad
    signed = []
    for index, shell in enumerate(report["shells"], 1):
        segment = obj.getSubObject(f"Shell{index}")
        assert segment and segment.BoundBox.XLength > 0
        refuses(lambda: Implicit.classifyNative(segment, (0.,)*3), NotImplementedError)
        signed.append(surface(segment, shell["triangle_count"]))
        assert (signed[-1] < 0.) == shell["cavity"]
    for index, solid in enumerate(report["solids"], 1):
        element = obj.getSubObject(f"Solid{index}")
        assert element and element.BoundBox.XLength > 0
        count = sum(report["shells"][i-1]["triangle_count"] for i in solid["shells"])
        volume = surface(element, count)
        assert volume > 0.
        assert math.isclose(volume, math.fsum(signed[i-1] for i in solid["shells"]),
                            rel_tol=1.e-10, abs_tol=1.e-14)
        union = Implicit.classifyNative(whole, solid["interior"], .00001)
        assert union["solid_validated"] and union["material_validated"]
        assert union["state"] == "inside" and union["region"] == index
        assert union["selected_solid"] == 0
        for j, other in enumerate(report["solids"], 1):
            q = Implicit.classifyNative(element, other["interior"], .00001)
            assert q["state"] == ("inside" if index == j else "outside"), q
            assert q["solid_validated"] and q["material_validated"]
            assert q["selected_solid"] == index and q["region"] == (index if index == j else 0)
    assert math.isclose(sum(signed), surface(whole, obj.DisplayTriangles), rel_tol=1.e-10)


def cleared(obj):
    assert not obj.isValid() and obj.Geometry is None and not obj.SolidValidated
    assert not obj.SolidCount and not obj.ShellCount and not obj.FaceCount
    assert not obj.VolumeLower.Value and not obj.VolumeUpper.Value
    assert obj.getSubObject("Solid1") is None


def file_check(doc, obj):
    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, "body.FCStd")
        doc.saveAs(path)
        with zipfile.ZipFile(path) as archive:
            root = ET.fromstring(archive.read("Document.xml"))
            data = root.findall(f"./ObjectData/Object[@name='{obj.Name}']/Properties/*")
            properties = {p.get("name"): p for p in data}
            for name in ("BuildSolid", "VolumeTolerance", "MaximumVolumeCells", "MaximumSolidTests"):
                assert len(properties[name]), name
            assert "Shape" not in properties
            stored = properties["Geometry"].find("NativeTrim")
            assert stored is not None and stored.get("schema") == "2"
            assert archive.read(stored.get("file")).startswith(b"OCCT_IMPLICIT_TRIM 1\n")
            for key, prop in properties.items():
                if prop.get("group") in ("Solid result", "Trim result"):
                    assert not len(prop) and "value" not in prop.attrib, key
        name = obj.Name
        original = obj.getSubObject("Solid1")
        App.closeDocument(doc.Name)
        assert original.getFaces(.1)[1]
        doc = App.openDocument(path)
        pending = doc.getObject(name)
        assert Implicit.nativeTrimStatus(pending)["state"] == "pending"
        assert pending.Geometry is None and not pending.SolidValidated
        doc.recompute()
        assert Implicit.nativeTrimStatus(pending)["state"] == "restored"
        obj = doc.getObject(name)
        assert obj.isValid() and obj.Geometry and obj.BuildSolid
        elements(obj)
        App.closeDocument(doc.Name)


def document():
    doc = App.newDocument("Body")
    doc.UndoMode = 1
    f = doc.addObject("Implicit::Feature", "Field")
    f.Function, f.Radius = "Sphere", 1.
    f.DomainMin, f.DomainMax = (-3.,)*3, (3.,)*3
    stock = doc.addObject("Part::Box", "Box")
    stock.Length = stock.Width = stock.Height = 4.
    stock.Placement = App.Placement(App.Vector(-2., -2., -2.), App.Rotation())
    doc.recompute()
    doc.commitTransaction()
    result = ImplicitTrim.create(f, stock, "Cut", build_solid=True, volume_tolerance=.01)
    assert result.SolidCount == 1 and result.ShellCount == 2
    elements(result)
    boundary = native.native_trim(stock.Shape, native.bounded_sphere((0.,)*3, 1., (-3.,)*3, (3.,)*3), "cut")
    previous = result.Geometry
    result.Geometry = boundary
    assert not result.SolidValidated and not result.SolidCount and result.Geometry is None
    doc.recompute()
    assert result.isValid() and result.SolidValidated
    result.MaximumVolumeCells = 1
    doc.recompute()
    cleared(result)
    assert "body_volume_budget" in result.BackendStatus, result.BackendStatus
    result.MaximumVolumeCells = 1000000
    result.MaximumSolidTests = 1
    doc.recompute()
    cleared(result)
    assert "body_contact_budget" in result.BackendStatus, result.BackendStatus
    result.MaximumSolidTests = 80000000
    result.Operation = "Common"
    doc.recompute()
    assert result.isValid() and result.SolidValidated and result.ShellCount == 1
    assert result.EdgeCount == result.VertexCount == 0
    assert not result.getSubObject("Solid1").getLines(.1)[1]
    assert native.query_trim_solid(previous, (0.,)*3)["state"] == "outside"
    assert native.query_trim_solid(result.Geometry, (0.,)*3)["state"] == "inside"
    elements(result)
    result.BuildSolid = False
    doc.recompute()
    assert result.Geometry and result.isValid() and not result.SolidValidated
    assert result.getSubObject("Solid1") is None and not result.VolumeUpper.Value
    result.BuildSolid = True
    result.Operation = "Cut"
    doc.recompute()
    file_check(doc, result)


def placed_brackets(obj):
    # A local bracket of order 1e-10 mm can round to a single world point.
    # Check the points actually returned to Python, including after rotation.
    tilt = App.Rotation(App.Vector(1., 2., 3.), 23.)
    original = obj.Placement
    for shift, rotation in ((0., App.Rotation()), (5000., tilt),
                            (1.e7, App.Rotation()), (1.e8, tilt), (1.e10, tilt)):
        obj.Placement = App.Placement(App.Vector(shift, 0., 0.), rotation)
        obj.Document.recompute()
        frame = obj.Placement
        for anchor in ((0., 8.75, 8.75), (5.,)*3):
            world = tuple(frame.multVec(App.Vector(*anchor)))
            for index, name in enumerate(("", "Solid1")):
                q = Implicit.classifyNative(obj.getSubObject(name), world, .1)
                assert q["material_validated"] and q["solid_validated"]
                assert q["selected_solid"] == index
                if shift == 1.e10:
                    assert not q["placement_resolved"] and not q["has_boundary_witness"]
                    assert q["state"] == "unresolved" and q["region"] == 0
                    continue
                assert q["placement_resolved"] and q["state"] == "near_boundary", q
                assert q["has_boundary_witness"] and q["region"] == 1
                a, b = q["witness_first"], q["witness_last"]
                assert 0. < math.dist(a, b) <= q["witness_bracket_width"] <= .1/256.
                for side, p in (("inside", a), ("outside", b)):
                    assert math.dist(world, p) <= q["witness_distance_upper_bound"] <= .1
                    local = tuple(frame.inverse().multVec(App.Vector(*p)))
                    proof = native.query_trim_solid(obj.Geometry, local, 0.)
                    assert proof["state"] == side and proof["region"] == int(side == "inside")
    obj.Placement = original
    obj.Document.recompute()


def editable():
    doc = App.newDocument("GyroidSolid")
    refuses(lambda: ImplicitTrim.create_gyroid(doc, volume_tolerance=.01), ValueError)
    refuses(lambda: ImplicitTrim.create_gyroid(doc, build_solid=1), TypeError)
    refuses(lambda: ImplicitTrim.create_gyroid(doc, build_solid=True, volume_tolerance=-.1), ValueError)
    assert not doc.Objects and App.getActiveTransaction() is None
    obj = ImplicitTrim.create_gyroid(doc, build_solid=True)
    elements(obj)
    assert obj.VolumeLower.Value < 500. < obj.VolumeUpper.Value
    assert len(doc.Objects) == 1
    placed_brackets(obj)
    obj.IsoValue = -1.5
    doc.recompute()
    assert obj.PointContacts == 8 and obj.SolidCount == 0 and not obj.SolidValidated
    q = Implicit.classifyNative(obj.getSubObject(""), (8.75,)*3, .1)
    assert q["material_validated"] and not q["solid_validated"]
    assert q["region"] == q["selected_solid"] == 0 and q["state"] == "outside"
    obj.IsoValue = .21
    doc.recompute()
    assert obj.SolidCount == 2
    info = checked(obj.Geometry)
    corner = native.query_trim_solid(obj.Geometry, (.01,)*3, .001)["region"]
    assert corner in (1, 2)
    assert obj.getSubObject(f"Solid{corner}").BoundBox.XMax < .5
    assert obj.getSubObject(f"Solid{3-corner}").BoundBox.XMax > 9.
    assert sum(s["volume_lower"] for s in info["solids"]) >= obj.VolumeLower.Value
    file_check(doc, obj)


try:
    api()
    document()
    editable()
    print("native body FreeCAD smoke test passed", flush=True)
except BaseException:
    traceback.print_exc()
    os._exit(1)

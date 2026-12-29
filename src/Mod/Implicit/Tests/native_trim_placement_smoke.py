# SPDX-License-Identifier: LGPL-2.1-or-later
"""Native operand and output placement through real FreeCAD container paths."""
import os
import tempfile
import traceback

import FreeCAD as App
import Implicit
import ImplicitOCCT as native
from ImplicitOperands import common_part, resolve
import ImplicitTrim
import Part  # noqa: F401


def pose(x, y, z, degrees):
    return App.Placement(App.Vector(x, y, z), App.Rotation(App.Vector(.3, -.7, .8), degrees))


def frame(doc, name, placement, parent=None):
    item = doc.addObject("App::Part", name)
    item.Placement = placement
    if parent:
        parent.addObject(item)
    return item


def alias(doc, name, source, placement, parent=None, follow=True):
    item = doc.addObject("App::Link", name)
    item.LinkedObject = source
    item.LinkTransform = follow
    item.LinkPlacement = placement
    if parent:
        parent.addObject(item)
    return item


def sources(doc, parent=None):
    field = doc.addObject("Implicit::Feature", "Field")
    field.Function, field.Radius = "Sphere", 1.3
    field.Center = (0., 0., 1.4)
    field.DomainMin, field.DomainMax = (-10.,)*3, (10.,)*3
    box = doc.addObject("Part::Box", "Stock")
    box.Length = box.Width = box.Height = 4.
    box.Placement = pose(-2., -2., -2., 0.)
    if parent:
        parent.addObject(field)
        parent.addObject(box)
    doc.recompute()
    doc.commitTransaction()
    return field, box


def mapped(obj, name):
    return ";" + obj.Geometry.getElementName(name, 1) + "." + name


def world(root, path, frame, inside=(0., 0., 1.4)):
    whole = root.getSubObject(path)
    solid = root.getSubObject(path + "Solid1")
    assert whole and solid, (root, path)
    for shape in (whole, solid):
        for point, expected in ((inside, "inside"), ((3., 0., -1.), "outside")):
            p = frame.multVec(App.Vector(*point))
            answer = Implicit.classifyNative(shape, tuple(p), .001)
            assert answer["state"] == expected, (path, p, answer, expected)


def placed_elements(obj, root, path, frame):
    assert obj.isValid() and obj.SolidValidated, obj.BackendStatus
    for name in ("Face1", "Edge1", "Vertex1", "Shell1", "Solid1"):
        ref = mapped(obj, name)
        selected = root.getSubObject(path + ref)
        assert selected, (root, path, ref)
        local = obj.getSubObject(name, transform=False)
        if name.startswith("Vertex"):
            a, b = local.getPoints(.1)[0], selected.getPoints(.1)[0]
            p = frame.multVec(a[0])
            snap, = Implicit.snapNative(selected, "Endpoint", tuple(p), .01)
            assert (App.Vector(*snap) - p).Length < 1.e-8
        elif name.startswith("Edge"):
            a, b = local.getLines(.1)[0], selected.getLines(.1)[0]
            for mode in ("Endpoint", "Midpoint", "Near"):
                cursor = a[0]
                candidates = Implicit.snapNative(local, mode, tuple(cursor), .01)
                actual = Implicit.snapNative(selected, mode, tuple(frame.multVec(cursor)), .01)
                assert actual and len(candidates) == len(actual)
                for q, r in zip(candidates, actual):
                    assert (frame.multVec(App.Vector(*q)) - App.Vector(*r)).Length < 1.e-7
        else:
            a, b = local.getFaces(.1)[0], selected.getFaces(.1)[0]
        assert a and len(a) == len(b)
        for i in {0, len(a)//2, len(a)-1}:
            assert (frame.multVec(a[i]) - b[i]).Length < 1.e-8, (path, name, a[i], b[i])


def nested(folder):
    doc = App.newDocument()
    doc.UndoMode = 1
    top = frame(doc, "Top", pose(18., 23., -10., 17.))
    inner = frame(doc, "Inner", pose(-8., 4., 7., -44.), top)
    other = frame(doc, "Other", pose(3., -9., 7., 13.), top)
    field, box = sources(doc, inner)
    assert common_part(field, box) == inner
    local = ImplicitTrim.create(field, box, build_solid=True, container=inner)
    remote = ImplicitTrim.create(field, box, build_solid=True, container=other, name="Remote")
    same = native.trim_inputs(local.Geometry)

    def verify():
        p = top.Placement.multiply(inner.Placement)
        assert native.trim_inputs(local.Geometry) == same
        assert local.getParentGeoFeatureGroup() == inner and remote.getParentGeoFeatureGroup() == other
        world(top, "Inner.NativeTrim.", p)
        world(top, "Other.Remote.", p)
        placed_elements(local, top, "Inner.NativeTrim.", p)
        placed_elements(remote, top, "Other.Remote.", top.Placement.multiply(other.Placement))

    verify()
    remote_inputs = native.trim_inputs(remote.Geometry)
    top.Placement = pose(-12., 1., 18., 72.)
    doc.recompute()
    verify()
    assert native.trim_inputs(remote.Geometry) == remote_inputs
    doc.openTransaction("Move the operand container")
    inner.Placement = pose(-3., 2., -8., -51.)
    doc.recompute()
    doc.commitTransaction()
    verify()
    assert native.trim_inputs(remote.Geometry) != remote_inputs
    doc.undo()
    doc.recompute()
    verify()
    doc.redo()
    doc.recompute()
    verify()
    other.Placement = pose(3., 5., 8., 103.)
    doc.recompute()
    verify()
    original = (box.Placement, field.Placement)
    local.Placement = pose(1., -2., 3., 23.)
    doc.recompute()
    offset = top.Placement.multiply(inner.Placement).multiply(local.Placement)
    world(top, "Inner.NativeTrim.", offset)
    assert (box.Placement, field.Placement) == original
    assert native.trim_inputs(local.Geometry) == same
    path = os.path.join(folder, "nested.FCStd")
    doc.saveAs(path)
    App.closeDocument(doc.Name)
    doc = App.openDocument(path)
    doc.recompute()
    top, inner, other = doc.Top, doc.Inner, doc.Other
    local, remote = doc.NativeTrim, doc.Remote
    world(top, "Inner.NativeTrim.", offset)
    world(top, "Other.Remote.", top.Placement.multiply(inner.Placement))
    assert local.SolidValidated and remote.SolidValidated
    assert Implicit.nativeTrimStatus(local)["state"] == "restored"
    App.closeDocument(doc.Name)


def links():
    doc = App.newDocument()
    field, box = sources(doc)
    part = frame(doc, "Instances", pose(24., 13., -1., 18.))
    a = alias(doc, "FieldAlias", field, pose(4., -12., 1., 36.))
    b = alias(doc, "StockAlias", box, a.LinkPlacement)
    left = alias(doc, "FieldInstance", a, pose(5., 3., 2., 22.), part)
    right = alias(doc, "StockInstance", b, left.LinkPlacement, part)
    doc.recompute()
    doc.commitTransaction()
    assert resolve(left)[0] == field and resolve(right)[0] == box
    result = ImplicitTrim.create(left, right, build_solid=True)
    total = part.Placement.multiply(left.LinkPlacement).multiply(a.LinkPlacement)
    world(result, "", total)
    previous = native.trim_inputs(result.Geometry)
    part.Placement = pose(-2., 4., 9., 48.)
    doc.recompute()
    total = part.Placement.multiply(left.LinkPlacement).multiply(a.LinkPlacement)
    world(result, "", total)
    assert previous != native.trim_inputs(result.Geometry)
    result.Placement = pose(4., 1., 5., 23.)
    instance = alias(doc, "Output", result, pose(11., 0., 18., -45.))
    view = alias(doc, "Copy", instance, pose(-5., -4., -9., 75.), part)
    for include in (True, False):
        instance.LinkTransform = include
        doc.recompute()
        frame1 = instance.LinkPlacement.multiply(result.Placement) if include else instance.LinkPlacement
        frame2 = part.Placement.multiply(view.LinkPlacement).multiply(frame1)
        world(instance, "", frame1.multiply(total))
        world(part, "Copy.", frame2.multiply(total))
        placed_elements(result, part, "Copy.", frame2)
    for scale in ((1.5, 1.5, 1.5), (-1., 1., 1.), (1., 1.25, 1.)):
        instance.ScaleVector = scale
        doc.recompute()
        for name in ("", "Edge1", mapped(result, "Face1"), "Solid1"):
            try:
                assert instance.getSubObject(name) is None
            except (ValueError, NotImplementedError):
                pass
        assert result.SolidValidated
    instance.ScaleVector = (1.,)*3
    left.Scale = 1.05
    doc.recompute()
    assert result.SolidValidated
    for scale in ((-1., 1., 1.), (1., 1.25, 1.)):
        left.ScaleVector = scale
        doc.recompute()
        assert not result.isValid() and result.Geometry is None and not result.SolidCount
        assert not result.getSubObject("Face1")
    left.ScaleVector = (1.,)*3
    doc.recompute()
    assert result.SolidValidated
    right.ElementCount = 2
    doc.recompute()
    assert not result.isValid() and result.Geometry is None
    right.ElementCount = 0
    doc.recompute()
    assert result.SolidValidated
    right.LinkedObject = (box, ["Face1"])
    doc.recompute()
    assert not result.isValid() and result.Geometry is None
    right.LinkedObject = b
    doc.recompute()
    assert result.SolidValidated
    App.closeDocument(doc.Name)


def lattice():
    doc = App.newDocument()
    parent = frame(doc, "Outer", pose(95., 23., -78., 32.66))
    group = frame(doc, "Inner", pose(-4., 7., 22., -26.2), parent)
    field = doc.addObject("Implicit::Feature", "Gyroid")
    field.Function, field.Period, field.IsoValue = "Gyroid", 10., 0.
    field.DomainMin, field.DomainMax = (0.,)*3, (10.,)*3
    box = doc.addObject("Part::Box", "Cube")
    group.addObject(field)
    group.addObject(box)
    doc.recompute()
    doc.commitTransaction()
    result = ImplicitTrim.create(field, box, build_solid=True, container=group)
    assert (result.FaceCount, result.EdgeCount, result.VertexCount) == (13, 30, 19)
    frame1 = parent.Placement.multiply(group.Placement)
    placed_elements(result, parent, "Inner.NativeTrim.", frame1)
    original = native.trim_inputs(result.Geometry)
    group.Placement = pose(2., -18., 25., 77.3)
    doc.recompute()
    assert native.trim_inputs(result.Geometry) == original
    placed_elements(result, parent, "Inner.NativeTrim.", parent.Placement.multiply(group.Placement))
    App.closeDocument(doc.Name)


try:
    with tempfile.TemporaryDirectory() as work:
        nested(work)
    links()
    lattice()
    print("Native container and link checks passed", flush=True)
except BaseException:
    traceback.print_exc()
    raise

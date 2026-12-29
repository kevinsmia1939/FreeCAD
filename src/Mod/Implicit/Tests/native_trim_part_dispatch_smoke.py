# SPDX-License-Identifier: LGPL-2.1-or-later
"""Unsafe conventional Part paths cannot retain an earlier or partial shape."""
import math
import os
import traceback

import FreeCAD as App
import ImplicitOCCT as native
import ImplicitReference
import ImplicitTrim
import Part


def valid(obj, volume):
    assert obj.isValid() and not obj.Shape.isNull(), (obj.TypeId, obj.getStatusString())
    assert obj.Shape.isValid()
    if volume is None:
        assert len(obj.Shape.Edges) > 0
    else:
        assert math.isclose(obj.Shape.Volume, volume, rel_tol=1.e-7), (obj.TypeId, obj.Shape.Volume)


def conventional_result(doc, kind, expected, first, ordinary, unsupported):
    result = doc.addObject("Part::" + kind, "Conventional")

    def assign(tool):
        if kind == "Compound":
            result.Links = [first, tool]
        elif kind in ("MultiFuse", "MultiCommon"):
            result.Shapes = [first, tool]
        elif kind == "Extrusion":
            result.Base = tool
            result.DirMode = "Normal"
            result.LengthFwd = 2.
            result.Solid = True
        else:
            result.Base, result.Tool = first, tool
        doc.recompute()

    assign(ordinary)
    valid(result, expected)
    for obj in unsupported:
        assign(obj)
        assert not result.isValid() and result.Shape.isNull(), (kind, obj.Name, result.State)
        assert "conventional" in result.getStatusString(), (kind, obj.Name, result.getStatusString())
        assert Part.getShape(result, "").isNull()
        assign(ordinary)
        valid(result, expected)
    doc.removeObject(result.Name)


def main():
    doc = App.newDocument("PartConsumers")
    first = doc.addObject("Part::Box", "First")
    second = doc.addObject("Part::Box", "Second")
    second.Placement.Base = App.Vector(4., 0., 0.)
    plane = doc.addObject("Part::Feature", "Plane")
    plane.Shape = Part.makePlane(3., 4.)
    field = doc.addObject("Implicit::Feature", "Ball")
    field.Function, field.Radius = "Sphere", 1.3
    field.Center = (5., 5., 5.)
    field.DomainMin, field.DomainMax = (-1.,)*3, (11.,)*3
    doc.recompute()
    doc.commitTransaction()
    body = ImplicitTrim.create(field, first, "Cut", build_solid=True)
    assert body.SolidValidated
    root = doc.addObject("App::Part", "MixedPart")
    stock = doc.addObject("Part::Box", "Member")
    root.addObject(stock)
    member = doc.addObject("App::Link", "MemberLink")
    member.LinkedObject = body
    root.addObject(member)
    link = doc.addObject("App::Link", "Alias")
    link.LinkedObject = body
    doc.recompute()
    doc.commitTransaction()
    record = native.trim_inputs(body.Geometry)
    for kind, expected in (("Cut", 400.), ("Common", 600.), ("Fuse", 1400.), ("Section", None),
                           ("MultiFuse", 1400.), ("MultiCommon", 600.), ("Compound", 2000.),
                           ("Extrusion", 24.)):
        conventional_result(doc, kind, expected, first, plane if kind == "Extrusion" else second,
                            (body, root, link, field))
    assert record == native.trim_inputs(body.Geometry) and body.SolidValidated
    # A supported, conventional cap is eligible. Errors must propagate even
    # when the document skips execution of all its dependents.
    info = native.inspect_trim(body.Geometry)
    cap = next(i for i, n in enumerate(info["sources"], 1)
               if n and abs(native.trim_face(body.Geometry, i).CenterOfMass.z - 10.) < 1.e-7)
    reference = ImplicitReference.create(body, "Face%d" % cap)
    extrude = doc.addObject("Part::Extrusion", "Pad")
    extrude.Base = reference
    extrude.DirMode, extrude.LengthFwd, extrude.Solid = "Normal", 2., True
    block = doc.addObject("Part::Compound", "Compound")
    block.Links = [first, extrude]
    joined = doc.addObject("Part::MultiFuse", "Joined")
    joined.Shapes = [first, extrude]
    doc.recompute()
    doc.commitTransaction()
    for obj in (extrude, block, joined):
        valid(obj, 200. if obj == extrude else 1200.)
    body.MaximumCells = 2
    doc.recompute()
    assert not body.isValid() and not body.Geometry
    for obj in (reference, extrude, block, joined):
        assert not obj.isValid() and obj.Shape.isNull(), (obj.Name, obj.State)
    body.MaximumCells = 4000000
    doc.recompute()
    for obj in (extrude, block, joined):
        valid(obj, 200. if obj == extrude else 1200.)
    App.closeDocument(doc.Name)


try:
    main()
    print("Native conventional Part guard checks passed", flush=True)
except BaseException:
    traceback.print_exc()
    os._exit(1)

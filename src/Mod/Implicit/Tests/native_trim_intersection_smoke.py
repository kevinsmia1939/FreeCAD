# SPDX-License-Identifier: LGPL-2.1-or-later
"""Witnesses for analytical snap candidates on selected, bounded native faces."""
import math
import traceback

import FreeCAD as App
import Implicit
import ImplicitOCCT as native
import ImplicitTrim
import Part


def close(points, expected):
    assert len(points) == len(expected), (points, expected)
    for p, q in zip(points, expected):
        assert (App.Vector(*p) - App.Vector(*q)).Length < 1.e-6, (p, q)


def hits(face, a, b):
    return Implicit.intersectNative(face, tuple(a), tuple(b), .01)


def sphere():
    doc = App.newDocument()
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
    assert result.SolidValidated
    sources = native.inspect_trim(result.Geometry)["sources"]
    index = sources.index(0) + 1
    cap = next(i for i, n in enumerate(sources, 1)
               if n and abs(native.trim_face(result.Geometry, i).CenterOfMass.z - 2.) < 1.e-6)
    face = result.getSubObject("Face%d" % index)
    lid = result.getSubObject("Face%d" % cap)
    a, b = (-2., 0., 1.4), (2., 0., 1.4)
    expected = [(-1.3, 0., 1.4), (1.3, 0., 1.4)]
    close(hits(face, a, b), expected)
    close(hits(face, b, a), expected[::-1])
    close(hits(face, a, expected[0]), expected[:1])
    close(hits(face, (-1., 0., 1.4), (1., 0., 1.4)), [])
    close(hits(face, (-2., 1.3, 1.4), (2., 1.3, 1.4)), [])
    # The upper root of the sphere is outside the box. The lid has a hole.
    close(hits(face, (0., 0., 5.), (0., 0., -5.)), [(0., 0., .1)])
    close(hits(lid, (0., 0., 5.), (0., 0., -5.)), [])
    close(hits(lid, (1.7, 0., 3.), (1.7, 0., 1.)), [(1.7, 0., 2.)])
    close(hits(lid, (3., 0., 5.), (3., 0., -5.)), [])
    close(hits(lid, (1.7, 0., 2.), (1.7, 2., 2.)), [])

    for args in ((face, a, b, .11), (face, a, b, 0.), (face, a, b, math.nan),
                 (face, a, a), (face, a, (0., math.inf, 0.)),
                 (face, a, (1.e17, 0., 0.)), (result.Geometry, a, b),
                 (result.getSubObject("Edge1"), a, b), (box.Shape, a, b)):
        try:
            Implicit.intersectNative(*args)
        except (ValueError, TypeError):
            pass
        else:
            raise AssertionError(args)

    link = doc.addObject("App::Link", "Instance")
    link.LinkedObject = result
    pose = App.Placement(App.Vector(-9., 7., 8.), App.Rotation(20., -43., 37.))
    link.LinkPlacement = pose
    doc.recompute()
    name = "Face%d" % index
    path = ";" + result.Geometry.getElementName(name, 1) + "." + name
    selected = link.getSubObject(path)

    def apply(point):
        return tuple(pose.multVec(App.Vector(*point)))

    close(hits(selected, apply(a), apply(b)), list(map(apply, expected)))
    field.Radius = 1.36
    doc.recompute()
    # Existing owned handles keep their original coordinates. The same
    # semantic name, looked up again, follows the edited face.
    close(hits(face, a, b), expected)
    close(hits(result.getSubObject(path), a, b), [(-1.36, 0., 1.4), (1.36, 0., 1.4)])
    App.closeDocument(doc.Name)
    close(hits(face, a, b), expected)


def gyroid():
    doc = App.newDocument()
    result = ImplicitTrim.create_gyroid(doc)
    result.Operation, result.IsoValue = "Cut", 1.42
    result.BuildSolid = True
    doc.recompute()
    assert result.SolidValidated, result.BackendStatus
    sources = native.inspect_trim(result.Geometry)["sources"]
    faces = [result.getSubObject("Face%d" % i)
             for i, n in enumerate(sources, 1) if n == 0]
    assert len(faces) == 8
    for c in (1.25, 6.25):
        # For x=y=c, G-1.42 is cos(2*pi*(z-c)/10) - .92.
        half = math.acos(.92) * 5. / math.pi
        answers = [hits(f, (c, c, -2.), (c, c, 12.)) for f in faces]
        found = [points for points in answers if points]
        assert len(found) == 1, answers
        close(found[0], [(c, c, c - half), (c, c, c + half)])
    App.closeDocument(doc.Name)


try:
    sphere()
    gyroid()
    print("Native finite intersection checks passed", flush=True)
except BaseException:
    traceback.print_exc()
    raise

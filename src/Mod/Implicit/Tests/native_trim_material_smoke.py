# SPDX-License-Identifier: LGPL-2.1-or-later
"""Native material composition, classifier and live document checks on the matched FreeCADCmd."""
from itertools import product
from math import cos, hypot, pi, sin, tau
import os
import tempfile
import traceback

import FreeCAD as App
import Implicit
from ImplicitConsumers import select
import ImplicitMaterial as material
import ImplicitOCCT as native
from ImplicitTrim import create_gyroid, signature
import Part


def refused(doc, action, reason):
    before = len(doc.Objects), doc.UndoCount
    try:
        action()
    except (ValueError, RuntimeError, TypeError) as error:
        assert reason in str(error), (reason, error)
    else:
        raise AssertionError(reason)
    assert (len(doc.Objects), doc.UndoCount) == before and not App.getActiveTransaction()


def frozen(obj):
    return native._carrier_record(native._freeze_carrier(obj.Shape))


def check(obj, target=None):
    assert obj.isValid() and obj.SolidValidated, (obj.Name, obj.State, obj.BackendStatus)
    assert "Shape" not in obj.PropertiesList and Part.getShape(obj, "").isNull()
    assert obj.getSubObject("Solid1") and obj.getSubObject("Face1") and obj.getSubObject("Edge1")
    info = native.inspect_trim(obj.Geometry)
    assert 0. < info["carrier_allowance"] < obj.SurfaceErrorBound.Value <= .1
    assert 0. < obj.CurveErrorBound.Value <= .1
    choice = select(obj)
    assert choice.kind == "material"
    lo, hi = choice.volume_interval()
    assert (lo, hi) == (obj.VolumeLower.Value, obj.VolumeUpper.Value)
    if target is not None:
        assert 0. < lo <= target <= hi, (obj.Name, target, lo, hi)
    return choice


def sample(results, level):
    # Test the Boolean truth tables against the equation and ideal carriers.
    # Stay away from both the implicit surface and the stock boundaries.
    choices = [select(obj) for obj in results]
    inside = [0] * len(results)
    count = 0
    for x, y, z in product((.35, 2.45, 4.35, 5.38, 6.73, 8.19, 9.84), repeat=3):
        a, b, c = (i*tau/10. for i in (x, y, z))
        value = sin(a)*cos(b) + sin(b)*cos(c) + sin(c)*cos(a) - level
        r = hypot(x - 5., y - 5.)
        if abs(value) < .02 or min(abs(r-1.), abs(r-3.)) < .02:
            continue
        negative = value < 0.
        expected = (negative and x < 6., negative and x > 4., negative,
                    negative and x < 4., negative and 4. < x < 6., negative and r < 3.,
                    not negative and r < 3., negative and r > 1., negative and 1. < r < 3.)
        for i, (choice, keep) in enumerate(zip(choices, expected, strict=True)):
            hit = choice.classify((x, y, z), .001)
            assert hit["state"] == ("inside" if keep else "outside"), (i, x, y, z, value, hit)
            assert bool(hit["region"]) == keep
            inside[i] += keep
            count += 1
    assert count > 2600 and min(inside) > 10, (count, inside)
    return count


def verify(folder):
    doc = App.newDocument("MaterialOperations")
    doc.UndoMode = 1
    source = create_gyroid(doc, build_solid=True)
    left = doc.addObject("Part::Box", "Left")
    left.Length = 6.
    right = doc.addObject("Part::Box", "Right")
    right.Length = 6.
    right.Placement.Base = App.Vector(4., 0., 0.)
    bit = doc.addObject("Part::Cylinder", "Bore")
    bit.Radius, bit.Height = 1., 12.
    bit.Placement.Base = App.Vector(5., 5., -1.)
    cylinder = doc.addObject("Part::Cylinder", "Cylinder")
    cylinder.Radius, cylinder.Height = 3., 10.
    cylinder.Placement.Base = App.Vector(5., 5., 0.)
    split = doc.addObject("Part::Box", "Splitter")
    split.Length = 2.
    split.Placement.Base = App.Vector(4., 0., 0.)
    doc.recompute()
    doc.commitTransaction()
    original = native.trim_inputs(source.Geometry)
    supports = (left, right, cylinder, bit)
    records = [frozen(obj) for obj in supports]
    a = material.create(source, left)
    b = material.create(right, source)
    union = material.create(a, b, "Fuse")
    difference = material.create(a, b, "Cut")
    common = material.create(a, b)
    core = material.create(source, cylinder)
    complement = material.create(cylinder, source, "Cut")
    drilled = material.create(source, bit, "Cut")
    pipe = material.create(core, bit, "Cut")
    assert a.Base == source and a.Tool == left and union.Base == a and union.Tool == b
    assert pipe.Base == core and pipe.Tool == bit and pipe.Operation == "Cut"
    # The x-slabs have full y,z periods. (x,5-y,z+5) modulo 10
    # exchanges the two signs there. Central inversion does so in the bores.
    results = (a, b, union, difference, common, core, complement, drilled, pipe)
    targets = (300., 300., 500., 200., 100., 45.*pi, 45.*pi, 500.-5.*pi, 40.*pi)
    for result, target in zip(results, targets, strict=True):
        check(result, target)
    reserve = [native.inspect_trim(o.Geometry)["carrier_allowance"] for o in results]
    assert reserve[2] > reserve[0] + reserve[1] and reserve[-1] > reserve[5]
    assert native.trim_inputs(source.Geometry) == original
    assert records == [frozen(obj) for obj in supports]
    count = sample(results, 0.)
    print("Analytical material classification checks", count, flush=True)

    # At (6.25, 5, 2.5) the phase is (5π/4, π, π/2) and the gyroid
    # gradient is parallel to the radial normal. Fail both the direct
    # and nested Cut without exposing material from the previous radius.
    bit.Radius = 1.25
    doc.recompute()
    for obj in (drilled, pipe):
        assert not obj.isValid() and not obj.Geometry and not obj.getSubObject("Face1")
        assert "nontransverse_contact" in obj.BackendStatus and not obj.VolumeUpper.Value
    assert core.SolidValidated and source.SolidValidated
    bit.Radius = 1.
    doc.recompute()
    doc.commitTransaction()
    check(drilled, 500. - 5.*pi)
    check(pipe, 40.*pi)
    refused(doc, lambda: material.create(right, a, "Cut"), "contained")
    refused(doc, lambda: material.create(bit, source, "Cut"), "contained")
    refused(doc, lambda: material.create(source, bit, "Fuse"), "two solids")
    refused(doc, lambda: material.create(core, complement), "material side")
    refused(doc, lambda: material.create(source, split, "Cut"), "one carrier")
    refused(doc, lambda: material.create(source, left, prepared=b.Geometry), "no longer matches")
    refused(doc, lambda: material.create(left, right), "qualified")
    refused(doc, lambda: material.create(source, left, tolerance=.11), "tolerance")
    refused(doc, lambda: material.create(source, source), "distinct")
    moved = doc.addObject("App::Link", "Moved")
    moved.LinkedObject = source
    moved.LinkPlacement = App.Placement(App.Vector(1., 0., 0.), App.Rotation())
    doc.recompute()
    doc.commitTransaction()
    refused(doc, lambda: material.create(source, moved, "Fuse"), "placed equation")
    moved.Scale = 2.
    doc.recompute()
    doc.commitTransaction()
    refused(doc, lambda: material.create(moved, left), "rigid")
    moved.Scale = 1.
    doc.recompute()
    doc.commitTransaction()

    names = [obj.Name for obj in results]
    before = [native.trim_inputs(obj.Geometry) for obj in results]
    source.IsoValue = .23
    doc.recompute()
    for obj, record in zip(results, before, strict=True):
        check(obj)
        assert native.trim_inputs(obj.Geometry) != record
    assert union.VolumeLower.Value > 500. and complement.VolumeUpper.Value < 45.*pi
    count += sample(results, .23)
    after = [native.trim_inputs(obj.Geometry) for obj in results]
    source.BuildSolid = False
    doc.recompute()
    assert source.isValid() and source.Geometry and not source.SolidValidated
    for obj in results:
        assert obj.Geometry is None and not obj.SolidValidated and not obj.getSubObject("Solid1")
    source.BuildSolid = True
    doc.recompute()
    for obj in results:
        check(obj)
    assert [native.trim_inputs(obj.Geometry) for obj in results] == after
    path = os.path.join(folder, "material.FCStd")
    doc.saveAs(path)
    App.closeDocument(doc.Name)
    doc = App.openDocument(path)
    doc.recompute()
    results = [doc.getObject(name) for name in names]
    for index, (obj, record) in enumerate(zip(results, after, strict=True)):
        check(obj)
        live = native.trim_inputs(obj.Geometry)
        # Part restores cylindrical p-curves through its own writer. Even
        # exact results can have a different frozen Part support record.
        assert live == signature(obj.Proxy._capture(obj))
        assert live[:1] + live[2:] == record[:1] + record[2:]
        if index < 5:
            assert live == record
        status = Implicit.nativeTrimStatus(obj)
        assert status["state"] == "restored" and status["verified"], (index, status)
    count += sample(results, .23)
    doc.GyroidBoundary.IsoValue = 0.
    doc.recompute()
    for obj, target in zip(results, targets, strict=True):
        check(obj, target)
    assert [native.trim_inputs(obj.Geometry) for obj in results[:5]] == before[:5]
    count += sample(results, 0.)
    print("Material classifier comparisons", count, "max error (mm)",
          max(o.SurfaceErrorBound.Value for o in results), flush=True)
    App.closeDocument(doc.Name)


try:
    with tempfile.TemporaryDirectory() as work:
        verify(work)
except BaseException:
    traceback.print_exc()
    os._exit(1)
print("Native material composition checks passed", flush=True)

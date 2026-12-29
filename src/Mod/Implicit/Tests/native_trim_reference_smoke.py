# SPDX-License-Identifier: LGPL-2.1-or-later
"""Test identity using FreeCAD's real mapped references and changing operands."""
import os
import tempfile
import traceback
import zipfile

import FreeCAD as App
import Implicit
import ImplicitOCCT as native
import ImplicitTrim
import Part


def elements(obj):
    graph = obj.Geometry
    mapped = {}
    for kind in graph.getElementTypes():
        for i in range(1, graph.countSubElements(kind)+1):
            name = kind + str(i)
            key = graph.getElementName(name, 1)
            assert key.startswith("ImplicitTrimV1_") and key not in mapped
            ref = ";" + key + "." + name
            assert graph.getElementName(ref) == name
            picked = obj.getSubObject(ref)
            assert picked and picked.getElementName("Element1", 1) == key
            assert obj.getSubObject(ref, retType=1) == obj
            mapped[key] = name
    return mapped


def attachment(obj, names):
    link = obj.Document.addObject("App::FeaturePython", "Attachment")
    link.addProperty("App::PropertyLinkSub", "Target")
    link.addProperty("App::PropertyLinkSubList", "Targets")
    link.Target = (obj, ["Edge4"])
    link.Targets = [(obj, list(names.values()))]
    obj.Document.recompute()
    obj.Document.commitTransaction()
    return link


def check(obj, link, saved):
    current = elements(obj)
    assert current.keys() == saved.keys()
    expected = [current[key] for key in saved]
    index = list(saved.values()).index("Edge4")
    assert link.Target[0] == obj and list(link.Target[1]) == [expected[index]], link.Target
    assert [n for o, group in link.Targets for n in group if o == obj] == expected
    for key, old in saved.items():
        name = current[key]
        ref = ";" + key + "." + old
        # The numeric suffix may be stale. The indexed subobject must agree
        # with the semantic object, even for the new index of an old edge.
        assert obj.Geometry.getElementName(ref) == name
        assert obj.getSubObject(name).getElementName("Element1", 1) == key
        assert obj.getSubObject(ref).getElementName("Element1", 1) == key
    return current


def missing(obj, link, saved):
    assert obj.Geometry is not None
    assert obj.getSubObject(link.Target[1][0]) is None
    for target, group in link.Targets:
        assert all(target.getSubObject(n) is None for n in group)
    for key, name in saved.items():
        ref = ";" + key + "." + name
        assert not obj.Geometry.getElementName(ref)
        assert obj.getSubObject(ref) is None


def reordering(folder):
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
    obj = ImplicitTrim.create(field, box, "Cut", build_solid=True)
    name = obj.Name
    saved = elements(obj)
    link = attachment(obj, saved)
    field.Radius = 1.36
    doc.recompute()
    check(obj, link, saved)
    before = obj.getSubObject("Edge4")
    original = obj.Geometry
    key = original.getElementName("Edge4", 1)
    for bad in (".Face4", ".Edge0", ".Edge-1", ".Edge5.fake"):
        assert not obj.getSubObject(";" + key + bad)
    assert not obj.getSubObject(";ImplicitTrimV1_unknown.Edge4")
    # Change the OCCT source order without moving any geometry.
    doc.openTransaction("Reorder conventional source faces")
    box.Shape = Part.makeSolid(Part.makeShell(raw.Faces[::-1]))
    doc.recompute()
    doc.commitTransaction()
    renumbered = check(obj, link, saved)
    assert renumbered[key] != saved[key]
    updated = obj.getSubObject(link.Target[1][0])
    assert (updated.BoundBox.Center - before.BoundBox.Center).Length < 1.e-7
    assert (obj.getSubObject("Edge4").BoundBox.Center - before.BoundBox.Center).Length > 1.
    doc.undo()
    doc.recompute()
    assert check(obj, link, saved) == saved
    doc.redo()
    doc.recompute()
    assert check(obj, link, saved) == renumbered
    path = os.path.join(folder, "references.FCStd")
    doc.saveAs(path)
    with zipfile.ZipFile(path) as archive:
        assert key.encode() in archive.read("Document.xml")
    App.closeDocument(doc.Name)
    assert original.getElementName("Edge4", 1) == key and before.getLines(.1)[1]
    doc = App.openDocument(path)
    obj, link = doc.getObject(name), doc.Attachment
    doc.recompute()
    check(obj, link, saved)
    # Opposite signs must never silently retarget to surviving indices.
    obj.Operation = "Common"
    doc.recompute()
    missing(obj, link, saved)
    path = os.path.join(folder, "missing.FCStd")
    doc.saveAs(path)
    App.closeDocument(doc.Name)
    doc = App.openDocument(path)
    obj, link = doc.getObject(name), doc.Attachment
    doc.recompute()
    missing(obj, link, saved)
    obj.Operation = "Cut"
    doc.recompute()
    check(obj, link, saved)
    obj.MaximumCells = 2
    doc.recompute()
    assert not obj.isValid() and not obj.Geometry and not obj.getSubObject(link.Target[1][0])
    obj.MaximumCells = 4000000
    doc.recompute()
    check(obj, link, saved)
    other = App.newDocument()
    copied = other.copyObject(link, True)
    other.recompute()
    assert copied.Target[0].Document == other
    check(copied.Target[0], copied, saved)
    App.closeDocument(other.Name)
    App.closeDocument(doc.Name)


def gyroid():
    doc = App.newDocument()
    obj = ImplicitTrim.create_gyroid(doc, build_solid=True)
    default = elements(obj)
    assert sum(name.startswith("ContactVertex") for name in default.values()) == 2
    obj.Operation = "Cut"
    obj.IsoValue = 1.42
    doc.recompute()
    islands = elements(obj)
    assert len(islands) == 24 and not set(islands).intersection(default)
    centers = {key: obj.getSubObject(name).BoundBox.Center for key, name in islands.items()}
    obj.IsoValue = 1.43
    doc.recompute()
    current = elements(obj)
    assert current.keys() == islands.keys()
    for key, name in current.items():
        center = obj.getSubObject(name).BoundBox.Center
        assert (center - centers[key]).Length < .1
        if name.startswith("Solid"):
            assert Implicit.classifyNative(obj.getSubObject(name), center, .001)["state"] == "inside"
    obj.IsoValue = .23
    doc.recompute()
    connected = elements(obj)
    assert not set(islands).intersection(connected)
    obj.IsoValue = .24
    doc.recompute()
    assert elements(obj).keys() == connected.keys()
    # Pure object placement and the optional solid check cannot rename the
    # shared boundary, even though its representation has changed.
    obj.Placement = App.Placement(App.Vector(10., -4., 22.), App.Rotation(20., 32., -15.))
    obj.BuildSolid = False
    doc.recompute()
    assert not native.inspect_trim(obj.Geometry)["material_validated"]
    assert elements(obj).keys() == {k for k, n in connected.items()
                                    if not n.startswith(("Solid", "Shell"))}
    App.closeDocument(doc.Name)


try:
    with tempfile.TemporaryDirectory() as work:
        reordering(work)
    gyroid()
    print("Native semantic reference checks passed", flush=True)
except BaseException:
    traceback.print_exc()
    raise

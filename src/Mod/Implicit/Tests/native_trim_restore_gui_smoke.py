# SPDX-License-Identifier: LGPL-2.1-or-later
"""A persisted Part output cannot outlive an unavailable native input."""
import math
import os
from pathlib import Path
import tempfile
import traceback
import xml.etree.ElementTree as ET
import zipfile

import FreeCAD as App
import FreeCADGui as Gui
import Implicit
from ImplicitConsumers import select
import ImplicitMaterial
import ImplicitOCCT as native
import ImplicitReference
import ImplicitTrim
from ImplicitTrimGui import scheduler
import MeasureGui  # noqa: F401  Load the annotation view providers.
import Part  # noqa: F401

from native_trim_gui_tools import ready, wait


def build(path):
    doc = App.newDocument()
    source = ImplicitTrim.create_gyroid(doc, build_solid=True)
    ready(source)
    group = doc.addObject("App::Part", "Cell")
    instance = doc.addObject("App::Link", "Instance")
    instance.LinkedObject = source
    group.addObject(instance)
    group.Placement = App.Placement(App.Vector(18., 0., 0.), App.Rotation(20., 0., 0.))
    stock = doc.addObject("Part::Cylinder", "Stock")
    stock.Radius, stock.Height = 3., 10.
    stock.Placement.Base = App.Vector(5., 5., 0.)
    doc.recompute()
    doc.commitTransaction()
    ImplicitMaterial.create(source, stock, name="Core")
    cap = next(i for i, origin in enumerate(native.inspect_trim(source.Geometry)["sources"], 1)
               if origin and abs(native.trim_face(source.Geometry, i).CenterOfMass.z - 10.) < 1.e-7)
    reference = ImplicitReference.create(group, "Instance.Face%d" % cap)
    extension = doc.addObject("Part::Extrusion", "Extension")
    extension.Base, extension.DirMode = reference, "Normal"
    extension.LengthFwd, extension.Solid = 2., True
    block = doc.addObject("Part::Compound", "Block")
    block.Links = [extension, stock]
    measure = doc.addObject("Measure::MeasureLength", "Length")
    measure.Elements = [(group, [select(group, "Instance.Edge1").path])]
    doc.recompute()
    doc.commitTransaction()
    expected = values(doc)
    doc.saveAs(str(path))
    App.closeDocument(doc.Name)
    return expected


def values(doc):
    ready(doc.GyroidBoundary, doc.Core)
    assert all(o.isValid() for o in doc.Objects), [(o.Name, o.State) for o in doc.Objects]
    assert doc.Length.ViewObject.isVisible()
    assert doc.NativeReference.Shape.isValid() and doc.Extension.Shape.isValid()
    assert len(doc.Block.Shape.Solids) == 2 and doc.Core.SolidValidated
    return doc.Length.Length.Value, doc.Extension.Shape.Volume, doc.Block.Shape.Volume


def unavailable(doc):
    for obj in (doc.NativeReference, doc.Extension, doc.Block):
        assert not obj.isValid() and obj.Shape.isNull(), (obj.Name, obj.State)
    assert not doc.Length.isValid(), doc.Length.State
    assert not doc.Length.ViewObject.isVisible(), (doc.Length.State, doc.Length.Visibility)
    source = doc.getObject("GyroidBoundary")
    assert (source is None or not source.Geometry) and not doc.Core.Geometry
    assert not doc.Core.SolidValidated and not doc.Core.getSubObject("Face1")
    assert doc.Stock.isValid() and doc.Stock.Shape.isValid()


def check(doc, expected):
    for a, b in zip(values(doc), expected, strict=True):
        assert a > 0. and math.isclose(a, b, rel_tol=1.e-7), (a, b)


def run(folder):
    ordinary = folder / "Model.FCStd"
    damaged = folder / "Damaged.FCStd"
    recovered = folder / "Repaired.FCStd"
    expected = build(ordinary)
    # Keep the dependent native graph and the saved conventional outputs.
    # Only the topology of their source has lost data.
    with zipfile.ZipFile(ordinary) as original, zipfile.ZipFile(
            damaged, "w", zipfile.ZIP_DEFLATED) as changed:
        root = ET.fromstring(original.read("Document.xml"))
        record = root.find("./ObjectData/Object[@name='GyroidBoundary']/Properties/"
                           "Property[@name='Geometry']/NativeTrim").get("file")
        assert original.read(record).startswith(b"OCCT_IMPLICIT_TRIM 1\n")
        for name in original.namelist():
            content = original.read(name)
            changed.writestr(name, content[:-1] if name == record else content)
    doc = App.openDocument(str(damaged))
    source = doc.GyroidBoundary
    assert Implicit.nativeTrimStatus(source)["state"] == "damaged"
    # Check before pumping GUI events or asking the document to recompute.
    unavailable(doc)
    wait(lambda: not source.isValid() and not scheduler().requests, lambda: source.BackendStatus)
    unavailable(doc)
    assert "damaged" in source.BackendStatus.lower()
    ImplicitTrim.repair(source)
    check(doc, expected)
    assert Implicit.nativeTrimStatus(doc.Core)["state"] == "restored"
    doc.saveAs(str(recovered))
    App.closeDocument(doc.Name)
    doc = App.openDocument(str(recovered))
    # Saved conventional copies are withheld on a healthy restore too.
    unavailable(doc)
    check(doc, expected)
    for obj in (doc.GyroidBoundary, doc.Core):
        assert Implicit.nativeTrimStatus(obj)["state"] == "restored"

    # A broken App::Link can no longer identify its former producer.
    # Consumers that FreeCAD skips after that failure must still withdraw
    # their output, including the saved extrusion and measured annotation.
    doc.UndoMode = 1
    doc.openTransaction("Remove linked source")
    doc.removeObject(doc.GyroidBoundary.Name)
    doc.recompute()
    doc.commitTransaction()
    unavailable(doc)
    doc.undo()
    doc.recompute()
    check(doc, expected)
    doc.redo()
    doc.recompute()
    unavailable(doc)
    doc.undo()
    doc.recompute()
    check(doc, expected)
    App.closeDocument(doc.Name)
    assert not scheduler().requests


try:
    Gui.activateWorkbench("ImplicitModelingWorkbench")
    with tempfile.TemporaryDirectory() as work:
        run(Path(work))
    print("Native restore and downstream repair checks passed", flush=True)
except BaseException:
    traceback.print_exc()
    os._exit(1)
finally:
    Gui.getMainWindow().close()

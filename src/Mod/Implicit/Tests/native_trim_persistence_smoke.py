# SPDX-License-Identifier: LGPL-2.1-or-later
"""Run with the matched FreeCADCmd. Test real FCStd, content and transaction paths."""
import base64
import io
import os
import tempfile
import traceback
import xml.etree.ElementTree as ET
import zipfile

import FreeCAD as App
import Implicit
import ImplicitOCCT as native
import ImplicitTrim
import Part  # noqa: F401  Register the carrier type.


def unpack(source):
    with zipfile.ZipFile(source) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def pack(files, target=None):
    stream = target or io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, value in files.items():
            archive.writestr(name, value)
    if not target:
        return stream.getvalue()


def state(obj, expected):
    info = Implicit.nativeTrimStatus(obj)
    assert info["schema"] == 2 and info["state"] == expected, (obj.State, obj.BackendStatus, info)
    if expected in ("pending", "empty", "damaged"):
        assert not info["verified"] and obj.Geometry is None
        assert not obj.SolidValidated and not obj.FaceCount and not obj.DisplayTriangles
        assert not obj.getSubObject("Face1") and not obj.getSubObject("Solid1")
    else:
        assert info["verified"] and obj.isValid()
        assert obj.Geometry.countSubElements("Face") == obj.FaceCount == info["faces"]
        assert obj.Geometry.countSubElements("Solid") == obj.SolidCount == info["solids"]
        assert 0. < obj.SurfaceErrorBound.Value <= .1
        assert info["representation"] == ("material" if obj.BuildSolid else "boundary")
    return info


def new_pair():
    doc = App.newDocument()
    doc.UndoMode = 1
    field = doc.addObject("Implicit::Feature", "Field")
    field.Function, field.Radius = "Sphere", 1.
    field.DomainMin, field.DomainMax = (-4.,)*3, (4.,)*3
    box = doc.addObject("Part::Box", "Stock")
    box.Length = box.Width = box.Height = 4.
    box.Placement = App.Placement(App.Vector(-2., -2., -2.), App.Rotation())
    doc.recompute()
    doc.commitTransaction()
    result = ImplicitTrim.create(field, box, "Cut", build_solid=True)
    state(result, "built")
    assert result.SolidCount == 1 and result.ShellCount == 2
    return doc, result


def content():
    doc, result = new_pair()
    kept = result.Geometry
    original = native.trim_inputs(kept)
    data = bytes(result.dumpPropertyContent("Geometry"))
    files = unpack(io.BytesIO(data))
    key = ET.fromstring(files["Persistence.xml"]).find("NativeTrim").get("file")
    binary = files[key]
    assert binary.startswith(b"OCCT_IMPLICIT_TRIM 1\n")
    for damaged in (binary[:-1], binary + b"x", binary[1:], b""):
        try:
            result.restorePropertyContent("Geometry", pack({**files, key: damaged}))
        except OSError:
            pass
        else:
            raise AssertionError("Corruption accepted")
        state(result, "built")
        assert native.trim_inputs(result.Geometry) == original
    # The inline representation is used by force-XML writers.
    xml = (b'<Content>\n<NativeTrim schema="2" inline="1">\n' +
           base64.encodebytes(binary) + b'</NativeTrim>\n</Content>')
    result.restorePropertyContent("Geometry", pack({"Persistence.xml": xml}))
    pending = state(result, "pending")
    assert pending["solids"] == 1 and pending["shells"] == 2
    doc.recompute()
    state(result, "restored")
    # Reading an older record after an edit must never reactivate that material.
    result.Field.Radius = 1.4
    doc.recompute()
    state(result, "built")
    result.restorePropertyContent("Geometry", data)
    state(result, "pending")
    doc.recompute()
    state(result, "rebuilt")
    pt = (1.2, 0., 0.)
    assert native.classify_trim(kept, pt, .001) == "inside"
    assert native.classify_trim(result.Geometry, pt, .001) == "outside"
    doc.openTransaction("Restore native property")
    result.Field.Radius = 1.
    result.restorePropertyContent("Geometry", data)
    doc.recompute()
    state(result, "restored")
    doc.commitTransaction()
    doc.undo()
    doc.recompute()
    assert native.classify_trim(result.Geometry, pt, .001) == "outside"
    doc.redo()
    doc.recompute()
    assert native.classify_trim(result.Geometry, pt, .001) == "inside"
    copy = doc.copyObject(result, False)
    doc.recompute()
    assert copy.Geometry and native.trim_inputs(copy.Geometry) == original
    assert native.trim_inputs(kept) == original
    App.closeDocument(doc.Name)
    assert Implicit.classifyNative(kept, pt, .001)["state"] == "inside"


def document(folder):
    doc, obj = new_pair()
    name = obj.Name
    file = os.path.join(folder, "material.FCStd")
    doc.saveAs(file)
    App.closeDocument(doc.Name)
    files = unpack(file)
    root = ET.fromstring(files["Document.xml"])
    props = root.find(f"./ObjectData/Object[@name='{name}']/Properties")
    geometry = props.find("./Property[@name='Geometry']")
    key = geometry.find("NativeTrim").get("file")
    assert key.endswith(".nativetrim") and files[key].startswith(b"OCCT_IMPLICIT_TRIM 1\n")
    assert all(t not in files[key] for t in (b"Triangulation", b"Preview", b"Validated"))
    # Simulate the Stage 2 transient declaration with no solid recipe yet.
    old = files.copy()
    del old[key]
    props.remove(geometry)
    attrs = dict(name="Geometry", type="Implicit::PropertyNativeTrimGeometry", status="167772165")
    props.insert(0, ET.Element("_Property", attrs))
    for prop in list(props):
        if prop.get("group") in ("Solid result", "Native solid"):
            props.remove(prop)
    props.set("Count", str(len(props.findall("Property"))))
    props.set("TransientCount", str(len(props.findall("_Property"))))
    old["Document.xml"] = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    legacy = os.path.join(folder, "legacy.FCStd")
    pack(old, legacy)
    doc = App.openDocument(legacy)
    obj = doc.getObject(name)
    state(obj, "empty")
    assert not obj.BuildSolid
    doc.recompute()
    state(obj, "built")
    assert obj.FaceCount and not obj.SolidCount
    migrated = os.path.join(folder, "migrated.FCStd")
    doc.saveAs(migrated)
    App.closeDocument(doc.Name)
    doc = App.openDocument(migrated)
    obj = doc.getObject(name)
    assert state(obj, "pending")["representation"] == "boundary"
    doc.recompute()
    state(obj, "restored")
    App.closeDocument(doc.Name)

    for mode in ("missing", "corrupt", "unsupported"):
        damaged = files.copy()
        if mode == "missing":
            del damaged[key]
        elif mode == "unsupported":
            damaged["Document.xml"] = files["Document.xml"].replace(
                b'<NativeTrim schema="2"', b'<NativeTrim schema="23"')
        else:
            damaged[key] = damaged[key][:-3]
        path = os.path.join(folder, mode + ".FCStd")
        pack(damaged, path)
        doc = App.openDocument(path)
        obj = doc.getObject(name)
        state(obj, "damaged")
        doc.recompute()
        state(obj, "damaged")
        assert not obj.isValid() and "damaged" in obj.BackendStatus.lower()
        ImplicitTrim.repair(obj)
        state(obj, "built")
        assert obj.SolidValidated and obj.ShellCount == 2
        App.closeDocument(doc.Name)


try:
    content()
    with tempfile.TemporaryDirectory() as work:
        document(work)
    print("Native trim persistence checks passed", flush=True)
except BaseException:
    traceback.print_exc()
    raise

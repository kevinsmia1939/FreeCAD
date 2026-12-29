# SPDX-License-Identifier: LGPL-2.1-or-later
"""Real viewport hover, click and selection feedback on checked trim topology."""
import os
import traceback

import FreeCAD as App
import FreeCADGui as Gui
import Implicit
import ImplicitOCCT as native
import ImplicitTrim
import Part
from PySide import QtCore, QtGui, QtWidgets

from ImplicitConsumers import select
from native_trim_gui_tools import ready


def events(ms=70):
    loop = QtCore.QEventLoop()
    QtCore.QTimer.singleShot(ms, loop.quit)
    loop.exec()
    Gui.updateGui()


def frame(view):
    events()
    view.redraw()
    image = view.getViewer().grabFramebuffer().convertToFormat(QtGui.QImage.Format_RGB32)
    assert (image.width(), image.height()) == view.getSize()
    return bytes(image.constBits())


def changed(before, after):
    assert len(before) == len(after) and before
    return [i for i, (a, b) in enumerate(zip(memoryview(before).cast("I"),
                                             memoryview(after).cast("I"))) if a != b]


def mouse(view, xy, click=False):
    # Exercise the actual selection policy. A raw Coin pick can list an
    # incident edge before the vertex at the same position.
    viewport = view.graphicsView().viewport()
    pos = QtCore.QPoint(xy[0], view.getSize()[1] - xy[1] - 1)
    left, none = QtCore.Qt.LeftButton, QtCore.Qt.NoButton
    sequence = ((QtCore.QEvent.MouseButtonPress, left, left),
                (QtCore.QEvent.MouseButtonRelease, left, none)) if click else (
                    (QtCore.QEvent.MouseMove, none, none),)
    for event_type, button, buttons in sequence:
        event = QtGui.QMouseEvent(event_type, pos, viewport.mapToGlobal(pos),
                                  button, buttons, QtCore.Qt.NoModifier)
        QtWidgets.QApplication.instance().sendEvent(viewport, event)
        events(25)


def setup(doc):
    view = Gui.getDocument(doc.Name).activeView()
    view.graphicsView().setFocus()
    view.getViewer().setEnabledNaviCube(False)
    view.viewAxonometric()
    view.fitAll()
    events(350)
    mouse(view, (25, 25))
    Gui.Selection.clearSelection()
    Gui.Selection.clearPreselection()
    return view


def targets(view, obj, shift=App.Vector()):
    mesh = obj.ViewObject.Proxy._mesh
    info = native.inspect_trim(obj.Geometry)

    def screen(point):
        return tuple(map(round, view.getPointOnScreen(point + shift)))

    def projected(index):
        return screen(App.Vector(*mesh["origin"]) + App.Vector(*mesh["points"][index]))

    # Two interior points in an axonometric view of the 10 mm cell.
    x, y = screen(App.Vector(5, 5, 5))
    span = screen(App.Vector(10, 10, 5))[0] - x
    for field, dx, dy in ((False, .55, .15), (True, -.7, .4)):
        xy = x + round(dx * span), y + round(dy * span)
        name = view.getObjectInfo(xy)["Component"]
        assert name.startswith("Face") and (info["sources"][int(name[4:])-1] == 0) == field, name
        yield name, xy
    for i, chain in enumerate(mesh["edges"], 1):
        if info["chart_edges"][i-1]:
            continue
        xy = projected(chain[len(chain)//2])
        name = "Edge%d" % i
        if (view.getObjectInfo(xy) or {}).get("Component") == name:
            yield name, xy
            break
    else:
        raise AssertionError("Missing physical edge")
    # The front corner projects onto another vertex on the far side.
    axis = view.getCameraOrientation().multVec(App.Vector(0, 0, 1))
    i, index = max(enumerate(mesh["vertices"], 1),
                   key=lambda row: axis.dot(App.Vector(*mesh["points"][row[1]])))
    xy = projected(index)
    name = "Vertex%d" % i
    assert name in [hit["Component"] for hit in view.getObjectsInfo(xy)], (name, xy)
    yield name, xy


def check_pixels(view, base, name, xy, half=0):
    width, height = view.getSize()
    delta = changed(base, frame(view))
    assert delta, ("No visual feedback", name, xy)
    if half:
        assert all((i % width - width // 2) * half > 0 for i in delta), (name, half)
    dist = [max(abs(i % width - xy[0]), abs(height - 1 - i // width - xy[1])) for i in delta]
    assert min(dist) <= 3, (name, xy, min(dist))
    if "Vertex" in name:
        assert max(dist) <= 6, (name, max(dist))
    elif "Edge" in name:
        assert 12 < len(delta) < 6 * width, (name, len(delta))
    else:
        assert len(delta) > 400, (name, len(delta))
    return len(delta)


def exercise(view, obj, name, xy, base, half=0, hide=None):
    mouse(view, xy)
    hover = check_pixels(view, base, name, xy, half)
    pre = Gui.Selection.getPreselection()
    assert tuple(pre.SubElementNames) == (name,), (name, pre.SubElementNames)
    if hide:
        # A layer change under a stationary mouse must retire the hover too.
        setattr(obj.ViewObject, hide, False)
        assert not Gui.Selection.getPreselection().ObjectName
        setattr(obj.ViewObject, hide, True)
        assert not changed(base, frame(view)), ("Stale preselection", name)
        mouse(view, (25, 25))
        mouse(view, xy)
    mouse(view, xy, click=True)
    mouse(view, (25, 25))
    count = check_pixels(view, base, name, xy, half)
    item, = Gui.Selection.getSelectionEx(obj.Document.Name, 0)
    key, = item.SubElementNames
    assert item.Object == obj and key.startswith(";ImplicitTrimV1_") and key.endswith("." + name), (
        obj.Name, name, item.ObjectName, key)
    if hide:
        setattr(obj.ViewObject, hide, False)
        assert not Gui.Selection.getSelection()
        setattr(obj.ViewObject, hide, True)
    else:
        Gui.Selection.clearSelection()
    assert not changed(base, frame(view)), ("Stale highlight", name)
    print("Native hover and selection pixels", obj.Name, name, hover, count, flush=True)


def selected(root):
    item, = Gui.Selection.getSelectionEx(root.Document.Name, 0)
    key, = item.SubElementNames
    assert item.Object == root
    return select(root, key)


def visibility(view, obj, root, base):
    # Hiding a whole feature keeps the selection in FreeCAD. On showing
    # the feature again, every retained pick must light up the same pixels.
    switch = obj.ViewObject.SwitchNode
    visible = switch.whichChild.getValue()
    notify = switch.whichChild.isNotifyEnabled()
    for name in ("Face1", "Edge1", "Vertex1", "Shell1", "Solid1"):
        Gui.Selection.addSelection(root, name)
        original = selected(root).path
        highlighted = frame(view)
        assert changed(base, highlighted)
        obj.Visibility = False
        events()
        assert selected(root).path == original
        obj.Visibility = True
        assert selected(root).path == original
        assert not changed(highlighted, frame(view)), ("Selection lost on showing", name)
        if name == "Vertex1":
            # The Space key command switches off the view before the
            # Visibility property changes. Direct assignment does the reverse.
            Gui.runCommand("Std_ToggleVisibility")
            assert not root.Visibility and selected(root).path == original
            assert root.ViewObject.SwitchNode.whichChild.getValue() < 0
            Gui.runCommand("Std_ToggleVisibility")
            assert root.Visibility and selected(root).path == original
            assert not changed(highlighted, frame(view))
        assert switch.whichChild.getValue() == visible
        assert switch.whichChild.isNotifyEnabled() == notify
        Gui.Selection.clearSelection()
        assert not changed(base, frame(view)), ("Selection left behind", name)
    for name in ("Face1", "Edge1", "Vertex1"):
        Gui.Selection.addSelection(root, name)
    initial, = Gui.Selection.getSelectionEx("", 0)
    assert len(initial.SubElementNames) == 3
    highlighted = frame(view)
    obj.Visibility = False
    events()
    obj.Visibility = True
    assert not changed(highlighted, frame(view))
    retained, = Gui.Selection.getSelectionEx("", 0)
    assert set(initial.SubElementNames) == set(retained.SubElementNames)
    # An immediate deselection must be reflected on the next frame.
    obj.Visibility = False
    obj.Visibility = True
    Gui.Selection.clearSelection()
    assert not changed(base, frame(view))

    Gui.Selection.addSelection(root, "Edge1")
    obj.Visibility = False
    obj.ViewObject.ShowEdges = False
    obj.Visibility = True
    events()
    assert not Gui.Selection.getSelection()
    obj.ViewObject.ShowEdges = True
    assert not changed(base, frame(view))
    print("Visibility preserved native highlights", root.Name, flush=True)


def region_menu(view, root, base):
    shell = Gui.Command.get("Implicit_SelectShell")
    solid = Gui.Command.get("Implicit_SelectSolid")
    first = selected(root)
    assert shell.isActive() and solid.isActive()
    Gui.runCommand("Implicit_SelectShell")
    assert selected(root).path == first.containing_path("shell")
    pixels = changed(base, frame(view))
    assert pixels and not shell.isActive() and solid.isActive()
    Gui.runCommand("Implicit_SelectSolid")
    result = selected(root)
    assert result.path == first.containing_path("solid")
    # These examples each have one outer shell and no internal cavities.
    assert pixels == changed(base, frame(view))
    assert not shell.isActive() and not solid.isActive()
    Gui.Selection.clearSelection()
    assert not changed(base, frame(view))
    return result, set(pixels)


def cavity(view, obj, group, link, placement):
    from pivy import coin

    # Cut through the top cavity. The camera looks straight down and
    # the assembly is rotated about Z, so the other cavities stay visible.
    info = native.inspect_trim(obj.Geometry)
    cells = [(i, obj.getSubObject("Shell%d" % i).BoundBox.Center)
             for i, record in enumerate(info["shells"], 1) if record["cavity"]]
    assert len(cells) == 8
    index, center = max(cells, key=lambda cell: cell[1].z)
    point = placement.multVec(center)
    clip = coin.SoClipPlane()
    clip.plane.setValue(coin.SbPlane(coin.SbVec3f(0, 0, -1), -point.z))
    scene = view.getSceneGraph()
    scene.insertChild(clip, 0)
    try:
        # Let the linked scene pick up the new clipping plane before
        # comparing the first unselected frame with a highlighted one.
        mouse(view, (25, 25))
        Gui.Selection.clearPreselection()
        events(250)
        frame(view)
        base = frame(view)
        xy = tuple(map(round, view.getPointOnScreen(point)))
        mouse(view, xy)
        mouse(view, xy, click=True)
        mouse(view, (25, 25))
        face = selected(group)
        assert face.kind == "field" and face.number in info["shells"][index - 1]["faces"]
        Gui.runCommand("Implicit_SelectShell")
        inner = selected(group)
        assert inner.number == index and inner.path == face.containing_path("shell")
        wall = set(changed(base, frame(view)))
        Gui.runCommand("Implicit_SelectSolid")
        solid = selected(group)
        assert solid.path == inner.containing_path("solid") == face.containing_path("solid")
        assert solid.classify(tuple(point), .001)["state"] == "outside"
        material = set(changed(base, frame(view)))
        assert wall and wall < material, (len(wall), len(material), len(wall - material))
        Gui.Selection.clearSelection()
        # The solid highlight must cover exactly the union of the visible shells.
        visible = set()
        for i in range(1, obj.ShellCount + 1):
            Gui.Selection.addSelection(group, link.Name + ".Shell%d" % i)
            visible.update(changed(base, frame(view)))
            Gui.Selection.clearSelection()
        assert visible == material, (len(visible), len(material), len(visible ^ material))
        assert not changed(base, frame(view))
        print("Clipped inner shell and surrounding material highlights agree", flush=True)
    finally:
        scene.removeChild(clip)


def islands(view, obj, link):
    # The source stays hidden. Pick all eight islands through a rotated Part.
    doc = obj.Document
    obj.IsoValue, obj.Operation = 1.42, "Cut"
    group = doc.addObject("App::Part", "Assembly")
    group.Placement = App.Placement(App.Vector(22, 4, 0), App.Rotation(App.Vector(0, 0, 1), 15))
    link.LinkPlacement = App.Placement(App.Vector(30, 11, 0), App.Rotation())
    group.addObject(link)
    doc.recompute()
    ready(obj)
    assert obj.SolidCount == 8
    view.viewTop()
    events(600)
    view.fitAll()
    events(300)
    before = doc.UndoCount
    base = frame(view)
    placement = group.Placement.multiply(link.LinkPlacement)
    marked = set()
    for i in range(1, 9):
        name = "Solid%d" % i
        point = placement.multVec(obj.getSubObject(name).BoundBox.Center)
        xy = tuple(map(round, view.getPointOnScreen(point)))
        mouse(view, xy)
        mouse(view, xy, click=True)
        mouse(view, (25, 25))
        assert selected(group).kind == "field"
        region, pixels = region_menu(view, group, base)
        assert region.path.startswith(link.Name + ".;") and region.number == i
        assert region.classify(tuple(point), .001)["state"] == "inside"
        assert region.volume_interval()[0] > 0.
        assert not pixels.intersection(marked)
        marked.update(pixels)
    assert doc.UndoCount == before
    print("Selected eight distinct native shells and solids through an instance", flush=True)

    # A mapped region follows a topology-preserving edit on the hidden source.
    Gui.Selection.addSelection(group, region.path)
    check = frame(view)
    assert changed(base, check)
    mouse(view, xy)
    assert Gui.Selection.getPreselection().ObjectName == group.Name
    obj.IsoValue = 1.43
    doc.recompute()
    assert obj.Geometry is None and not Gui.Selection.getSelection()
    assert not Gui.Selection.getPreselection().ObjectName
    mouse(view, (25, 25))
    ready(obj)
    current = selected(group)
    assert current.path.rsplit(".", 1)[0] == region.path.rsplit(".", 1)[0]
    assert current.volume_interval() != region.volume_interval()
    shown = frame(view)
    Gui.Selection.clearSelection()
    assert changed(shown, frame(view))
    Gui.Selection.addSelection(group, current.path)
    obj.Operation = "Common"
    doc.recompute()
    ready(obj)
    assert obj.SolidCount == 1 and obj.ShellCount == 9
    assert not Gui.Selection.getSelection()
    assert group.getSubObject(current.path) is None
    print("Selected material followed an edit and retired on a change of side", flush=True)
    cavity(view, obj, group, link, placement)


def gyroid():
    doc = App.newDocument("VisibleNativePicks")
    obj = ImplicitTrim.create_gyroid(doc, build_solid=True)
    ready(obj)
    assert obj.SolidValidated
    view = setup(doc)
    base = frame(view)
    for name, xy in targets(view, obj):
        layer = "ShowEdges" if name.startswith("Edge") else (
            "ShowVertices" if name.startswith("Vertex") else None)
        exercise(view, obj, name, xy, base, hide=layer)

    visibility(view, obj, obj, base)

    # A single edge expands to the complete shell and material region.
    Gui.Selection.addSelection(obj, "Edge1")
    # A selection gate that refuses the region leaves the original edge in place.
    import ImplicitSelection

    class Reject:
        def allow(self, doc, obj, path):
            return False

    original = selected(obj).path
    Gui.Selection.addSelectionGate(Reject())
    try:
        try:
            ImplicitSelection.select_containing("solid")
        except ValueError:
            pass
        else:
            raise AssertionError("A rejected region changed the selection")
        assert selected(obj).path == original
    finally:
        Gui.Selection.removeSelectionGate()
    region, pixels = region_menu(view, obj, base)
    assert region.number == 1 and len(pixels) > 10000

    # Whole-object overlays must respect startIndex AND numPoints. Drawing
    # all remaining surface samples here would expose the tessellation.
    Gui.Selection.addSelection(obj)
    whole = frame(view)
    assert len(changed(base, whole)) > 10000
    Gui.Selection.clearSelection()
    obj.ViewObject.ShowVertices = False
    Gui.Selection.addSelection(obj)
    marked = changed(whole, frame(view))
    assert 0 < len(marked) <= 64 * obj.VertexCount, len(marked)
    Gui.Selection.clearSelection()
    obj.ViewObject.ShowVertices = True

    # Both instances share these same Coin nodes. Only one should light up.
    link = doc.addObject("App::Link", "Instance")
    link.LinkedObject = obj
    offset = view.getCameraOrientation().multVec(App.Vector(18, 0, 0))
    link.LinkPlacement = App.Placement(offset, App.Rotation())
    doc.recompute()
    view.fitAll()
    events()
    both = frame(view)
    for owner, shift, half in ((link, offset, 1), (obj, App.Vector(), -1)):
        for name, xy in targets(view, obj, shift):
            exercise(view, owner, name, xy, both, half)
    visibility(view, obj, link, both)
    # A hidden source still supplies live selectable geometry to a link.
    obj.Visibility = False
    events()
    hidden = frame(view)
    for name, xy in targets(view, obj, offset):
        exercise(view, link, name, xy, hidden, 1)
    islands(view, obj, link)
    App.closeDocument(doc.Name)


def contacts():
    doc = App.newDocument("VisibleNativeContacts")
    field = doc.addObject("Implicit::Feature", "Ball")
    field.Function, field.Radius = "Sphere", 1.
    field.DomainMin, field.DomainMax = (-4.,)*3, (4.,)*3
    tool = doc.addObject("Part::Feature", "Tool")
    tool.Shape = Part.makeCylinder(1., 2., App.Vector(0, 0, -1.))
    doc.recompute()
    trim = ImplicitTrim.create(field, tool, hide_operands=True)
    ready(trim)
    trim.ViewObject.ShowContacts = True
    view = setup(doc)
    view.viewTop()
    view.fitAll()
    events()

    def check(name):
        overlay = trim.ViewObject.Proxy._mesh["contacts"]
        sample = 0
        if overlay["curves"]:
            chain, = overlay["curves"]
            sample = chain[len(chain)//8]
        point = App.Vector(*overlay["origin"]) + App.Vector(*overlay["points"][sample])
        xy = tuple(map(round, view.getPointOnScreen(point)))
        exercise(view, trim, name, xy, frame(view), hide="ShowContacts")

    check("ContactEdge1")
    Gui.Selection.addSelection(trim, "Face1")
    assert not Gui.Command.get("Implicit_SelectSolid").isActive()
    assert not Gui.Command.get("Implicit_SelectShell").isActive()
    Gui.Selection.clearSelection()
    tool.Shape = Part.makeBox(1., 2., 2., App.Vector(1., -1., -1.))
    doc.recompute()
    ready(trim)
    assert trim.FaceCount == 0 and trim.PointContacts == 1
    view.fitAll()
    events()
    check("ContactVertex1")
    App.closeDocument(doc.Name)


try:
    Gui.activateWorkbench("ImplicitModelingWorkbench")
    window = Gui.getMainWindow()
    window.showNormal()
    window.resize(1280, 820)
    gyroid()
    contacts()
    print("Native visual feedback checks passed", flush=True)
except BaseException:
    traceback.print_exc()
    os._exit(1)
finally:
    Gui.getMainWindow().close()

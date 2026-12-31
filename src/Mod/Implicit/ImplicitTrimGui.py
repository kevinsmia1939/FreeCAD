# SPDX-License-Identifier: LGPL-2.1-or-later
"""Cancellable native trim builds and selectable, checked Coin buffers."""
from PySide import QtCore, QtWidgets
from pivy import coin
import FreeCAD as App
import FreeCADGui as Gui
import PartGui  # Registers the selection-aware Coin display nodes.

import ImplicitGui
import ImplicitOCCT as native
from ImplicitOperands import common_part
from ImplicitSelection import NativePickMap
from ImplicitSolidRecompute import Scheduler as NativeScheduler
from ImplicitTrim import capture, create, failure_message, signature


def _camera_pose(view):
    camera = view.getCameraNode()
    return (tuple(camera.position.getValue().getValue()),
            tuple(camera.orientation.getValue().getValue()))


def _initial_fit(view, *, axonometric=False):
    """Avoid rendering intermediate frames from an empty scene."""
    animated = view.isAnimationEnabled()
    try:
        if animated:
            view.setAnimationEnabled(False)
        if axonometric:
            view.viewAxonometric()
        view.fitAll()
    finally:
        if animated:
            view.setAnimationEnabled(True)


def _recover_camera(obj, original):
    """Fit once if an empty-scene camera would clip a restored object."""
    if not original or not obj.ViewObject.Visibility or obj.Geometry is None:
        return
    view = Gui.getDocument(obj.Document.Name).activeView()
    if not view or not hasattr(view, "getCameraNode") or original != _camera_pose(view):
        return  # The user navigated while the worker was running.
    camera = view.getCameraNode()
    eye = App.Vector(*original[0])
    forward = view.getCameraOrientation().multVec(App.Vector(0, 0, -1))
    box = obj.Geometry.BoundBox
    if not box.isValid():
        return
    placement = obj.getGlobalPlacement()
    depths = [(placement.multVec(App.Vector(x, y, z)) - eye).dot(forward)
              for x in (box.XMin, box.XMax) for y in (box.YMin, box.YMax)
              for z in (box.ZMin, box.ZMax)]
    near, far = camera.nearDistance.getValue(), camera.farDistance.getValue()
    # Coin uses a 1..10 range on the empty first frame. Do not disturb
    # a valid saved camera, zoom, orientation or deliberate section view.
    if min(depths) <= 0 and (.99 <= near <= 1.01 and 9.9 <= far <= 10.1):
        _initial_fit(view)


def restore_after_load(obj):
    """Refresh after FreeCAD has restored view providers and purged touch flags."""
    proxy = obj.Proxy

    def refresh():
        try:
            if obj.Proxy is not proxy or not obj.Document:
                return
            view = Gui.getDocument(obj.Document.Name).activeView()
            pose = _camera_pose(view) if view and hasattr(view, "getCameraNode") else None
            if proxy.mustExecute(obj):
                obj.Document.recompute([obj])
            if proxy._recompute_request is not None:
                proxy._recompute_request.restored_camera = pose
            else:
                _recover_camera(obj, pose)
        except (AttributeError, RuntimeError, ReferenceError):
            pass  # The document was closed before the first event loop turn.

    QtCore.QTimer.singleShot(0, refresh)


class _LinkScenes:
    """An App::Link reuses the source Coin subtree, even when the source is hidden."""

    @staticmethod
    def _schedule(link):
        if not link.isDerivedFrom("App::Link") or not link.Document or link.Document.Restoring:
            return
        obj = link.getLinkedObject(True)
        if not obj or "NativeTrimSchema" not in obj.PropertiesList:
            return

        def refresh():
            try:
                view = obj.ViewObject
                if view and not view.Visibility and isinstance(view.Proxy, TrimView):
                    needed = bool(App.getLinksTo(obj, 0, 1))
                    if needed != (view.Proxy._mesh is not None):
                        view.Proxy.refresh()
            except (AttributeError, RuntimeError, ReferenceError):
                pass  # The document or the target has gone away.

        # Let the link finish installing or removing its reference first.
        QtCore.QTimer.singleShot(0, refresh)

    def slotChangedObject(self, obj, prop):
        if prop == "LinkedObject":
            self._schedule(obj)

    slotBeforeChangeObject = slotChangedObject

    def slotDeletedObject(self, obj):
        self._schedule(obj)


_link_scenes = _LinkScenes()
App.addDocumentObserver(_link_scenes)


class _Display(dict):
    """Keep only the wire data in Python unless a caller inspects the surface."""

    def __init__(self, owner):
        super().__init__(native.trim_display(owner, False))
        self.owner = owner

    def __missing__(self, key):
        if key not in ("points", "normals", "faces"):
            raise KeyError(key)
        self.update(native.trim_display(self.owner))
        return self[key]


class TrimView(NativePickMap):
    def __init__(self, view):
        view.Proxy = self

    def attach(self, view):
        self._view = view
        self._task = self._preview = None
        self._recent_gyroids = {}
        self._reset()
        self._attaching = True
        try:
            for kind, name, default in (
                    ("Color", "SurfaceColor", (.68, .81, .91)),
                    ("Color", "EdgeColor", (.1, .14, .18)),
                    ("Bool", "ShowEdges", True), ("Bool", "ShowVertices", True),
                    ("Bool", "ShowChartEdges", False), ("Bool", "ShowContacts", False),
                    ("String", "PreviewState", "Empty")):
                if name not in view.PropertiesList:
                    view.addProperty("App::Property" + kind, name, "Native trim")
                    setattr(view, name, default)
            view.setEditorMode("PreviewState", 1)
            view.setPropertyStatus("PreviewState", "Transient")
            self._root = coin.SoSeparator()
            view.addDisplayMode(self._root, "Native boundary")
        finally:
            self._attaching = False
        self.refresh()

    def _boundary(self):
        view = self._view
        mesh, info = self._mesh, self._info
        scene = coin.SoSeparator()
        if self._preview is not None:
            style = coin.SoPickStyle()
            style.style = coin.SoPickStyle.UNPICKABLE
            scene.addChild(style)
            self._preview_style = style
        if not info["face_count"]:
            return scene

        translation = coin.SoTranslation()
        translation.translation.setValue(*mesh["origin"])
        scene.addChild(translation)
        coordinates = coin.SoCoordinate3()
        scene.addChild(coordinates)
        surface = coin.SoSeparator()
        normals, binding, material = coin.SoNormal(), coin.SoNormalBinding(), coin.SoMaterial()
        face_type = coin.SoType.fromName("SoBrepFaceSet")
        faces = tuple(face_type.createInstance() for _ in range(info["face_count"]))
        ImplicitGui._uploadTrimSurface(mesh.owner, coordinates, normals, faces)
        binding.value = coin.SoNormalBinding.PER_VERTEX_INDEXED
        material.diffuseColor = tuple(view.SurfaceColor[:3])
        material.specularColor = (.18, .18, .18)
        material.shininess = .34
        self._material = material
        hints = coin.SoShapeHints()
        hints.vertexOrdering = coin.SoShapeHints.COUNTERCLOCKWISE
        hints.shapeType = coin.SoShapeHints.SOLID
        offset = coin.SoPolygonOffset()
        offset.factor, offset.units = 1., 1.
        for node in (normals, binding, material, hints, offset):
            surface.addChild(node)
        # A shell groups the checked face nodes of one closed component.
        # Only the native owner defines which shells form a material region.
        face_groups = {}
        for i, solid in enumerate(info.get("solids", ()), 1):
            region = coin.SoType.fromName("SoFCSelectionRoot").createInstance()
            self._regions["Solid" + str(i)] = region
            surface.addChild(region)
            for shell_id in solid["shells"]:
                shell = coin.SoType.fromName("SoFCSelectionRoot").createInstance()
                self._regions["Shell" + str(shell_id)] = shell
                region.addChild(shell)
                for face_id in info["shells"][shell_id - 1]["faces"]:
                    face_groups[face_id] = shell
        for index, node in enumerate(faces, 1):
            node.partIndex.setValues(0, 1, [node.coordIndex.getNum() // 4])
            face_groups.get(index, surface).addChild(node)
            self._faces["Face" + str(index)] = node
        scene.addChild(surface)

        edges = coin.SoSeparator()
        color, style, light = coin.SoBaseColor(), coin.SoDrawStyle(), coin.SoLightModel()
        color.rgb = tuple(view.EdgeColor[:3])
        self._edge_color = color
        style.lineWidth, style.pointSize = 2., 4.
        light.model = coin.SoLightModel.BASE_COLOR
        for node in (color, style, light):
            edges.addChild(node)
        # Keep the large audited coordinate and normal buffers installed while
        # changing appearance. Separate chart-only nodes from physical creases.
        for prop in ("ShowEdges", "ShowVertices"):
            for chart in (False, True):
                group = coin.SoSwitch()
                edges.addChild(group)
                self._layers[prop, chart] = group, {}
        physical_vertices = set()
        for index, samples in enumerate(mesh["edges"], 1):
            chart = info["chart_edges"][index-1]
            if not chart:
                physical_vertices.update(info["edge_vertices"][index-1])
            group, nodes = self._layers["ShowEdges", chart]
            node = coin.SoType.fromName("SoBrepEdgeSet").createInstance()
            node.coordIndex.setValues(0, len(samples)+1, [*samples, -1])
            group.addChild(node)
            nodes["Edge" + str(index)] = node
        for index, point in enumerate(mesh["vertices"], 1):
            group, nodes = self._layers["ShowVertices", index not in physical_vertices]
            node = coin.SoType.fromName("SoBrepPointSet").createInstance()
            node.startIndex, node.numPoints = point, 1
            group.addChild(node)
            nodes["Vertex" + str(index)] = node
        scene.addChild(edges)
        return scene

    @staticmethod
    def _contacts(geometry, info, elements):
        overlay = native.trim_contact_display(geometry)
        scene, nodes = coin.SoSeparator(), {}
        shift = coin.SoTranslation()
        shift.translation.setValue(*overlay["origin"])
        coords = coin.SoCoordinate3()
        coords.point.setValues(0, len(overlay["points"]), overlay["points"])
        color, style, light = coin.SoBaseColor(), coin.SoDrawStyle(), coin.SoLightModel()
        color.rgb = (.95, .38, .08)
        style.pointSize, style.lineWidth = 8., 3.
        light.model = coin.SoLightModel.BASE_COLOR
        for node in (shift, coords, color, style, light):
            scene.addChild(node)
        for i, point in enumerate(info["point_contacts"], 1):
            # A retained corner can already have its own visible VertexN.
            if point["vertex"] and "Vertex" + str(point["vertex"]) in elements:
                continue
            node = coin.SoType.fromName("SoBrepPointSet").createInstance()
            node.startIndex, node.numPoints = i - 1, 1
            nodes["ContactVertex" + str(i)] = node
        for i, indices in enumerate(overlay["curves"], 1):
            node = coin.SoType.fromName("SoBrepEdgeSet").createInstance()
            node.coordIndex.setValues(0, len(indices)+1, [*indices, -1])
            nodes["ContactEdge" + str(i)] = node
        for node in nodes.values():
            scene.addChild(node)
        elements.update(nodes)
        return scene, overlay

    def _reset(self):
        self._displayed = None
        self._preview_style = None
        self._mesh, self._elements, self._picked = None, {}, {}
        self._info, self._material, self._edge_color = None, None, None
        self._faces, self._layers, self._regions = {}, {}, {}

    def _sync_highlights(self, show):
        # Replacing a scene can leave the semantic selection unchanged.
        # Redraw retained picks without removing and re-adding them through a gate.
        if self._displayed is None or not Gui.Selection.hasSelection():
            return
        obj = self._view.Object
        if not obj or not obj.Document or obj.Document.Restoring:
            return
        paths = list(self._selected_paths(obj))
        if not paths:
            return

        # Space hides the mode switch before notifying us. Conversely a
        # direct Visibility edit can rebuild the scene before the switch
        # turns on. A selection action must reach this display mode in
        # either case, even when removing a highlight from a hidden node.
        switch = self._view.SwitchNode
        mode = switch.findChild(self._root)
        hidden = mode >= 0 and switch.whichChild.getValue() == coin.SO_SWITCH_NONE
        disabled = []
        if hidden:
            notify = switch.whichChild.enableNotify(False)
        try:
            if hidden:
                switch.whichChild.setValue(mode)
            for root, prefix, ref in paths:
                name = self._displayed.getElementName(ref)
                if name in self._elements or name in self._regions:
                    Gui.Selection.updateSelection(show, root, prefix + ref)
                elif show and name.startswith(("Edge", "Vertex", "Contact")):
                    # A layer may have been turned off while the entire feature
                    # was hidden and no Coin nodes existed to retire the pick.
                    disabled.append((root, prefix + ref))
        finally:
            if hidden:
                switch.whichChild.setValue(coin.SO_SWITCH_NONE)
                switch.whichChild.enableNotify(notify)
        for root, path in disabled:
            Gui.Selection.removeSelection(root, path)

    def clear(self):
        self._retire_hover({})
        self._sync_highlights(False)
        self._root.removeAllChildren()
        self._reset()

    def _retire_hover(self, elements):
        # A stationary pointer sends no new events when a layer goes away.
        # Clear only the hover that belongs to a disappearing display node.
        if not self._elements:
            return
        obj = self._view.Object
        hover = Gui.Selection.getPreselection()
        if (not obj.Document or hover.DocumentName != obj.Document.Name
                or len(hover.SubElementNames) != 1):
            return
        path, = hover.SubElementNames
        if ";ImplicitTrimV1_" in path:
            prefix, _, key = path.partition(";")
            name = self._displayed.getElementName(";" + key)
        else:
            parent, dot, name = path.rpartition(".")
            prefix = parent + dot
        if name not in self._elements or self._elements[name] is elements.get(name):
            return
        root = hover.Object
        target = root.getSubObject(prefix, retType=1) if root and prefix else root
        if target and target.getLinkedObject(True) == obj:
            Gui.Selection.clearPreselection()

    def _retire_picks(self, obj, elements):
        # Remove selection while the old nodes are still reachable. Once a
        # switch is off, FreeCAD cannot send the removal action down its path.
        restore = []
        if not self._elements or not obj.Document or obj.Document.Restoring:
            return restore
        self._retire_hover(elements)
        for root, prefix, ref in self._selected_paths(obj):
            name = obj.Geometry.getElementName(ref)
            if name in self._elements and self._elements[name] is not elements.get(name):
                Gui.Selection.removeSelection(root, prefix + ref)
                if name in elements:  # A contact marker was rebuilt.
                    restore.append((root, prefix + ref))
        return restore

    def refresh(self, *, layers_only=False):
        if not hasattr(self, "_root") or getattr(self, "_attaching", False):
            return
        view, obj = self._view, self._view.Object
        previewing = self._preview is not None
        geometry = self._preview if previewing else obj.Geometry
        if geometry is None or (not view.Visibility and not App.getLinksTo(obj, 0, 1)):
            self.clear()
            view.PreviewState = "Hidden" if not view.Visibility else "No current boundary"
            return
        try:
            rebuild = not layers_only or self._mesh is None
            if rebuild:
                self.clear()
                self._displayed = None if previewing else geometry
                self._info = native.inspect_trim(geometry)
                self._mesh = _Display(geometry)
                self._root.addChild(self._boundary())
            info, mesh = self._info, self._mesh
            elements = self._faces.copy()
            switches = []
            for (prop, chart), (group, nodes) in self._layers.items():
                visible = getattr(view, prop) and (not chart or view.ShowChartEdges)
                switches.append((group, visible))
                if visible:
                    elements.update(nodes)
            # A contact marker may coincide with a vertex that just became
            # visible. Reconsider the optional overlay independently.
            markers = None
            state = "Checked native boundary" if elements else "Empty material region"
            if not previewing and (info["point_contacts"] or info["curve_contact_count"]):
                if view.ShowContacts:
                    try:
                        markers, overlay = self._contacts(obj.Geometry, info, elements)
                        if not info["face_count"]:
                            state = "Analytic contact only"
                    except Exception as error:
                        # The optional annotation has an independent precision budget.
                        state = "Contact display failed (" + str(error) + ")"
                        App.Console.PrintError(state + "\n")
                elif not elements:
                    state = "Contact only (enable Show Contacts)"
            restore = self._retire_picks(obj, elements) if not rebuild and not previewing else []
            for group, visible in switches:
                group.whichChild = coin.SO_SWITCH_ALL if visible else coin.SO_SWITCH_NONE
            if previewing:
                # The document still owns the original names and references.
                self._picked, self._elements = {}, {}
                return
            if self._root.getNumChildren() > 1:
                self._root.removeChild(1)
                mesh.pop("contacts", None)
            if markers is not None:
                self._root.addChild(markers)
                mesh["contacts"] = overlay
            self._elements = elements
            self._picked = self._index_nodes(elements)
            if rebuild:
                self._sync_highlights(True)
            for root, path in restore:
                Gui.Selection.addSelection(root, path)
            view.PreviewState = state if view.Visibility else "Hidden"
        except Exception as error:
            self.clear()
            if previewing:
                raise
            view.PreviewState = "Display failed (" + str(error) + ")"
            App.Console.PrintError(view.PreviewState + "\n")

    def getDetailPath(self, name, path, append):
        if name.startswith(";"):
            # Removing a selection during recompute traverses the old scene
            # after the property has already changed. Resolve the name on
            # the snapshot that owns these nodes, including inside a link.
            if self._displayed is None:
                return False
            name = self._displayed.getElementName(name)
        if self._displayed is not None and name in self._regions:
            return self._node_path(self._regions[name], path, append)
        if not super().getDetailPath(name, path, append):
            return False
        # Each display node represents one native element. Faces may have
        # many triangles and vertices share a single coordinate buffer.
        if name.startswith("Face"):
            detail = coin.SoFaceDetail()
            detail.setPartIndex(0)
        elif name.startswith(("Edge", "ContactEdge")):
            detail = coin.SoLineDetail()
            detail.setLineIndex(0)
            detail.setPartIndex(1)
        else:
            detail = coin.SoPointDetail()
            detail.setCoordinateIndex(self._elements[name].startIndex.getValue())
        return detail

    @staticmethod
    def _selection(doc):
        return tuple((item.Object.Name, tuple(item.SubElementNames))
                     for item in Gui.Selection.getSelectionEx(doc.Name, 0))

    @staticmethod
    def _selected_paths(obj):
        # Resolve the original owner path including an App::Part or App::Link.
        # A document can contain several instances with the same element keys.
        for root_name, names in TrimView._selection(obj.Document):
            root = obj.Document.getObject(root_name)
            if root is None:
                continue
            for path in names:
                prefix, marker, key = path.partition(";ImplicitTrimV1_")
                if not marker:
                    continue
                target = root.getSubObject(prefix, retType=1) if prefix else root
                if target and target.getLinkedObject(True) == obj:
                    yield root, prefix, marker + key

    def _change_geometry(self, obj):
        if not obj.Document or obj.Document.Restoring:
            self.refresh()
            return
        job = getattr(obj.Proxy, "_recompute_request", None)
        selected = [(root.Name, prefix, ref) for root, prefix, ref in self._selected_paths(obj)]
        for root, prefix, ref in selected:
            Gui.Selection.removeSelection(obj.Document.getObject(root), prefix + ref)
        geometry = obj.Geometry
        if geometry is None and selected and job is not None:
            job.selection = (self._selection(obj.Document), selected)
        elif geometry is not None and job is not None and job.selection:
            previous, pending = job.selection
            if previous == self._selection(obj.Document):
                selected.extend(pending)
        # A property read returns a new Python wrapper. Only the exact
        # construction previewed by this task can keep its uploaded buffers
        # and Coin nodes. Equal recipes can have different topology owners.
        if (geometry is not None and self._preview is not None
                and self._preview_style is not None and self._task is not None
                and self._task.publishing and native.same_trim(geometry, self._preview)):
            self._root.getChild(0).removeChild(self._preview_style)
            self._preview_style = self._preview = None
            self._displayed = geometry
            self.refresh(layers_only=True)
            self._sync_highlights(True)
        else:
            self.refresh()
        if geometry is None:
            return
        for root_name, prefix, ref in selected:
            name = geometry.getElementName(ref)
            root = obj.Document.getObject(root_name)
            if root and (name in self._elements or name.startswith(("Solid", "Shell"))):
                target = root.getSubObject(prefix, retType=1) if prefix else root
                if target and target.getLinkedObject(True) == obj and root.getSubObject(prefix + ref):
                    Gui.Selection.addSelection(root, prefix + name)

    def updateData(self, obj, prop):
        if prop == "Geometry" and hasattr(self, "_root"):
            try:
                self._change_geometry(obj)
            except (AttributeError, RuntimeError, TypeError, ReferenceError) as error:
                # A selection that disappeared during undo must not prevent
                # the checked display from replacing the obsolete scene.
                self.refresh()
                App.Console.PrintWarning("Updating native selection failed (%s)\n" % error)

    def onChanged(self, view, prop):
        if not hasattr(self, "_root") or getattr(self, "_attaching", False):
            return
        if prop in ("ShowVertices", "ShowChartEdges", "ShowEdges", "ShowContacts"):
            self.refresh(layers_only=True)
        elif prop == "SurfaceColor" and self._material is not None:
            self._material.diffuseColor = tuple(view.SurfaceColor[:3])
        elif prop == "EdgeColor" and self._edge_color is not None:
            self._edge_color.rgb = tuple(view.EdgeColor[:3])
        elif prop == "Visibility":
            # A link still draws these nodes while the source is hidden.
            self.refresh(layers_only=True)

    def preview(self, owner):
        if self._preview is not owner:
            self._preview = owner
            self.refresh()

    def doubleClicked(self, view):
        if Gui.Control.activeDialog() or App.getActiveTransaction():
            return False
        return Gui.getDocument(view.Object.Document.Name).setEdit(view.Object.Name)

    def setEdit(self, view, mode):
        if mode != 0 or self._task is not None or Gui.Control.activeDialog() or App.getActiveTransaction():
            return False
        from ImplicitTrimEdit import EditTask
        try:
            self._task = EditTask(view.Object)
            Gui.Control.showDialog(self._task, Gui.getDocument(view.Object.Document.Name))
            Gui.Control.showTaskView()
        except Exception as error:
            if self._task is not None:
                self._task.stop()
                self._task = None
            App.Console.PrintError(str(error) + "\n")
            return False
        return True

    def unsetEdit(self, view, _mode):
        task, self._task = self._task, None
        if task is not None:
            task.stop()
            Gui.Control.closeDialog(Gui.getDocument(view.Object.Document.Name))

    def getDisplayModes(self, _view):
        return ["Native boundary"]

    def getIcon(self):
        from ImplicitCommands import GYROID_ICON
        return GYROID_ICON

    def getDefaultDisplayMode(self):
        return "Native boundary"

    def setDisplayMode(self, mode):
        return mode

    def dumps(self):
        return None

    def loads(self, _state):
        self._reset()


class _Request:
    def __init__(self, obj, args):
        self.obj, self.proxy = obj, obj.Proxy
        self.document, self.document_name = obj.Document, obj.Document.Name
        self.identity = self.document_name, obj.Name
        self.operands = self.proxy.operands(obj)
        self.args = args
        self.restored_camera = None
        self.selection = None
        self.inputs = signature(args)
        active = App.getActiveTransaction()
        self.transaction = active[1] if active else None
        self.job = None

    def current(self):
        obj = self.obj
        return (obj.BackgroundRecompute and self.operands == self.proxy.operands(obj)
                and all(o.isValid() and "Touched" not in o.State for o in obj.OutListRecursive)
                and signature(self.proxy._capture(obj)) == self.inputs)


class _TrimScheduler(NativeScheduler):
    @staticmethod
    def _after_publish(request):
        """A missing 3D view must never invalidate a successful result."""
        try:
            request.document.recompute()
            _recover_camera(request.obj, request.restored_camera)
            if request.proxy._fit_once:
                request.proxy._fit_once = False
                if App.ActiveDocument == request.document:
                    view = Gui.getDocument(request.document_name).activeView()
                    if view and hasattr(view, "viewAxonometric"):
                        _initial_fit(view, axonometric=True)
        except (AttributeError, RuntimeError, ReferenceError) as error:
            App.Console.PrintWarning("Updating the native trim view failed (%s)\n" % error)

    def submit(self, obj, args, build_args):
        request = _Request(obj, args)
        request.args = build_args
        old = self.requests.get(request.identity)
        if old is not None:
            if (old.inputs == request.inputs and old.operands == request.operands
                    and old.proxy is request.proxy):
                return
            request.selection = old.selection
            self._drop(old)
        self.requests[request.identity] = request
        obj.Proxy._pending_job = obj.Proxy._recompute_request = request
        obj.Proxy._needs_execution = True
        obj.Proxy.clear(obj, App.Qt.translate("Implicit", "Preparing native solids")
                        if obj.BuildSolid else "Preparing native boundary")
        # A small periodic boundary finishes in about one frame. Do not
        # restart the polling delay for every object in a document.
        if not self.timer.isActive():
            self.timer.start(16)

    def _poll(self):
        for request in list(self.requests.values()):
            obj, proxy = request.obj, request.proxy
            try:
                if (App.getDocument(request.document_name) != request.document
                        or not obj.isValid() or obj.Proxy is not proxy
                        or proxy._recompute_request is not request):
                    self._drop(request)
                    continue
                active = App.getActiveTransaction()
                if active and active[1] != request.transaction:
                    continue
                if request.job is None:
                    if not request.current():
                        raise ValueError("Recompute the edited trim operands")
                    try:
                        request.job = native._start_trim_job(*request.args)
                    except RuntimeError as error:
                        if "queue is full" in str(error):
                            continue
                        raise
                status = native.native_job_status(request.job)
                if status["state"] in ("queued", "running", "cancelling"):
                    if obj.BuildSolid:
                        message = App.Qt.translate("Implicit", "Building native solids ({0})").format(status["phase"])
                    else:
                        message = "Building native boundary (" + status["phase"] + ")"
                    if obj.BackendStatus != message:
                        obj.BackendStatus = message
                    continue
                if status["state"] != "ready":
                    raise RuntimeError(status["error"] or status["state"])
                if not request.current():
                    raise ValueError("Native trim inputs changed during recompute")
                owner = native.take_trim_job(request.job)
                request.job = None
                proxy.publish(obj, owner, request.inputs)
                if not request.current():
                    raise ValueError("Operands changed during native trim publication")
                self._drop(request)
            except Exception as error:
                self._drop(request)
                try:
                    if obj.Proxy is proxy and proxy._recompute_request is None:
                        if request.current():
                            proxy.background_failed(obj, request.inputs, failure_message(error))
                        else:
                            proxy._needs_execution = True
                            proxy.clear(obj, "Recompute the edited trim operands")
                except (ValueError, TypeError):
                    proxy._needs_execution = True
                    proxy.clear(obj, "Recompute the edited trim operands")
                except (RuntimeError, ReferenceError):
                    pass
            else:
                self._after_publish(request)


_scheduler = None


def scheduler():
    global _scheduler
    if _scheduler is None:
        _scheduler = _TrimScheduler()
    return _scheduler


def use_box_workflow(field, carrier):
    """Preserve the corner-aware solid builder for its existing box domain."""
    from ImplicitOperands import box_shape, primitive_field
    import Part
    try:
        primitive_field(field)
        box = box_shape(carrier)
    except ValueError:
        return False
    if box.isNull() or box.ShapeType != "Solid" or len(box.Faces) != 6 or len(box.Edges) != 12:
        return False
    for face in box.Faces:
        if not isinstance(face.Surface, Part.Plane):
            return False
        normal = face.normalAt(0., 0.)
        if sorted(abs(x) for x in normal) != [0., 0., 1.]:
            return False
    return True


class TrimTask:
    """Build privately. Cancel, edits and failures leave no result in the document."""

    def __init__(self, field, carrier, operation, *, composition=False):
        self.field, self.carrier, self.operation = field, carrier, operation
        self.composition = composition
        if composition:
            import ImplicitMaterial
            self.prepare, self.publish = ImplicitMaterial.capture, ImplicitMaterial.create
        else:
            self.prepare, self.publish = capture, create
        self.container = common_part(field, carrier)
        self.document, self.document_name = field.Document, field.Document.Name
        self.job, self.result, self.closed = None, None, False
        self.form = QtWidgets.QWidget()
        self.form.setObjectName("ImplicitNativeTrim")
        self.form.setWindowTitle(App.Qt.translate("Implicit", "Native {0}").format(operation))
        layout = QtWidgets.QFormLayout(self.form)
        layout.setRowWrapPolicy(QtWidgets.QFormLayout.WrapAllRows)
        labels = ("Base", "Tool") if composition else ("Field", "Solid")
        for label, obj in zip(labels, (field, carrier)):
            name = QtWidgets.QLabel(obj.Label)
            name.setTextFormat(QtCore.Qt.PlainText)
            layout.addRow(label, name)
        self.tolerance = QtWidgets.QDoubleSpinBox()
        self.tolerance.setDecimals(4)
        self.tolerance.setRange(.0001, .1)
        self.tolerance.setSingleStep(.01)
        self.tolerance.setSuffix(" mm")
        self.tolerance.setValue(.1)
        layout.addRow("Geometric tolerance", self.tolerance)
        self.solid = QtWidgets.QCheckBox(App.Qt.translate("Implicit", "Build solid"))
        self.solid.setChecked(composition)
        self.solid.setToolTip(App.Qt.translate(
            "Implicit", "Validate the shells and enclose the material volume. "
            "Each connected material region becomes a native solid."))
        layout.addRow(self.solid)
        self.hide = QtWidgets.QCheckBox()
        self.hide.setChecked(True)
        layout.addRow("Hide operands after success", self.hide)
        if composition:
            side = {
                "Common": App.Qt.translate("Implicit", "Keep material shared by both solids."),
                "Cut": App.Qt.translate("Implicit", "Remove the tool from the base."),
                "Fuse": App.Qt.translate("Implicit", "Combine solids with the same placed field and side."),
            }[operation]
        else:
            side = ("Keep the solid inside the field." if operation == "Common"
                    else "Remove the field interior from the solid.")
        note = QtWidgets.QLabel(side + " " + App.Qt.translate(
            "Implicit", "The linked result has selectable faces, edges and vertices. "
            "Enable Build solid for solid classification and volume bounds."))
        note.setWordWrap(True)
        layout.addRow(note)
        self.status = QtWidgets.QLabel(App.Qt.translate("Implicit", "Press OK to build."))
        self.status.setTextFormat(QtCore.Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addRow(self.status)
        self.timer = QtCore.QTimer(self.form)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self._poll)
        self.form.destroyed.connect(self._destroyed)
        App.addDocumentObserver(self)

    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

    def isAllowedAlterDocument(self):
        return False

    def isAllowedAlterView(self):
        return True

    def isAllowedAlterSelection(self):
        return False

    def _capture(self):
        if (self.closed or App.getDocument(self.document_name) != self.document
                or self.field.Document != self.document or self.carrier.Document != self.document):
            raise RuntimeError("The trim document or an operand is unavailable")
        if App.getActiveTransaction():
            raise RuntimeError("Finish the current transaction before creating a native trim")
        if any("Touched" in obj.State for obj in (self.field, self.carrier)):
            raise ValueError("Recompute the selected operands before creating a native trim")
        if common_part(self.field, self.carrier) != self.container:
            raise ValueError("The operand container changed. Reopen the operation.")
        return self.prepare(self.field, self.carrier, self.operation, self.tolerance.value(),
                            build_solid=self.solid.isChecked(), container=self.container)

    def accept(self):
        if self.closed:
            return True
        if self.job is not None:
            return False
        try:
            args = self._capture()
            self.expected = signature(args)
            self.job = native._start_trim_job(*args)
            self._building_solid = self.solid.isChecked()
            self.status.setText(App.Qt.translate("Implicit", "Preparing native solid")
                                if self._building_solid else "Preparing native boundary")
            self.timer.start()
        except Exception as error:
            self._stop()
            self.status.setText(failure_message(error))
        return False

    def _poll(self):
        if self.closed or self.job is None:
            return
        try:
            status = native.native_job_status(self.job)
            if status["state"] in ("queued", "running", "cancelling"):
                message = (App.Qt.translate("Implicit", "Building native solid")
                           if self._building_solid else "Building native boundary")
                self.status.setText(f"{message} ({status['phase']})")
                return
            if status["state"] != "ready":
                raise RuntimeError(status["error"] or status["state"])
            if self.expected != signature(self._capture()):
                raise ValueError("Inputs changed during the build. Press OK to rebuild.")
            owner = native.take_trim_job(self.job)
            self.job = None
            self.result = self.publish(self.field, self.carrier, self.operation, self.tolerance.value(),
                                       prepared=owner, hide_operands=self.hide.isChecked(),
                                       build_solid=self._building_solid, container=self.container)
        except Exception as error:
            self._stop()
            self.status.setText(failure_message(error))
            return
        self._destroyed()
        Gui.Control.closeDialog(Gui.getDocument(self.document_name))
        Gui.Selection.clearSelection()
        Gui.Selection.addSelection(self.result)

    def _stop(self):
        if self.job is not None:
            native.cancel_native_job(self.job)
            self.job = None
        try:
            self.timer.stop()
        except RuntimeError:
            pass  # Qt may already have destroyed the timer with the form.

    def _destroyed(self, *_args):
        if not self.closed:
            self.closed = True
            self._stop()
            App.removeDocumentObserver(self)

    def slotDeletedDocument(self, doc):
        if doc == self.document:
            self._destroyed()

    def reject(self):
        self._destroyed()
        if self.document_name in App.listDocuments():
            Gui.Control.closeDialog(Gui.getDocument(self.document_name))
        return True

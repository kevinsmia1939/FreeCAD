# SPDX-License-Identifier: LGPL-2.1-or-later
"""Linked native boundaries and solids with checked, mesh-free FCStd topology."""
import math

import FreeCAD as App
import Implicit
import Part

import ImplicitOCCT as native
from ImplicitOperands import direct_scale, resolve, watch_containers


QT_TRANSLATE_NOOP = App.Qt.QT_TRANSLATE_NOOP

# Dynamic property documentation is translated by the property editor.
_HELP = {
    "Field": QT_TRANSLATE_NOOP("App::Property", "Source of the implicit equation and its domain"),
    "Carrier": QT_TRANSLATE_NOOP("App::Property", "Conventional solid that bounds the result"),
    "Length": QT_TRANSLATE_NOOP("App::Property", "Size of the clipping box along local X"),
    "Width": QT_TRANSLATE_NOOP("App::Property", "Size of the clipping box along local Y"),
    "Height": QT_TRANSLATE_NOOP("App::Property", "Size of the clipping box along local Z"),
    "Period": QT_TRANSLATE_NOOP("App::Property", "Length of one gyroid repeat along each axis"),
    "IsoValue": QT_TRANSLATE_NOOP(
        "App::Property", "Dimensionless gyroid level. The gyroid ranges from -1.5 to 1.5."
    ),
    "Operation": QT_TRANSLATE_NOOP(
        "App::Property", "Common keeps the field interior. Cut removes it from the solid."
    ),
    "GeometricTolerance": QT_TRANSLATE_NOOP(
        "App::Property", "Maximum combined geometry and display error. Use a positive length up to 0.1 mm."
    ),
    "BackgroundRecompute": QT_TRANSLATE_NOOP(
        "App::Property", "Rebuilds the boundary in the background when the GUI is running"
    ),
    "MaximumDepth": QT_TRANSLATE_NOOP("App::Property", "Refinement depth limit from 1 to 18"),
    "MaximumCells": QT_TRANSLATE_NOOP("App::Property", "Subdivision cell limit from 1 to 4,000,000"),
    "MaximumTriangles": QT_TRANSLATE_NOOP(
        "App::Property", "Display triangle limit from 1 to 600,000"
    ),
    "MaximumCoverCells": QT_TRANSLATE_NOOP(
        "App::Property", "Cell limit for separating nearby field sheets, from 1 to 2,000,000"
    ),
    "BuildSolid": QT_TRANSLATE_NOOP(
        "App::Property", "Validates closed shells and builds one native solid per material region"
    ),
    "VolumeTolerance": QT_TRANSLATE_NOOP(
        "App::Property", "Maximum width of the material volume interval. Zero uses 1% of the carrier box volume."
    ),
    "MaximumVolumeCells": QT_TRANSLATE_NOOP(
        "App::Property", "Cell limit for material volume integration, from 1 to 4,000,000"
    ),
    "MaximumSolidTests": QT_TRANSLATE_NOOP(
        "App::Property", "Limit for native contact and shell containment checks, from 1 to 400,000,000"
    ),
    "SolidValidated": QT_TRANSLATE_NOOP(
        "App::Property", "The current build contains at least one validated field-backed solid"
    ),
    "SolidCount": QT_TRANSLATE_NOOP("App::Property", "Number of validated native solids"),
    "ShellCount": QT_TRANSLATE_NOOP("App::Property", "Number of closed shells including cavity walls"),
    "VolumeLower": QT_TRANSLATE_NOOP("App::Property", "Lower bound on the total material volume"),
    "VolumeUpper": QT_TRANSLATE_NOOP("App::Property", "Upper bound on the total material volume"),
    "BackendStatus": QT_TRANSLATE_NOOP("App::Property", "Current build step, result or failure reason"),
    "RegionCount": QT_TRANSLATE_NOOP("App::Property", "Number of separate pieces of retained material"),
    "FaceCount": QT_TRANSLATE_NOOP("App::Property", "Number of implicit and conventional face patches"),
    "EdgeCount": QT_TRANSLATE_NOOP("App::Property", "Number of native edges including hidden chart seams"),
    "VertexCount": QT_TRANSLATE_NOOP("App::Property", "Number of native vertices on the material boundary"),
    "PointContacts": QT_TRANSLATE_NOOP("App::Property", "Number of isolated point contacts"),
    "CurveContacts": QT_TRANSLATE_NOOP("App::Property", "Number of tangent circles"),
    "SurfaceErrorBound": QT_TRANSLATE_NOOP(
        "App::Property", "Upper bound on surface approximation error including display rounding"
    ),
    "CurveErrorBound": QT_TRANSLATE_NOOP(
        "App::Property", "Upper bound on edge approximation error including display rounding"
    ),
    "DisplayTriangles": QT_TRANSLATE_NOOP("App::Property", "Number of triangles used for display"),
}


def failure_message(error):
    """Keep the original diagnostic code in the task panel and feature status."""
    detail = str(error)
    prefix = "Native trim unresolved ("
    if not detail.startswith(prefix) or not detail.endswith(")"):
        return App.Qt.translate("Implicit", "Native trim failed ({0})").format(detail)
    reason = detail[len(prefix):-1]
    if reason == "body_volume_budget":
        return App.Qt.translate(
            "Implicit", "Check Volume Tolerance or increase Maximum Volume Cells ({0})."
        ).format(reason)
    if reason == "body_contact_budget":
        return App.Qt.translate(
            "Implicit", "The solid contact limit was reached. Check Maximum Solid Tests ({0})."
        ).format(reason)
    if reason.startswith("body_"):
        return App.Qt.translate(
            "Implicit", "Solid validation failed. Disable Build Solid to inspect the boundary ({0})."
        ).format(reason)
    if reason == "depth_limit_or_nontransverse_contact":
        return App.Qt.translate(
            "Implicit", "The depth limit was reached. Check for tangency or a singular field level ({0})."
        ).format(reason)
    if reason == "cell_budget":
        return App.Qt.translate(
            "Implicit", "The subdivision cell limit was reached. Check Maximum Cells or simplify the model ({0})."
        ).format(reason)
    if reason == "triangle_budget":
        return App.Qt.translate(
            "Implicit", "The display triangle limit was reached. Check Maximum Triangles or reduce the detail ({0})."
        ).format(reason)
    if reason in ("component_cover_budget", "component_storage_budget", "component_separation"):
        return App.Qt.translate(
            "Implicit", "Could not separate nearby field sheets. Check Maximum Cover Cells and the field level ({0})."
        ).format(reason)
    if reason == "nonmanifold_tangent_cavity":
        return App.Qt.translate(
            "Implicit", "The cavity touches the outer wall. Change the radius or position to give it clearance ({0})."
        ).format(reason)
    return App.Qt.translate("Implicit", "Native trim unresolved ({0})").format(reason)


def _carrier(obj, field_matrix, container):
    target, matrix = resolve(obj, container)
    if not target.isDerivedFrom("Part::Feature") or target.Shape.isNull():
        raise ValueError("The carrier must resolve to a conventional Part solid")
    identity = App.Matrix().A
    shared = matrix.A == field_matrix.A and matrix.A != identity
    if not shared and target is obj and matrix.A == target.Placement.toMatrix().A:
        return target.Shape, False
    # resolve() includes both object and container placement. Work on a
    # private copy with identity placement so neither transform is applied twice.
    # Strip the outer location on a private wrapper before copying any
    # coordinates. Deep-copying placed geometry first loses lattice zeros.
    shape = Part.Shape(target.Shape)
    shape.Placement = App.Placement()
    scale = direct_scale(matrix)
    if shared and abs(scale-1.) <= 32*math.ulp(1.):
        # Freeze the common placement exactly once. Two independent format
        # round trips can destroy an exact lattice/box corner coincidence.
        return shape, True
    shape = shape.copy()
    shape.transformShape(matrix, True)
    return shape, False


def _editable_gyroid(source):
    return (source.TypeId == "Implicit::NativeTrimFeaturePython"
            and isinstance(source.Proxy, GyroidBoundary) and source.NativeTrimSchema == 1)


def is_field_source(obj):
    source = obj.getLinkedObject(True)
    return bool(source and (source.TypeId == "Implicit::Feature" or _editable_gyroid(source)))


def _field(obj, tolerance, container, field_parameters=None):
    source, matrix = resolve(obj, container)
    # The GUI builds a private candidate against the live field placement.
    # Only direct primitive parameters can be staged here.
    edits = field_parameters or {}
    if edits and source.TypeId != "Implicit::Feature":
        raise ValueError("Edit the source gyroid directly")
    complemented = False
    if _editable_gyroid(source):
        # Reuse the authoritative recipe, including its finite clipping box.
        # The kernel checks that the entire carrier lies within that box.
        dimensions = source.Length.Value, source.Width.Value, source.Height.Value
        face = native.gyroid(source.Period.Value, source.IsoValue, (0., 0., 0.),
                             dimensions, tolerance)
        complemented = str(source.Operation) == "Cut"
    else:
        if (source.TypeId != "Implicit::Feature" or str(source.Operation) != "Definition"
                or source.FieldGraph or not source.InsideNegative):
            raise ValueError("Select an editable gyroid or a negative-inside primitive field")
        domain = tuple(source.DomainMin), tuple(source.DomainMax), tolerance
        if str(source.Function) == "Gyroid":
            face = native.gyroid(edits.get("Period", source.Period.Value),
                                 edits.get("IsoValue", source.IsoValue), *domain)
        elif str(source.Function) == "Sphere":
            face = native.bounded_sphere(tuple(source.Center), edits.get("Radius", source.Radius.Value),
                                         *domain)
        else:
            raise ValueError("This implicit function has no native trim adapter")
    if matrix.A != App.Matrix().A:
        face = native.placed_field(face, matrix.A)
    return face, matrix, complemented


def capture(field, carrier, operation, tolerance, field_first=False, maximum_depth=18,
            maximum_cells=4000000, maximum_triangles=600000, maximum_cover_cells=2000000,
            *, container=None, field_parameters=None, **solid_settings):
    if field is None or carrier is None or field.Document != carrier.Document:
        raise ValueError("Select two live operands from one document")
    if not math.isfinite(tolerance) or not 0 < tolerance <= .1:
        raise ValueError("Native trim tolerance must be positive and at most 0.1 mm")
    operation = operation.lower()
    if operation not in ("common", "cut") or (operation == "cut" and field_first):
        raise ValueError("Expected Common in either order or Cut with the solid first")
    face, matrix, complemented = _field(field, tolerance, container, field_parameters)
    if complemented:
        # Inside the box, retaining F >= 0 exchanges the two regularized signs.
        operation = "cut" if operation == "common" else "common"
        field_first = False
    solid, shared = _carrier(carrier, matrix, container)
    a, b = (face, solid) if field_first else (solid, face)
    return native.trim_arguments(a, b, operation, tolerance, maximum_depth,
                                 maximum_cells, maximum_triangles, maximum_cover_cells,
                                 _shared_placement=shared, **solid_settings)


def signature(request):
    return (native.dumps(request[0]), native._carrier_record(request[1]), *request[2:])


def build_arguments(obj, args):
    """Attach the private graph after computing the live operand signature."""
    record = Implicit._pendingTrim(obj)
    if record is None:
        return args
    if not obj.BuildSolid:
        args = (*args, None)
    return (*args, record)


def repair(obj):
    """Explicitly discard damaged topology and regenerate it from the recipe."""
    if Implicit.nativeTrimStatus(obj)["state"] != "damaged":
        raise ValueError("The native trim has no damaged archive")
    if App.getActiveTransaction():
        raise RuntimeError("Finish the current transaction before repairing a native trim")
    document = obj.Document
    document.openTransaction(App.Qt.translate("Implicit", "Repair native geometry"))
    try:
        obj.Geometry = None
        obj.touch()
        document.recompute([obj])
        if not obj.isValid():
            raise ValueError(obj.BackendStatus)
        document.commitTransaction()
    except BaseException:
        document.abortTransaction()
        raise


def _scheduler():
    from ImplicitTrimGui import scheduler
    return scheduler()


_SOLID_OUTPUTS = (("Bool", "SolidValidated"), ("Integer", "SolidCount"), ("Integer", "ShellCount"),
                  ("Volume", "VolumeLower"), ("Volume", "VolumeUpper"))


def _solid_properties(obj):
    """Keep earlier boundary-only recipes in that mode until explicitly enabled."""
    for kind, name, default in (("Bool", "BuildSolid", False), ("Volume", "VolumeTolerance", 0.),
                                ("Integer", "MaximumVolumeCells", 1000000),
                                ("Integer", "MaximumSolidTests", 80000000)):
        if name not in obj.PropertiesList:
            obj.addProperty("App::Property" + kind, name, "Native solid", _HELP[name])
            setattr(obj, name, default)
    for kind, name in _SOLID_OUTPUTS:
        if name not in obj.PropertiesList:
            obj.addProperty("App::Property" + kind, name, "Solid result", _HELP[name])
        obj.setPropertyStatus(name, "Output")
        obj.setPropertyStatus(name, "Transient")
        obj.setEditorMode(name, 1)


def _solid_settings(obj):
    if not obj.BuildSolid:
        return {}
    return dict(build_solid=True, volume_tolerance=obj.VolumeTolerance.Value,
                maximum_volume_cells=obj.MaximumVolumeCells,
                maximum_contact_tests=obj.MaximumSolidTests)


class TrimBoundary:
    recipe = (("LinkGlobal", "Field", None), ("LinkGlobal", "Carrier", None))
    operations = ("Common", "Cut")
    help = _HELP
    composition = False
    linked = True

    def __init__(self, obj):
        self._reset()
        if self.linked:
            watch_containers()
        for kind, name, default in (
                ("Integer", "NativeTrimSchema", 1),
                *self.recipe,
                ("Enumeration", "Operation", list(self.operations)),
                ("Length", "GeometricTolerance", .1),
                ("Bool", "BackgroundRecompute", bool(App.GuiUp)),
                ("Integer", "MaximumDepth", 18), ("Integer", "MaximumCells", 4000000),
                ("Integer", "MaximumTriangles", 600000), ("Integer", "MaximumCoverCells", 2000000)):
            obj.addProperty("App::Property" + kind, name, "Native trim", self.help.get(name, ""))
            if default is not None:
                setattr(obj, name, default)
        for kind, name in (("String", "BackendStatus"), ("Integer", "RegionCount"),
                           ("Integer", "FaceCount"), ("Integer", "EdgeCount"), ("Integer", "PointContacts"),
                           ("Integer", "CurveContacts"), ("Integer", "VertexCount"),
                           ("Length", "SurfaceErrorBound"),
                           ("Length", "CurveErrorBound"), ("Integer", "DisplayTriangles")):
            obj.addProperty("App::Property" + kind, name, "Trim result", _HELP[name])
            obj.setPropertyStatus(name, "Output")
            obj.setPropertyStatus(name, "Transient")
            obj.setEditorMode(name, 1)
        _solid_properties(obj)
        obj.setEditorMode("Geometry", 1)
        obj.setEditorMode("NativeTrimSchema", 2)
        obj.Proxy = self

    def _reset(self):
        self._pending_job = self._recompute_request = None
        self._background_failure = None
        self._publishing = False
        self._needs_execution = True
        self._fit_once = False

    def operands(self, obj):
        return (obj.Field, obj.Carrier) if self.linked else ()

    def _capture(self, obj, *, field_parameters=None):
        if obj.NativeTrimSchema != 1:
            raise ValueError("Unsupported native trim recipe")
        # Build in the parent frame. The feature's own placement is an
        # independent offset applied by FreeCAD once, after construction.
        if obj.Field is None or obj.Field.Document != obj.Document:
            raise ValueError("Native trim needs a field in this document")
        return capture(obj.Field, obj.Carrier, str(obj.Operation), obj.GeometricTolerance.Value,
                       False, obj.MaximumDepth, obj.MaximumCells,
                       obj.MaximumTriangles, obj.MaximumCoverCells,
                       container=obj.getParentGeoFeatureGroup(), field_parameters=field_parameters,
                       **_solid_settings(obj))

    def publish(self, obj, owner, expected):
        if native.trim_inputs(owner) != expected or signature(self._capture(obj)) != expected:
            raise ValueError("Native trim inputs changed during the build")
        info = native.inspect_trim(owner)
        if info["material_validated"] != obj.BuildSolid:
            raise ValueError("Native solid qualification does not match the requested mode")
        self._publishing = True
        try:
            obj.RegionCount = len(set(info["regions"]))
            obj.FaceCount, obj.EdgeCount = info["face_count"], info["edge_count"]
            obj.VertexCount = info["vertex_count"]
            obj.PointContacts = len(info["point_contacts"])
            obj.CurveContacts = info["curve_contact_count"]
            obj.DisplayTriangles = info["triangle_count"]
            obj.SurfaceErrorBound = info["surface_bound"]
            obj.CurveErrorBound = info["curve_bound"]
            obj.SolidValidated = info["solid_validated"]
            obj.SolidCount = info["solid_count"]
            obj.ShellCount = info["shell_count"]
            obj.VolumeLower = info.get("volume_lower", 0.)
            obj.VolumeUpper = info.get("volume_upper", 0.)
            if obj.SolidValidated:
                obj.BackendStatus = App.Qt.translate("Implicit", "Native solid validation passed")
            elif obj.FaceCount:
                obj.BackendStatus = "Native boundary ready"
            elif obj.PointContacts or obj.CurveContacts:
                obj.BackendStatus = "Analytic contact only"
            else:
                obj.BackendStatus = "Empty material region"
            obj.Geometry = owner
            self._needs_execution = False
        finally:
            self._publishing = False

    @staticmethod
    def _reset_measurements(obj):
        for kind, name in _SOLID_OUTPUTS:
            setattr(obj, name, False if kind == "Bool" else 0)
        for name in ("RegionCount", "FaceCount", "EdgeCount", "VertexCount", "PointContacts", "CurveContacts",
                     "SurfaceErrorBound", "CurveErrorBound", "DisplayTriangles"):
            setattr(obj, name, 0)

    def onChanged(self, obj, prop):
        if (prop != "Geometry" or self._publishing or obj.Document is None
                or obj.Document.Restoring or obj.Document.Transacting):
            return
        if obj.Geometry is not None:
            # Only publish() may install an owner. In particular, assigning
            # another trim's capsule must never leave the old bounds in place.
            self.clear(obj, "Recompute after external geometry assignment")
            obj.touch()
            return
        if Implicit.nativeTrimStatus(obj)["state"] == "pending":
            obj.BackendStatus = App.Qt.translate("Implicit", "Waiting to verify native topology")
            if self._recompute_request is not None:
                _scheduler().cancel(obj)
            self._needs_execution = True
            obj.touch()
        # A failed input can skip our execute() entirely. NativeFeatureBase
        # invalidates the C++ owner in that case, so retire the bounds too.
        self._reset_measurements(obj)

    def clear(self, obj, message):
        if obj.Geometry is not None:
            obj.Geometry = None
        self._reset_measurements(obj)
        obj.BackendStatus = message

    def mustExecute(self, _obj):
        # Document::afterRestore purges touch flags after onDocumentRestored.
        return self._needs_execution and self._recompute_request is None

    def background_failed(self, obj, expected, message):
        """Report a worker failure to the document on the GUI thread."""
        self._needs_execution = False
        self.clear(obj, message)
        # FreeCAD records feature errors during execute(). Replay the failed
        # input once so dependent features see the same error as in the CLI.
        self._background_failure = (expected, message)
        try:
            obj.touch()
            obj.Document.recompute([obj])
        finally:
            self._background_failure = None

    def execute(self, obj):
        if self._publishing:
            return
        self._needs_execution = False
        try:
            args = self._capture(obj)
            expected = signature(args)
            if self._background_failure and self._background_failure[0] == expected:
                self.clear(obj, self._background_failure[1])
                return False
            if obj.Geometry is not None and native.trim_inputs(obj.Geometry) == expected:
                if self._recompute_request is not None:
                    _scheduler().cancel(obj)
                return
            if App.GuiUp and obj.BackgroundRecompute:
                _scheduler().submit(obj, args, build_arguments(obj, args))
                return
            if self._recompute_request is not None:
                _scheduler().cancel(obj)
            # Synchronous publication replaces the old graph atomically. A
            # failed build still clears every output in the exception path.
            self.publish(obj, native._native_trim(*build_arguments(obj, args)), expected)
        except Exception as error:
            if self._recompute_request is not None:
                _scheduler().cancel(obj)
            self.clear(obj, failure_message(error))
            if isinstance(error, (ValueError, RuntimeError, TypeError)):
                # NativeTrimFeature turns a declined FeaturePython execution
                # into an ordinary document error, including NotImplementedError.
                return False
            raise

    def onDocumentRestored(self, obj):
        self._reset()
        _solid_properties(obj)
        if self.linked:
            watch_containers()
            obj.setEditorMode("Placement", 0)
        status = Implicit.nativeTrimStatus(obj)["state"]
        message = {"pending": "Checking saved native topology against operands",
                   "damaged": "Missing or damaged native trim topology. Repair from operands."}
        self.clear(obj, message.get(status, "Recompute native trim from operands"))
        if App.GuiUp:
            from ImplicitTrimGui import restore_after_load
            restore_after_load(obj)

    def dumps(self):
        return None

    def loads(self, _state):
        self._reset()


class GyroidBoundary(TrimBoundary):
    """A local gyroid and its rectangular clipping domain in one editable feature."""

    recipe = (("Length", "Length", 10.), ("Length", "Width", 10.), ("Length", "Height", 10.),
              ("Length", "Period", 10.), ("Float", "IsoValue", 0.))
    linked = False

    def _capture(self, obj):
        dimensions = obj.Length.Value, obj.Width.Value, obj.Height.Value
        tolerance = obj.GeometricTolerance.Value
        if (obj.NativeTrimSchema != 1 or any(not math.isfinite(x) or x <= 0
                for x in (*dimensions, obj.Period.Value, tolerance))
                or not math.isfinite(obj.IsoValue) or tolerance > .1):
            raise ValueError("Check gyroid dimensions, period, level and 0.1 mm tolerance limit")
        field = native.gyroid(obj.Period.Value, obj.IsoValue, (0.,0.,0.), dimensions, tolerance)
        box = Part.makeBox(*dimensions)
        return native.trim_arguments(box, field, str(obj.Operation).lower(), tolerance,
                                     obj.MaximumDepth, obj.MaximumCells,
                                     obj.MaximumTriangles, obj.MaximumCoverCells, **_solid_settings(obj))


def _place_in(obj, container):
    if container is not None:
        if container.TypeId != "App::Part" or container.Document != obj.Document:
            raise ValueError("Expected a Part container in the native feature document")
        container.addObject(obj)
        if obj.getParentGeoFeatureGroup() != container:
            raise ValueError("Could not place the native result in the Part")


def create_gyroid(document=None, *, build_solid=False, volume_tolerance=0., container=None):
    """Add one editable 10 mm gyroid, optionally qualifying material in the same build."""
    native._solid_options(build_solid, volume_tolerance)
    if App.getActiveTransaction():
        raise RuntimeError("Finish the current transaction before adding a gyroid boundary")
    doc = document or App.ActiveDocument or App.newDocument()
    if App.GuiUp and container is None and doc == App.ActiveDocument:
        import FreeCADGui as Gui
        view = Gui.activeDocument().activeView()
        if view and hasattr(view, "getActiveObject"):
            active = view.getActiveObject("part")
            if active and active.TypeId == "App::Part":
                container = active
    empty = not doc.Objects or (container is not None and not container.Group)
    doc.openTransaction("Add gyroid boundary")
    transaction = App.getActiveTransaction()[1]
    try:
        obj = doc.addObject("Implicit::NativeTrimFeaturePython", "GyroidBoundary")
        GyroidBoundary(obj)
        _place_in(obj, container)
        obj.BuildSolid = build_solid
        obj.VolumeTolerance = volume_tolerance
        obj.Label = App.Qt.translate("Implicit", "Gyroid material") if build_solid else "Gyroid boundary"
        if App.GuiUp:
            from ImplicitTrimGui import TrimView
            TrimView(obj.ViewObject)
            obj.Proxy._fit_once = empty
        doc.recompute()
        if not obj.isValid() or (obj.Geometry is None and obj.Proxy._recompute_request is None):
            raise RuntimeError(obj.BackendStatus or "Gyroid boundary creation failed")
        active = App.getActiveTransaction()
        if not active or active[1] != transaction:
            raise RuntimeError("The gyroid creation transaction changed")
        doc.commitTransaction()
        return obj
    except BaseException:
        active = App.getActiveTransaction()
        if active and active[1] == transaction:
            doc.abortTransaction()
        raise


def create(field, carrier, operation="Common", tolerance=.1, *, name="NativeTrim",
           prepared=None, hide_operands=False, build_solid=False, volume_tolerance=0., container=None):
    """Build privately, then publish the boundary and visibility in one transaction."""
    return _create_pair(TrimBoundary, capture, field, carrier, operation, tolerance, name,
                        prepared, hide_operands, build_solid, volume_tolerance, container)


def _create_pair(controller, prepare, field, carrier, operation, tolerance, name,
                 prepared, hide_operands, build_solid, volume_tolerance, container):
    if App.getActiveTransaction():
        raise RuntimeError("Finish the current transaction before creating a native trim")
    args = prepare(field, carrier, operation, tolerance, build_solid=build_solid,
                   volume_tolerance=volume_tolerance, container=container)
    expected = signature(args)
    owner = prepared if prepared is not None else native._native_trim(*args)
    if native.trim_inputs(owner) != expected:
        raise ValueError("Prepared geometry no longer matches the trim operands")
    doc = field.Document
    doc.openTransaction("Create native " + operation + " boundary")
    transaction = App.getActiveTransaction()[1]
    try:
        obj = doc.addObject("Implicit::NativeTrimFeaturePython", name)
        controller(obj)
        _place_in(obj, container)
        for (_, prop, _), source in zip(controller.recipe, (field, carrier), strict=True):
            setattr(obj, prop, source)
        obj.Operation = operation.title()
        obj.BuildSolid = build_solid
        obj.VolumeTolerance = volume_tolerance
        if controller.composition:
            obj.Label = App.Qt.translate("Implicit", "Material {0}").format(operation.title())
        else:
            obj.Label = (App.Qt.translate("Implicit", "Trimmed material")
                         if build_solid else "Native " + operation.title() + " boundary")
        obj.GeometricTolerance = tolerance
        obj.Proxy.publish(obj, owner, expected)
        if App.GuiUp:
            from ImplicitTrimGui import TrimView
            TrimView(obj.ViewObject)
        doc.recompute()
        if (not obj.isValid() or obj.Geometry is None or native.trim_inputs(obj.Geometry) != expected
                or signature(obj.Proxy._capture(obj)) != expected):
            raise RuntimeError("Native boundary publication did not match the operands")
        if App.GuiUp and hide_operands:
            field.ViewObject.Visibility = False
            carrier.ViewObject.Visibility = False
        active = App.getActiveTransaction()
        if not active or active[1] != transaction:
            raise RuntimeError("The native trim transaction changed during creation")
        doc.commitTransaction()
        return obj
    except BaseException:
        active = App.getActiveTransaction()
        if active and active[1] == transaction:
            doc.abortTransaction()
        raise

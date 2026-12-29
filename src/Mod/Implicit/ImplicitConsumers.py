# SPDX-License-Identifier: LGPL-2.1-or-later
"""Explicit consumers of owned mixed topology in the matched OCCT build.

select() resolves a live FreeCAD path once. The result is a snapshot, including
the link transform. Store its semantic path and resolve again after recompute.
"""
from dataclasses import dataclass
import math
import re

import FreeCAD as App
import Implicit
import ImplicitOCCT as native
from ImplicitOperands import direct_scale, in_frame


_PART = {"vertex": native.trim_vertex, "edge": native.trim_edge, "cap": native.trim_face,
         "contact_vertex": native.trim_contact_vertex, "contact_edge": native.trim_contact_edge}


def _tolerance(value):
    if not 0. < value <= .1:
        raise ValueError("Request a positive tolerance up to 0.1 mm")
    return value


@dataclass(frozen=True)
class Preview:
    """Detached Mesh data. face_numbers[i] is the one-based source of facet i."""

    mesh: object
    face_numbers: tuple
    deviation: float
    path: str


@dataclass(frozen=True)
class Selection:
    """A read-only selection contract. No operation converts an implicit face to Part."""

    path: str
    kind: str
    number: int
    operations: frozenset
    geometry: object
    _local: object
    _matrix: object
    _info: dict
    _shell: int
    _solid: int

    def require(self, operation):
        if operation not in self.operations:
            raise NotImplementedError(f"{operation} is unavailable on a native {self.kind}")

    def containing_path(self, kind):
        """Return the mapped path to this element's enclosing shell or material solid."""
        if kind not in ("shell", "solid"):
            raise ValueError("Request a shell or a solid")
        self.require("containing_" + kind)
        name = kind.capitalize() + str(self._shell if kind == "shell" else self._solid)
        key = self._local.getElementName(name, 1)
        if not key:
            raise ValueError("Missing native region identity")
        return self.path.partition(";")[0] + ";" + key + "." + name

    @property
    def bounds(self):
        return self.geometry.BoundBox

    def classify(self, point, tolerance=.1):
        self.require("classify")
        return Implicit.classifyNative(self.geometry, tuple(point), _tolerance(tolerance))

    def volume_interval(self):
        self.require("volume")
        values = self._info["solids"][self.number - 1] if self.number else self._info
        return values["volume_lower"], values["volume_upper"]

    def snap(self, mode, point, tolerance=.1):
        if mode not in ("Endpoint", "Midpoint", "Near"):
            raise NotImplementedError(f"{mode} is not a point snap mode")
        self.require(mode)
        return Implicit.snapNative(self.geometry, mode, tuple(point), _tolerance(tolerance))

    def intersect(self, first, last, tolerance=.1):
        self.require("Intersection")
        return Implicit.intersectNative(self.geometry, tuple(first), tuple(last), _tolerance(tolerance))

    def _allowance(self, bound, tolerance):
        # The local record includes carrier transport and, for display
        # requests, the checked float upload. Reserve additional roundoff
        # for transport into the caller's coordinate frame.
        box = self._local.BoundBox
        size = max(abs(c) for c in self._matrix.A)
        if box.isValid():
            size += box.Center.Length + box.DiagonalLength
        error = bound + 1024. * math.ulp(size)
        if not math.isfinite(error) or error > _tolerance(tolerance):
            raise ValueError("The selected representation cannot meet the requested tolerance")
        return error

    def part_copy(self, tolerance=.1):
        """Return a detached conventional subshape and its conservative bound in mm."""
        self.require("part")
        if self.kind.startswith("contact"):
            bound = self._info["transport_bound"]
        elif self.kind == "cap":
            bound = self._info["native_surface_bound"]
        else:
            bound = self._info["native_curve_bound"]
        error = self._allowance(bound, tolerance)
        shape = _PART[self.kind](self._local, self.number)
        shape.Placement = App.Placement(self._matrix).multiply(shape.Placement)
        return shape, error

    def preview(self, tolerance=.1):
        """Use checked local binary32 nodes, with a separate rigid placement."""
        self.require("preview")
        import Mesh

        error = self._allowance(self._info["surface_bound"], tolerance)
        display = native.trim_display(self._local)
        if self.kind == "solid":
            shells = self._info["solids"][self.number - 1]["shells"]
            keep = {f for s in shells for f in self._info["shells"][s - 1]["faces"]}
        elif self.kind == "shell":
            keep = set(self._info["shells"][self.number - 1]["faces"])
        elif self.number:
            keep = {self.number}
        else:
            keep = None
        points, facets, owners, indices = [], [], [], {}
        for face, (row, _) in enumerate(display["faces"], 1):
            if keep is not None and face not in keep:
                continue
            for i in range(0, len(row), 4):
                triangle = []
                for node in row[i:i + 3]:
                    if node not in indices:
                        indices[node] = len(points)
                        points.append(App.Vector(*display["points"][node]))
                    triangle.append(indices[node])
                facets.append(tuple(triangle))
                owners.append(face)
        mesh = Mesh.Mesh((points, facets))
        if mesh.CountPoints != len(points) or mesh.CountFacets != len(facets):
            raise ValueError("Mesh changed the checked native facet topology")
        offset = App.Placement(App.Vector(*display["origin"]), App.Rotation())
        mesh.Placement = App.Placement(self._matrix).multiply(offset)
        return Preview(mesh, tuple(owners), error, self.path)


def _check_path(root, path):
    checked = set()
    for item in root.getSubObjectList(path):
        seen = set()
        while item is not None:
            if item in seen or item.Document != root.Document or not item.isValid():
                raise ValueError("Invalid native selection path")
            if item in checked:
                break
            seen.add(item)
            checked.add(item)
            if not item.isDerivedFrom("App::Link"):
                break
            linked = item.LinkedObject
            if (not linked or getattr(item, "ElementCount", 0)
                    or (isinstance(linked, tuple) and any(linked[1]))):
                raise ValueError("Select an individual, whole-object link")
            if any(not math.isfinite(c) or abs(c - 1.) > 1.e-12 for c in item.ScaleVector):
                raise ValueError("Native result consumers require rigid links")
            item = item.getLinkedObject(False)


def _element(owner, selected, path, info):
    if not path or path.endswith("."):
        if info["face_count"]:
            kind = "material" if info["material_validated"] else "boundary"
        else:
            kind = "contacts" if info["point_contacts"] or info["curve_contact_count"] else "empty"
        return path, kind, 0
    key = selected.getElementName("Element1", 1)
    if not key:
        raise ValueError("The selection has no native identity")
    name = owner.getElementName(";" + key)
    match = re.fullmatch(r"(Face|Shell|Solid|Edge|Vertex|ContactEdge|ContactVertex)([1-9][0-9]*)", name)
    if not match:
        raise ValueError("Unknown native element identity")
    kind, number = match[1], int(match[2])
    if kind == "Face":
        kind = "cap" if info["sources"][number - 1] else "field"
    else:
        kind = kind.replace("Contact", "contact_").lower()
    prefix = path.partition(";")[0] if ";" in path else path[:-len(path.split(".")[-1])]
    return prefix + ";" + key + "." + name, kind, number


def _membership(info, kind, number):
    """Follow incidence, including cavity shells. Never infer ownership from a pick point."""
    if not info["solid_validated"]:
        return 0, 0
    if kind == "shell":
        shell = number
    else:
        if kind in ("field", "cap"):
            faces = {number}
        elif kind == "edge":
            faces = set(info["edge_faces"][number - 1])
        elif kind == "vertex":
            faces = {f for pair, adjacent in zip(info["edge_vertices"], info["edge_faces"])
                     if number in pair for f in adjacent}
        else:
            return 0, 0
        matches = [i for i, record in enumerate(info["shells"], 1)
                   if faces and faces.issubset(record["faces"])]
        if len(matches) != 1:
            return 0, 0
        shell, = matches
    owners = [i for i, solid in enumerate(info["solids"], 1) if shell in solid["shells"]]
    return (0 if kind == "shell" else shell), (owners[0] if len(owners) == 1 else 0)


def select(root, path="", *, container=None):
    """Resolve a single supported reference, in world or output-container coordinates."""
    if not root or not root.Document or not isinstance(path, str) or "\0" in path:
        raise ValueError("Expected a live document object and one subelement path")
    _check_path(root, path)
    transform = in_frame(App.Matrix(), root, container)
    resolved = root.getSubObject(path, retType=2, matrix=transform)
    if not resolved:
        raise ValueError("The selected native reference is unavailable")
    leaf, _, selected = resolved
    target = leaf.getLinkedObject(True)
    if (not target or target.Document != root.Document
            or "Geometry" not in target.PropertiesList
            or target.getTypeIdOfProperty("Geometry") != "Implicit::PropertyNativeTrimGeometry"):
        raise TypeError("Select a native trim or editable gyroid")
    owner = target.Geometry
    if (owner is None or selected is None or not target.isValid()
            or "Touched" in target.State or target.Proxy._recompute_request is not None):
        raise ValueError("Recompute the selected native geometry first")
    info = native.inspect_trim(owner)
    path, kind, number = _element(owner, selected, path, info)
    # retType=2 places the geometry correctly but its matrix can omit an
    # inner link's private transform. Use the complete link matrix on the
    # whole object for every detached copy, including subelements.
    prefix = path.partition(";")[0] if number else path
    matrix = root.getSubObject(prefix, retType=6, matrix=transform)
    if matrix is None or abs(direct_scale(matrix) - 1.) > 1.e-12:
        raise ValueError("Native result consumers require a rigid placement")
    operations = {"bounds"}
    if kind in _PART:
        operations.add("part")
    if kind in ("vertex", "contact_vertex", "edge", "contact_edge"):
        operations.add("Endpoint")
    if kind in ("edge", "contact_edge"):
        operations.update(("Midpoint", "Near"))
    if kind in ("field", "cap"):
        operations.update(("Near", "Intersection"))
    if not number or kind == "solid":
        operations.add("classify")
        if info["material_validated"]:
            operations.add("volume")
    if info["face_count"] and (not number or kind in ("solid", "shell", "field", "cap")):
        operations.add("preview")
    shell, solid = _membership(info, kind, number)
    if shell:
        operations.add("containing_shell")
    if solid:
        operations.add("containing_solid")
    return Selection(path, kind, number, frozenset(operations), selected, owner, matrix, info,
                     shell, solid)

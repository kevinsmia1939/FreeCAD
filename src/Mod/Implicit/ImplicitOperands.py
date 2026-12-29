# SPDX-License-Identifier: LGPL-2.1-or-later
"""Resolve live native-mixed operands without copying or flattening B-Reps."""
import math

import FreeCAD as App


_observer = None


def parents(obj):
    result = []
    group = obj.getParentGeoFeatureGroup()
    while group is not None:
        if group in result or group == obj or group.Document != obj.Document:
            raise ValueError("Invalid native container hierarchy")
        result.append(group)
        group = group.getParentGeoFeatureGroup()
    return result


def common_part(left, right):
    """The nearest actual shared Part. No inference from coincident placements."""
    other = parents(right)
    return next((p for p in parents(left) if p in other and p.TypeId == "App::Part"), None)


def in_frame(matrix, obj, container=None):
    """Transport a path into another container, cancelling shared ancestors exactly."""
    source = parents(obj)
    destination = []
    if container is not None:
        if (container.Document != obj.Document
                or not container.hasExtension("App::GeoFeatureGroupExtension")):
            raise ValueError("Expected an output container in the operand document")
        destination = [container, *parents(container)]
    while source and destination and source[-1] == destination[-1]:
        source.pop()
        destination.pop()
    for parent in source:
        matrix = parent.Placement.toMatrix().multiply(matrix)
    for parent in reversed(destination):
        matrix = parent.Placement.inverse().toMatrix().multiply(matrix)
    return matrix


def direct_scale(matrix):
    """Require a finite, direct similarity. Rigid links have unit scale."""
    if (not all(math.isfinite(x) for x in matrix.A)
            or tuple(matrix.A[-4:]) != (0., 0., 0., 1.)):
        raise ValueError("Nonfinite or projective native operand transform")
    columns = [App.Vector(*(matrix.A[4*i+j] for i in range(3))) for j in range(3)]
    scale = columns[0].Length
    if (not 1.e-10 < scale < 1.e10
            or any(abs(a.dot(b) / scale**2 - (i == j)) > 1.e-12
                   for i, a in enumerate(columns) for j, b in enumerate(columns))
            or columns[0].cross(columns[1]).dot(columns[2]) <= 0):
        raise ValueError("Native operand links require a direct similarity transform")
    return scale


class ContainerObserver:
    def __init__(self):
        self._members = {}

    @staticmethod
    def _group(obj):
        return {member.Name for member in obj.Group if member}

    def slotBeforeChangeObject(self, obj, prop):
        if (prop == "Group" and obj.hasExtension("App::GeoFeatureGroupExtension")
                and not obj.Document.Restoring):
            self._members[obj.Document.Name, obj.Name] = self._group(obj)

    def slotChangedObject(self, obj, prop):
        if (prop not in ("Placement", "Group")
                or not obj.hasExtension("App::GeoFeatureGroupExtension")
                or getattr(obj.Document, "Restoring", False)):
            return
        # Inserting an unrelated sibling (including a new Boolean result)
        # does not invalidate any existing operand. Keep names, not object
        # wrappers, between the two callbacks. Fall back to a full refresh
        # if a transaction supplied no before-change notification.
        changed = None
        if prop == "Group":
            old = self._members.pop((obj.Document.Name, obj.Name), None)
            if old is not None:
                changed = old ^ self._group(obj)
                if not changed:
                    return

        def affected(operand):
            if operand is None:
                return False
            if prop == "Placement":
                return obj in parents(operand)
            return changed is None or any(o.Name in changed for o in (operand, *parents(operand)))

        for source in obj.Document.Objects:
            if "MixedSchema" in source.PropertiesList:
                operands = (source.Field, source.Box)
            elif "NativeTrimSchema" in source.PropertiesList and "Tool" in source.PropertiesList:
                operands = (source.Base, source.Tool, source)
            elif "NativeTrimSchema" in source.PropertiesList and "Carrier" in source.PropertiesList:
                operands = (source.Field, source.Carrier, source)
            else:
                continue
            if any(affected(operand) for operand in operands):
                # A container's transform is not a normal outgoing dependency
                # of its children. Touch only; never publish geometry or write
                # properties in this callback (including unrelated transactions).
                source.touch()


def watch_containers():
    global _observer
    if _observer is None:
        _observer = ContainerObserver()
        App.addDocumentObserver(_observer)


def resolve(obj, container=None):
    if obj is None or not obj.isValid():
        raise ValueError("A valid live operand is required")
    current, seen = obj, set()
    while current is not None:
        if current in seen or current.Document != obj.Document or not current.isValid():
            raise ValueError("Operand links must be valid, acyclic and in one document")
        seen.add(current)
        linked = getattr(current, "LinkedObject", None)
        if isinstance(linked, tuple) and any(linked[1]):
            raise ValueError("Native mixed operands require whole-object links")
        if getattr(current, "ElementCount", 0):
            raise ValueError("Link arrays are not single native mixed operands")
        if current.isDerivedFrom("App::Link"):
            scale = current.ScaleVector
            if (not all(math.isfinite(c) and c > 0. for c in scale)
                    or max(scale) - min(scale) > 1.e-12 * max(scale)):
                raise ValueError("Native operand links require positive uniform scale")
            if linked is None:
                raise ValueError("Broken native operand link")
        target = current.getLinkedObject(False)
        if target is current:
            if current.isDerivedFrom("App::Link"):
                raise ValueError("Unresolved native operand link")
            break
        current = target
    target, matrix = obj.getLinkedObject(True, App.Matrix())
    if not target or target != current:
        raise ValueError("Ambiguous native operand link")
    matrix = in_frame(matrix, obj, container)
    direct_scale(matrix)
    return target, matrix


def primitive_field(obj):
    target, matrix = resolve(obj)
    if (target.TypeId != "Implicit::Feature" or str(target.Operation) != "Definition"
            or str(target.Function) != "Gyroid" or target.FieldGraph or not target.InsideNegative
            or matrix.A != App.Matrix().A):
        raise ValueError("Field must resolve to an identity-placed primitive gyroid with F<=0 inside")
    return target


def box_shape(obj):
    target, matrix = resolve(obj)
    if not target.isDerivedFrom("Part::Feature"):
        raise ValueError("Box must resolve to a conventional Part solid")
    # Preserve original direct-input locations and their exact coordinate bits.
    # The native builder performs the actual axis-aligned box qualification.
    if target is obj and obj.getParentGeoFeatureGroup() is None:
        return obj.Shape
    if any(getattr(matrix, "A%d%d" % (r, c)) != (1. if r == c else 0.)
           for r in range(1, 4) for c in range(1, 4)):
        raise ValueError("Linked/container box operands currently require pure translations")
    import Part
    shape = Part.Shape(target.Shape)
    # The constructor makes a shallow independent TopoShape wrapper. Setting its
    # location does not change the immutable document property or copy geometry.
    shape.Placement = App.Placement(matrix)
    return shape

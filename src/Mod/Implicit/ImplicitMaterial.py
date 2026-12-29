# SPDX-License-Identifier: LGPL-2.1-or-later
"""Compose qualified native solids without submitting a field face to a generic BOP.

A material is the regularized intersection of a conventional carrier and
one side of a primitive field. Reduce the conventional operands privately
and reapply that equation. Every result needs a new topology and accuracy check.
"""
import math

import FreeCAD as App
import ImplicitOCCT as native
from ImplicitConsumers import select
from ImplicitTrim import (TrimBoundary, _HELP, _carrier, _create_pair,
                          _solid_settings)


def is_material(obj):
    target = obj.getLinkedObject(True) if obj else None
    return bool(target and target.TypeId == "Implicit::NativeTrimFeaturePython"
                and isinstance(getattr(target, "Proxy", None), TrimBoundary) and target.BuildSolid)


def _material(obj, container):
    choice = select(obj, container=container)
    if choice.kind != "material" or not choice._info["solid_validated"]:
        raise ValueError("Select complete, validated native material")
    inputs = native.trim_inputs(choice._local)
    field = native.loads(inputs[0])
    support = native._trim_support(choice._local)
    if choice._matrix.A != App.Matrix().A:
        field = native.placed_field(field, choice._matrix.A)
        support.Placement = App.Placement(choice._matrix).multiply(support.Placement)
    return field, inputs[2], support, choice._info["carrier_allowance"]


def capture(base, tool, operation, tolerance, *, container=None, **settings):
    if (not base or not tool or base == tool or base.Document != tool.Document
            or not math.isfinite(tolerance) or not 0. < tolerance <= .1):
        raise ValueError("Select two distinct solids in one document and a tolerance up to 0.1 mm")
    op = operation.lower()
    if op not in ("common", "cut", "fuse"):
        raise ValueError("Unknown material operation")
    left, right = is_material(base), is_material(tool)
    if not left and not right:
        raise ValueError("This operation needs a qualified native solid")
    if any(not obj.isValid() or "Touched" in obj.State for obj in (base, tool)):
        raise ValueError("Recompute both operands before composing material")

    field, sign, primary, allowance = _material(base if left else tool, container)
    if left and right:
        other, side, secondary, reserve = _material(tool, container)
        if side != sign or native.dumps(other) != native.dumps(field):
            raise ValueError("The two materials must use the same placed equation and material side")
        # (A ∩ F) op (B ∩ F) = (A op B) ∩ F for all three regularized operations.
        allowance += reserve
    else:
        if op == "fuse":
            raise ValueError("Material Fuse requires two solids with the same placed equation")
        secondary, _ = _carrier(tool if left else base, App.Matrix(), container)
        if op == "cut" and not left:
            # The worker must first prove that no part of the conventional
            # solid lies outside the material's carrier.
            op = "contained"
            sign = "common" if sign == "cut" else "cut"

    request = native.trim_arguments(primary, field, sign, tolerance, **settings)
    records = request[1], native._freeze_carrier(native._single_solid(secondary)), op, allowance
    return request[0], records, *request[2:]


class MaterialBoolean(TrimBoundary):
    recipe = (("LinkGlobal", "Base", None), ("LinkGlobal", "Tool", None))
    operations = ("Common", "Cut", "Fuse")
    composition = True
    help = dict(_HELP,
                Base=App.Qt.QT_TRANSLATE_NOOP("App::Property", "Solid retained as the base of a Cut"),
                Tool=App.Qt.QT_TRANSLATE_NOOP("App::Property", "Second solid in the material Boolean"),
                Operation=App.Qt.QT_TRANSLATE_NOOP(
                    "App::Property", "Common, Base minus Tool, or Fuse of two compatible materials"))

    def operands(self, obj):
        return obj.Base, obj.Tool

    def _capture(self, obj, *, field_parameters=None):
        if (obj.NativeTrimSchema != 1 or field_parameters or obj.Base is None
                or obj.Base.Document != obj.Document):
            raise ValueError("Invalid native material recipe or missing base")
        return capture(obj.Base, obj.Tool, str(obj.Operation), obj.GeometricTolerance.Value,
                       container=obj.getParentGeoFeatureGroup(), maximum_depth=obj.MaximumDepth,
                       maximum_cells=obj.MaximumCells, maximum_triangles=obj.MaximumTriangles,
                       maximum_cover_cells=obj.MaximumCoverCells, **_solid_settings(obj))


def create(base, tool, operation="Common", tolerance=.1, *, name="MaterialBoolean",
           prepared=None, hide_operands=False, build_solid=True, volume_tolerance=0., container=None):
    """Create one live composition. Common and Fuse accept either operand order."""
    return _create_pair(MaterialBoolean, capture, base, tool, operation, tolerance, name,
                        prepared, hide_operands, build_solid, volume_tolerance, container)

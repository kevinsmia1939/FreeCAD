// SPDX-License-Identifier: LGPL-2.1-or-later
#include "TrimGeometry.h"
#include <Base/Exception.h>
#include <BRep_ImplicitTool.hxx>
#include <BRep_Tool.hxx>
#include <IntCurvesFace_Intersector.hxx>
#include <TopoDS.hxx>
#include <gp_Lin.hxx>
#include <algorithm>
#include <cmath>
#include <limits>

namespace Implicit
{
std::vector<Base::Vector3d> TrimGeometry::intersections(
    const Base::Vector3d& first,
    const Base::Vector3d& last,
    double tolerance
) const
{
    if (!owner || selected.IsNull() || selected.ShapeType() != TopAbs_FACE) {
        throw Base::ValueError("Select one native trim face for a line intersection");
    }
    if (!std::isfinite(tolerance) || tolerance <= 0. || tolerance > .1) {
        throw Base::ValueError("Intersection tolerance must be positive and at most 0.1 mm");
    }
    double magnitude = 1.;
    for (int i = 0; i < 3; ++i) {
        if (!std::isfinite(first[i]) || !std::isfinite(last[i])) {
            throw Base::ValueError("Nonfinite native intersection segment");
        }
        magnitude += std::abs(first[i]) + std::abs(last[i]) + std::abs(placement[i][3]);
    }
    const auto reserve = 1024. * std::numeric_limits<double>::epsilon() * magnitude;
    const auto precision = std::min(tolerance / 32., 1.e-7);
    if (reserve >= precision) {
        throw Base::ValueError("Insufficient precision for a native intersection");
    }
    auto inverse = placement;
    inverse.inverse();
    const auto a = inverse * first;
    const auto b = inverse * last;
    const gp_Pnt start(a.x, a.y, a.z), finish(b.x, b.y, b.z);
    const gp_Vec delta(start, finish);
    const double length = delta.Magnitude();
    if (length <= reserve) {
        throw Base::ValueError("Indeterminate native intersection segment");
    }
    const auto face = TopoDS::Face(selected);
    const auto unit = delta.Normalized();
    std::vector<std::pair<double, gp_Pnt>> candidates;
    if (BRep_Tool::IsImplicit(face)) {
        // This is a snap query. Use only witnessed isolated crossings, not
        // a claim to enumerate all the roots of a periodic function.
        for (const auto& hit :
             BRep_ImplicitTool::IntersectRay(face, start, unit, 0., length, 512, precision)) {
            const auto gradient = BRep_ImplicitTool::Gradient(face, hit.Point);
            const auto norm = gradient.Magnitude();
            if (norm > 0. && std::abs(gradient.Dot(unit)) > 1.e-7 * norm) {
                candidates.emplace_back(hit.Distance, hit.Point);
            }
        }
    }
    else {
        // Use the finite analytic chart and its actual pcurves. A query on
        // one sector, on an excluded hole, or outside the line must not
        // jump to a different face on the same underlying surface.
        IntCurvesFace_Intersector query(face, precision, true, false);
        query.Perform(gp_Lin(start, gp_Dir(unit)), 0., length);
        if (!query.IsDone() || query.IsParallel()) {
            return {};
        }
        for (int i = 1; i <= query.NbPnt(); ++i) {
            if ((query.State(i) == TopAbs_IN || query.State(i) == TopAbs_ON)
                && query.Transition(i) != IntCurveSurface_Tangent) {
                candidates.emplace_back(query.WParameter(i), query.Pnt(i));
            }
        }
    }

    std::sort(candidates.begin(), candidates.end(), [](const auto& x, const auto& y) {
        return x.first < y.first;
    });
    std::vector<Base::Vector3d> result;
    for (const auto& [distance, p] : candidates) {
        if (!std::isfinite(distance) || distance < 0. || distance > length) {
            continue;
        }
        const auto point = placement * Base::Vector3d(p.X(), p.Y(), p.Z());
        const auto onLine = first + (last - first) * (distance / length);
        if ((point - onLine).Length() <= precision + reserve) {
            result.push_back(point);
        }
    }
    return result;
}
}  // namespace Implicit

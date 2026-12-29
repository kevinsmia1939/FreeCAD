// SPDX-License-Identifier: LGPL-2.1-or-later
#include "NativeTrim.h"
#include <BRepClass3d_ImplicitWork.hxx>
#include <BRepClass3d_ImplicitTrimIO.hxx>
#include <BRep_ImplicitIO.hxx>
#include <TopExp.hxx>
#include <TopTools_ShapeMapHasher.hxx>
#include <NCollection_IndexedMap.hxx>
#include <algorithm>
#include <cmath>
#include <limits>
#include <sstream>
#include <stdexcept>

namespace Implicit
{
using Trim = BRepClass3d_ImplicitTrim;
using Work = BRepClass3d_ImplicitWork;

TrimOwnerAccess::~TrimOwnerAccess() = default;

void NativeTrimRequest::validate() const
{
    if (archive
        && (archive->bytes.empty()
            || archive->bytes.size() > BRepClass3d_ImplicitTrimIO::MaximumBytes)) {
        throw std::invalid_argument("Invalid native trim archive");
    }
    const auto& settings = limits.Boundary;
    if (carrierOperation.empty() != tool.empty() || tool.size() > 4 * 1024 * 1024
        || (!carrierOperation.empty() && carrierOperation != "common" && carrierOperation != "cut"
            && carrierOperation != "contained" && carrierOperation != "fuse")
        || !std::isfinite(priorAllowance) || priorAllowance < 0.
        || priorAllowance >= settings.Tolerance || (tool.empty() && priorAllowance != 0.)) {
        throw std::invalid_argument("Invalid conventional carrier operation or tolerance reserve");
    }
    if (field.empty() || field.size() > 65536 || solid.empty() || solid.size() > 4 * 1024 * 1024
        || (operation != Trim::Operation::Common && operation != Trim::Operation::Cut)
        || (fieldFirst && operation == Trim::Operation::Cut) || !std::isfinite(settings.Tolerance)
        || settings.Tolerance <= 0 || settings.Tolerance > .1 || settings.MaximumCells == 0
        || settings.MaximumCells > 4000000 || settings.MaximumTriangles == 0
        || settings.MaximumTriangles > 600000 || settings.MaximumDepth < 1
        || settings.MaximumDepth > 18 || !settings.MaximumCoverCells
        || settings.MaximumCoverCells > 2000000) {
        throw std::invalid_argument("Invalid native trim request, operation or work limits");
    }
    if (buildSolid
        && (!std::isfinite(limits.VolumeTolerance) || limits.VolumeTolerance < 0
            || !limits.MaximumVolumeCells || limits.MaximumVolumeCells > 4000000
            || !limits.MaximumContactTests || limits.MaximumContactTests > 400000000)) {
        throw std::invalid_argument("Invalid native solid volume tolerance or work limits");
    }
}

TrimOwner buildNativeTrim(const NativeTrimRequest& request)
{
    request.validate();
    Work::EnterPhase(Work::Phase::Copying);
    auto owner = std::make_shared<NativeTrim>();
    owner->request = request;
    std::istringstream input(request.field);
    BRep_ImplicitIO::Read(input, owner->field);
    owner->solid = buildTrimCarrier(request, owner->carrierAllowance);
    if (request.sharedPlacement) {
        const auto& location = owner->field.Location();
        const auto& prior = owner->solid.Location().Transformation();
        if (std::abs(location.Transformation().ScaleFactor() - 1.)
            > 64 * std::numeric_limits<double>::epsilon()) {
            throw std::invalid_argument("A shared trim placement must be rigid");
        }
        for (int i = 1; i <= 3; ++i) {
            for (int j = 1; j <= 4; ++j) {
                if (prior.Value(i, j) != (i == j ? 1. : 0.)) {
                    throw std::invalid_argument("Expected a local carrier for a shared placement");
                }
            }
        }
        owner->solid.Location(location);
    }
    const TopoDS_Shape& field = owner->field;
    const auto& left = request.fieldFirst ? field : owner->solid;
    const auto& right = request.fieldFirst ? owner->solid : field;
    bool reused = false;
    owner->body = BRepClass3d_ImplicitTrimIO::Build(
        left,
        right,
        request.operation,
        request.limits,
        request.buildSolid,
        request.archive ? &request.archive->bytes : nullptr,
        reused
    );
    if (request.archive) {
        owner->origin = reused ? NativeTrim::Origin::Restored : NativeTrim::Origin::Rebuilt;
        owner->request.archive.reset();
    }
    const auto& result = owner->geometry();
    if (!result.IsDone() || (request.buildSolid && !owner->body.IsValidated())) {
        throw std::runtime_error("Native trim unresolved (" + result.Reason + ")");
    }
    // Account for conventional construction tolerances before the binary32
    // display audit. The classifier still uses the actual reduced supports.
    auto& measured = owner->body.Boundary;
    measured.SurfaceBound += owner->carrierAllowance;
    measured.CurveBound += owner->carrierAllowance;
    measured.TransportBound += owner->carrierAllowance;
    if (std::max(measured.SurfaceBound, measured.CurveBound) > request.limits.Boundary.Tolerance) {
        throw std::runtime_error("Carrier operation exhausted the native geometry tolerance");
    }
    NCollection_IndexedMap<TopoDS_Shape, TopTools_ShapeMapHasher> vertices;
    for (const auto& v : result.Vertices) {
        vertices.Add(v);
    }
    for (const auto& e : result.Edges) {
        Work::Checkpoint();
        TopoDS_Vertex a, b;
        TopExp::Vertices(e, a, b, false);
        const int start = vertices.FindIndex(a), end = vertices.FindIndex(b);
        if (!start || !end) {
            throw std::runtime_error("Missing native trim vertex");
        }
        owner->edgeVertices.push_back({start, end});
    }
    owner->display = prepareTrimDisplay(result, request.limits.Boundary.Tolerance);
    Work::Checkpoint();
    return owner;
}
}  // namespace Implicit

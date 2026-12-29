// SPDX-License-Identifier: LGPL-2.1-or-later
#include "NativeTrim.h"

#include <BRepAlgoAPI_BooleanOperation.hxx>
#include <BRepCheck_Analyzer.hxx>
#include <BRepClass3d_ImplicitWork.hxx>
#include <BRepClass3d_SolidClassifier.hxx>
#include <BRep_Tool.hxx>
#include <BinTools.hxx>
#include <NCollection_List.hxx>
#include <Precision.hxx>
#include <TopExp_Explorer.hxx>
#include <TopoDS.hxx>
#include <TopoDS_Iterator.hxx>

#include <algorithm>
#include <sstream>
#include <stdexcept>

namespace Implicit
{
namespace
{
using Work = BRepClass3d_ImplicitWork;

double requireConventionalSolid(const TopoDS_Shape& solid, double tolerance)
{
    if (solid.IsNull() || solid.ShapeType() != TopAbs_SOLID) {
        throw std::invalid_argument("Composition needs one conventional carrier solid");
    }
    int faces = 0;
    for (TopExp_Explorer it(solid, TopAbs_FACE); it.More(); it.Next()) {
        Work::Checkpoint();
        const auto& face = TopoDS::Face(it.Current());
        if (BRep_Tool::IsImplicit(face) || BRep_Tool::Surface(face).IsNull() || ++faces > 256) {
            throw std::invalid_argument("Unsupported or oversized conventional carrier");
        }
    }
    // OCCT may raise shape tolerances when splitting. Reject a result whose
    // conventional supports alone cannot meet the modelling tolerance.
    double allowance = 0.;
    for (auto type : {TopAbs_FACE, TopAbs_EDGE, TopAbs_VERTEX}) {
        const auto error = BRep_Tool::MaxTolerance(solid, type);
        if (!(error >= 0. && error <= tolerance)) {
            throw std::invalid_argument("Conventional Boolean exceeds the requested tolerance");
        }
        allowance = std::max(allowance, error);
    }
    if (!faces || !BRepCheck_Analyzer(solid).IsValid()) {
        throw std::invalid_argument("Invalid conventional Boolean carrier");
    }
    BRepClass3d_SolidClassifier classifier(solid);
    classifier.PerformInfinitePoint(Precision::Confusion());
    if (classifier.State() != TopAbs_OUT) {
        throw std::invalid_argument("Composition requires bounded, outward conventional solids");
    }
    return allowance;
}
}  // namespace

TopoDS_Shape buildTrimCarrier(const NativeTrimRequest& request, double& allowance)
{
    allowance = request.priorAllowance;
    auto read = [](const std::string& bytes) {
        std::istringstream input(bytes, std::ios::in | std::ios::binary);
        TopoDS_Shape shape;
        BinTools::Read(shape, input);
        if (input.fail() || shape.IsNull() || shape.ShapeType() != TopAbs_SOLID) {
            throw std::invalid_argument("Expected one conventional B-Rep solid");
        }
        if (input.peek() != std::char_traits<char>::eof()) {
            throw std::invalid_argument("Trailing B-Rep solid snapshot data");
        }
        return shape;
    };
    auto carrier = read(request.solid);
    if (request.carrierOperation.empty()) {
        return carrier;
    }
    auto tool = read(request.tool);
    const auto tolerance = request.limits.Boundary.Tolerance;
    allowance += requireConventionalSolid(carrier, tolerance);
    allowance += requireConventionalSolid(tool, tolerance);

    // All topology submitted to the generic BOP consists of *conventional*
    // supports. The primitive equation and its retained sign are applied
    // afterwards by the same native trim/solid qualification as a direct build.
    const bool reverse = request.carrierOperation == "contained";
    NCollection_List<TopoDS_Shape> left, right;
    left.Append(reverse ? tool : carrier);
    right.Append(reverse ? carrier : tool);
    BRepAlgoAPI_BooleanOperation boolean;
    boolean.SetNonDestructive(true);
    boolean.SetRunParallel(false);
    boolean.SetArguments(left);
    boolean.SetTools(right);
    boolean.SetOperation(
        request.carrierOperation == "common"     ? BOPAlgo_COMMON
            : request.carrierOperation == "fuse" ? BOPAlgo_FUSE
                                                 : BOPAlgo_CUT
    );
    Work::Checkpoint();
    boolean.Build();
    Work::Checkpoint();
    if (!boolean.IsDone() || boolean.HasErrors() || boolean.HasWarnings()
        || boolean.Shape().IsNull()) {
        throw std::runtime_error("Conventional carrier Boolean was unresolved");
    }
    if (request.carrierOperation == "fuse") {
        // Coplanar cap splits from two touching or overlapping stocks are
        // internal to the union. Unify only on the private support result.
        boolean.SimplifyResult();
        Work::Checkpoint();
        if (boolean.HasErrors() || boolean.HasWarnings() || boolean.Shape().IsNull()) {
            throw std::runtime_error("Carrier union did not simplify to a supported result");
        }
    }
    TopoDS_Shape result = boolean.Shape();
    if (reverse) {
        // B minus (A intersect F) is B intersect complement(F) only when
        // B is contained in A. Never silently omit the excess material.
        if (result.ShapeType() != TopAbs_COMPOUND || result.NbChildren()) {
            throw std::invalid_argument("Reverse Cut requires a solid contained in the native carrier");
        }
        return tool;
    }
    while (result.ShapeType() == TopAbs_COMPOUND || result.ShapeType() == TopAbs_COMPSOLID) {
        if (result.NbChildren() != 1) {
            throw std::invalid_argument("Boolean must yield one carrier without extra shapes");
        }
        result = TopoDS_Iterator(result).Value();
    }
    allowance += requireConventionalSolid(result, tolerance);
    return result;
}
}  // namespace Implicit

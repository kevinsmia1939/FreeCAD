// SPDX-License-Identifier: LGPL-2.1-or-later
#pragma once
#include "TrimDisplay.h"
#include <BRepClass3d_ImplicitBody.hxx>
#include <memory>
#include <string>

namespace Implicit
{
// Only the checked record crosses the document/worker boundary. No saved
// validation status, document object or display buffers are accepted.
struct NativeTrimRecord
{
    std::string bytes;
    bool material = false;
    size_t faces = 0, edges = 0, vertices = 0, shells = 0, solids = 0;
};
using TrimRecord = std::shared_ptr<const NativeTrimRecord>;

struct NativeTrimRequest
{
    std::string field;
    std::string solid;
    // Optional conventional support reduction for a qualified material.
    std::string tool;
    std::string carrierOperation;
    double priorAllowance = 0.;
    TrimRecord archive;
    BRepClass3d_ImplicitTrim::Operation operation = BRepClass3d_ImplicitTrim::Operation::Common;
    BRepClass3d_ImplicitBody::Settings limits;
    bool buildSolid = false;
    bool fieldFirst = false;
    bool sharedPlacement = false;

    ImplicitNativeWorkExport void validate() const;
};

// Field math and native topology are authoritative. The display is transient,
// built privately and published only after the final contact audit.
struct NativeTrim
{
    NativeTrimRequest request;
    double carrierAllowance = 0.;
    BRepClass3d_ImplicitBody::Result body;
    TrimDisplay display;
    enum class Origin
    {
        Built,
        Restored,
        Rebuilt
    };
    Origin origin = Origin::Built;

    const BRepClass3d_ImplicitTrim::Result& geometry() const
    {
        return body.Boundary;
    }

    // Original shape identities for history, ordered as FreeCAD subelements.
    TopoDS_Face field;
    TopoDS_Shape solid;
    std::vector<std::array<int, 2>> edgeVertices;
};

using TrimOwner = std::shared_ptr<const NativeTrim>;
// A bridge shared by the low-level OCCT bindings and the document module.
// Only a complete, unplaced snapshot can be used as a trim owner.
class ImplicitNativeWorkExport TrimOwnerAccess
{
public:
    virtual ~TrimOwnerAccess();
    virtual TrimOwner localTrim() const = 0;
};

TopoDS_Shape buildTrimCarrier(const NativeTrimRequest&, double& allowance);
ImplicitNativeWorkExport TrimOwner buildNativeTrim(const NativeTrimRequest&);
}  // namespace Implicit

// SPDX-License-Identifier: LGPL-2.1-or-later
#pragma once
#include <BRepClass3d_ImplicitBox.hxx>
#include <BRepClass3d_ImplicitWork.hxx>
#include <BRepMesh_ImplicitBoundary.hxx>
#include "CheckedDisplay.h"
#include "CylinderPreview.h"
#include "NativeTrim.h"
#include <atomic>
#include <memory>
#include <mutex>
#include <optional>
#include <string>

namespace Implicit
{
struct NativeBoundaryRequest
{
    std::string field, box;
    bool common = true, regularized = false;
    int cells = 512;
};
struct NativeSurfaceRequest
{
    bool checked = false;
    int cells = 256, nodes = 200000, triangles = 400000, depth = 14;
    std::size_t spatial = 2000000, patches = 1000000, pairs = 2000000, broad = 50000000;
};
// No Python, document, view-provider or shared mutable OCCT objects enter a job.
struct NativeCylinderRequest
{
    std::string record;
    unsigned resolution = 16;
};
struct NativeSolidRequest
{
    std::string boundary;
    double tolerance = .1;
    int resolution = 32, depth = 16, geometryDepth = -1;
    std::size_t cells = 4000000, tests = 2000000, separators = 2000000;
    std::size_t geometryCells = 2000000, segments = 8000000;
    std::optional<NativeSurfaceRequest> display;
    std::optional<NativeBoundaryRequest> tracing;
    std::optional<NativeCylinderRequest> cylinder;
    std::optional<NativeTrimRequest> trim;
};

struct NativeSolidResult
{
    NativeSolidRequest request;
    std::unique_ptr<BRepClass3d_ImplicitBox::NativeSolids> solid;
    std::optional<BRepMesh_ImplicitBoundary::Result> surface;
    std::string surfaceError;
    std::unique_ptr<BRepClass3d_ImplicitBox::Boundary> surfaceSource;
    std::optional<CheckedDisplay> checks;
    std::unique_ptr<BRepClass3d_ImplicitBox::Boundary> preparedBoundary;
    std::unique_ptr<BRepClass3d_ImplicitCylinderIO::Solid> cylinder;
    std::optional<CylinderPreview> cylinderPreview;
    TrimOwner trim;
};

class ImplicitNativeWorkExport NativeSolidJob: public BRepClass3d_ImplicitWork::Control
{
public:
    enum class State { Queued, Running, Ready, Failed, Cancelled, Consumed };
    struct Status
    {
        State state;
        bool cancelling;
        BRepClass3d_ImplicitWork::Phase phase;
        std::size_t checkpoints;
        std::string error;
    };
    explicit NativeSolidJob(NativeSolidRequest request);
    bool IsCancelled() const override;
    void EnterPhase(BRepClass3d_ImplicitWork::Phase phase) override;
    void cancel();
    Status status() const;
    std::unique_ptr<NativeSolidResult> take();
    void run();
    bool isSurfaceJob() const { return surfaceJob; }
    bool isBoundaryJob() const { return boundaryJob; }
    bool isCylinderJob() const { return cylinderJob; }
    bool isTrimJob() const { return trimJob; }

private:
    NativeSolidRequest request;
    const bool surfaceJob;
    const bool boundaryJob;
    const bool cylinderJob;
    const bool trimJob;
    std::atomic_bool cancelled {false};
    mutable std::atomic_size_t checkpoints {0};
    std::atomic<BRepClass3d_ImplicitWork::Phase> phase {BRepClass3d_ImplicitWork::Phase::Copying};
    mutable std::mutex mutex;
    State state = State::Queued;
    std::string error;
    std::unique_ptr<NativeSolidResult> result;
};

// One worker and at most one additional outstanding request bound CPU/memory.
// The executor cancels and joins its worker at shutdown; jobs never detach.
ImplicitNativeWorkExport std::shared_ptr<NativeSolidJob> submitNativeSolid(NativeSolidRequest request);
}

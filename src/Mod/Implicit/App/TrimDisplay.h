// SPDX-License-Identifier: LGPL-2.1-or-later
#pragma once
#include "NativeWorkExport.h"
#include <BRepClass3d_ImplicitTrim.hxx>
#include <array>
#include <cstddef>
#include <vector>

namespace Implicit
{
// This buffer is disposable. Faces, edges and vertices index the SAME nodes.
// An integer lattice with a dyadic step makes the uploaded binary32 coordinates
// exact, allowing full contact checks without tolerance welding.
struct TrimDisplay
{
    std::array<float, 3> origin {};
    std::vector<std::array<float, 3>> points;
    double roundoff = 0;
    double surfaceBound = 0;
    double curveBound = 0;
    std::size_t tests = 0;
    std::size_t pairs = 0;
};

ImplicitNativeWorkExport TrimDisplay prepareTrimDisplay(
    const BRepClass3d_ImplicitTrim::Result&,
    double tolerance,
    std::size_t maximumTests = 50000000
);
}  // namespace Implicit

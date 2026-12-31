// SPDX-License-Identifier: LGPL-2.1-or-later
#include "TrimDisplay.h"
#include "TrimContacts.h"
#include <BRepClass3d_ImplicitWork.hxx>
#include <BRepClass3d_ImplicitContactTree.hxx>
#include <cmath>
#include <limits>
#include <map>
#include <numeric>
#include <set>
#include <stdexcept>

namespace
{
using namespace Implicit::detail::trim;
using Trim = BRepClass3d_ImplicitTrim;
using Work = BRepClass3d_ImplicitWork;
using Implicit::TrimDisplay;

// Keep one exact integer lattice for contact tests. A uniform binary32
// spacing sized for the widest extent can collapse short edges close to
// the local origin. There the significand can retain five more low bits.
// Away from the origin round to a multiple of the local binary32 spacing.
double gridCoordinate(double x, double shift)
{
    constexpr int digits = std::numeric_limits<float>::digits;
    if (std::abs(x) < (1 << digits)) {
        return std::floor(x + shift);
    }
    const double spacing = std::scalbn(1., std::ilogb(x) + 1 - digits);
    return std::floor(x / spacing + shift) * spacing;
}

using Offset = std::array<double, 3>;
constexpr std::array<Offset, 5> roundingOffsets {{
    {.5, .5, .5},
    {.25, .75, .375},
    {.875, .125, .625},
    {.625, .375, .875},
    {.375, .625, .125},
}};

struct Grid
{
    std::array<float, 3> origin;
    double step;

    bool encode(const gp_XYZ& p, const Offset& shift, Point& result) const
    {
        for (int j = 0; j < 3; ++j) {
            const double x = (p.Coord(j + 1) - origin[j]) / step;
            const double q = gridCoordinate(x, shift[j]);
            if (!(std::abs(q) <= GridLimit) || double(float(q * step)) != q * step) {
                return false;
            }
            result[j] = std::int64_t(q);
        }
        return true;
    }
};

struct Box
{
    Point low;
    Point high;

    void extend(const Point& p)
    {
        for (int j = 0; j < 3; ++j) {
            low[j] = std::min(low[j], p[j]);
            high[j] = std::max(high[j], p[j]);
        }
    }

    void extend(const Box& other)
    {
        extend(other.low);
        extend(other.high);
    }

    int axis() const
    {
        const auto d = delta(high, low);
        return int(std::max_element(d.begin(), d.end()) - d.begin());
    }

    auto key(int axis, int index) const
    {
        return std::pair {low[axis] + high[axis], index};
    }

    bool overlaps(const Box& other) const
    {
        for (int j = 0; j < 3; ++j) {
            if (high[j] < other.low[j] || low[j] > other.high[j]) {
                return false;
            }
        }
        return true;
    }
};

// Broad phase for locally refined tessellations. A single-axis sweep can
// examine a quadratic number of pairs even on a flat end cap.
class ContactTree : private BRepClass3d_ImplicitContactTree<Box, 4>
{
public:
    ContactTree(
        const std::vector<Point>& points,
        const std::vector<Triangle>& faces,
        TrimDisplay& result,
        std::size_t limit
    )
        : BRepClass3d_ImplicitContactTree(faces.size())
        , points(points)
        , faces(faces)
        , result(result)
        , limit(limit)
    {}

    bool run()
    {
        for (const auto& t : faces) {
            Work::Checkpoint();
            Box b {points[t[0]], points[t[0]]};
            b.extend(points[t[1]]);
            b.extend(points[t[2]]);
            Boxes.push_back(b);
        }
        Build();
        const auto charge = [&](std::size_t n) {
            result.tests += n;
            if (result.tests > limit) {
                throw std::runtime_error("Native trim display contact budget exhausted");
            }
        };
        const auto test = [&](int u, int v) {
            return compatible(faces[u], faces[v], points);
        };
        return Audit(result.pairs, charge, test, false);
    }

private:
    const std::vector<Point>& points;
    const std::vector<Triangle>& faces;
    TrimDisplay& result;
    std::size_t limit;
};

bool outward(const Trim::Display& mesh, const std::vector<Point>& points, std::size_t i)
{
    const auto& t = mesh.Triangles[i];
    const auto n
        = cross(delta(points.at(t[1]), points.at(t[0])), delta(points.at(t[2]), points.at(t[0])));
    const gp_Vec normal {double(n[0]), double(n[1]), double(n[2])};
    const double required = .125 * normal.Magnitude();
    for (const auto& corner : mesh.Normals.at(i)) {
        // Reject collapse, flips and severe slivers under both the actual
        // float normals and the native analytic normals.
        const gp_Vec uploaded {float(corner.X()), float(corner.Y()), float(corner.Z())};
        if (!(normal.Dot(corner) > required && normal.Dot(uploaded) > required)) {
            return false;
        }
    }
    return true;
}

struct RoundingGroup
{
    std::vector<int> nodes;
    std::vector<std::size_t> incident;

    bool valid(const Trim::Display& mesh, const std::vector<Point>& points) const
    {
        // A rounded pair on opposite sides of a short chain can
        // coincide without sharing any triangle. Normal tests alone
        // then miss the new point contact. Try the next offset now,
        // before the independent contact audit of the full mesh.
        std::set<Point> used;
        for (int id : nodes) {
            Work::Checkpoint();
            if (!used.insert(points[id]).second) {
                return false;
            }
        }
        return std::all_of(incident.begin(), incident.end(), [&](std::size_t i) {
            Work::Checkpoint();
            return outward(mesh, points, i);
        });
    }

    bool adjust(const Trim::Display& mesh, const Grid& grid, std::vector<Point>& points, double spacing) const
    {
        if (valid(mesh, points)) {
            return true;
        }
        const auto& base = mesh.Nodes[nodes.front()].XYZ();
        gp_XYZ sum(0, 0, 0);
        for (int id : nodes) {
            Work::Checkpoint();
            sum += mesh.Nodes[id].XYZ() - base;
        }
        const auto center = base + sum / double(nodes.size());
        double extent = 0;
        for (int id : nodes) {
            Work::Checkpoint();
            const auto delta = mesh.Nodes[id].XYZ() - center;
            extent = std::max({extent, std::abs(delta.X()), std::abs(delta.Y()), std::abs(delta.Z())});
        }
        const auto propose = [&](double extra, const Offset& offset) {
            for (int id : nodes) {
                Work::Checkpoint();
                const auto& p = mesh.Nodes[id].XYZ();
                const auto candidate = extra > 0 ? p + (p - center) * (extra * spacing / extent) : p;
                if (!grid.encode(candidate, offset, points[id])) {
                    return false;
                }
            }
            return true;
        };
        // At most 32 spacings per coordinate before rounding. The actual
        // displacement of every uploaded node is checked again below.
        for (double extra : {0., .125, .25, .5, 1., 2., 4., 8., 16., 32.}) {
            if (extra > 0 && !(extent > 0)) {
                break;
            }
            for (const auto& offset : roundingOffsets) {
                if (propose(extra, offset) && valid(mesh, points)) {
                    return true;
                }
            }
        }
        // Restore this group. A neighboring group can still repair the
        // incident triangles. A full check follows all local adjustments.
        return propose(0., roundingOffsets.front());
    }
};

// Near a saddle there can be widely separated groups of edges shorter
// than a single float spacing. One origin and rounding offset need not
// work for every group. Try a local offset, then a small radial adjustment
// before rounding. This only proposes display coordinates. All incidences,
// native curves and geometric error references stay unchanged.
bool localRounding(const Trim::Display& mesh, const Grid& grid, std::vector<Point>& points)
{
    const double spacing = std::ldexp(grid.step, GridBits - std::numeric_limits<float>::digits);
    std::vector<int> parent(points.size());
    std::iota(parent.begin(), parent.end(), 0);
    const auto root = [&](int i) {
        while (parent[i] != i) {
            parent[i] = parent[parent[i]];
            i = parent[i];
        }
        return i;
    };
    for (const auto& t : mesh.Triangles) {
        Work::Checkpoint();
        for (int j = 0; j < 3; ++j) {
            const int a = t[j], b = t[(j + 1) % 3];
            if (mesh.Nodes.at(a).Distance(mesh.Nodes.at(b)) < 8 * spacing) {
                const int x = root(a), y = root(b);
                parent[std::max(x, y)] = std::min(x, y);
            }
        }
    }

    // Only store groups that touch failing triangles. Each triangle
    // occurs at most once per incident group, at most three times in all.
    std::map<int, RoundingGroup> groups;
    for (std::size_t i = 0; i < mesh.Triangles.size(); ++i) {
        Work::Checkpoint();
        if (!outward(mesh, points, i)) {
            for (int id : mesh.Triangles[i]) {
                groups.try_emplace(root(id));
            }
        }
    }
    if (groups.empty()) {
        return false;
    }
    for (std::size_t i = 0; i < points.size(); ++i) {
        Work::Checkpoint();
        const auto group = groups.find(root(int(i)));
        if (group != groups.end()) {
            group->second.nodes.push_back(int(i));
        }
    }
    for (std::size_t i = 0; i < mesh.Triangles.size(); ++i) {
        Work::Checkpoint();
        for (int id : mesh.Triangles[i]) {
            const auto group = groups.find(root(id));
            if (group != groups.end()) {
                auto& faces = group->second.incident;
                if (faces.empty() || faces.back() != i) {
                    faces.push_back(i);
                }
            }
        }
    }

    for (const auto& entry : groups) {
        if (!entry.second.adjust(mesh, grid, points, spacing)) {
            return false;
        }
    }
    return true;
}
}  // namespace

Implicit::TrimSurface Implicit::indexTrimSurface(const Trim::Result& source)
{
    const auto& mesh = source.Preview;
    TrimSurface surface;
    surface.faces.resize(source.Faces.size());
    surface.normals.reserve(mesh.Nodes.size());
    std::vector<std::vector<std::size_t>> triangles(source.Faces.size());
    for (std::size_t i = 0; i < mesh.Triangles.size(); ++i) {
        triangles.at(mesh.TriangleFaces.at(i)).push_back(i);
    }
    std::vector<int> normalAt(mesh.Nodes.size(), -1);
    for (std::size_t f = 0; f < triangles.size(); ++f) {
        auto& face = surface.faces[f];
        face.points.reserve(4 * triangles[f].size());
        face.normals.reserve(4 * triangles[f].size());
        const int first = int(surface.normals.size());
        for (auto i : triangles[f]) {
            for (int j = 0; j < 3; ++j) {
                const int v = mesh.Triangles[i][j];
                if (normalAt.at(v) < first) {
                    normalAt[v] = int(surface.normals.size());
                    surface.normals.push_back(mesh.Normals.at(i)[j]);
                }
                face.points.push_back(v);
                face.normals.push_back(normalAt[v]);
            }
            face.points.push_back(-1);
            face.normals.push_back(-1);
        }
    }
    return surface;
}

Implicit::TrimDisplay Implicit::prepareTrimDisplay(
    const Trim::Result& source,
    double tolerance,
    std::size_t maximumTests
)
{
    static_assert(sizeof(float) == 4 && std::numeric_limits<float>::is_iec559);
    const auto& mesh = source.Preview;
    if (!source.IsDone() || !(source.SurfaceBound >= 0 && source.SurfaceBound <= tolerance)
        || !std::isfinite(tolerance) || tolerance <= 0 || !maximumTests || maximumTests > 50000000
        || mesh.Triangles.size() > 600000 || mesh.Nodes.size() > 600000
        || mesh.Triangles.size() != mesh.Normals.size()
        || mesh.Triangles.empty() != mesh.Nodes.empty()
        || mesh.Triangles.empty() != source.Faces.empty()) {
        throw std::invalid_argument("Invalid native trim display source, tolerance or limits");
    }
    Work::EnterPhase(Work::Phase::ContactAudit);
    TrimDisplay result;
    if (mesh.Nodes.empty()) {
        return result;
    }
    auto low = mesh.Nodes.front().XYZ(), high = low;
    for (const auto& p : mesh.Nodes) {
        Work::Checkpoint();
        for (int j = 1; j <= 3; ++j) {
            if (!std::isfinite(p.Coord(j))) {
                throw std::runtime_error("Invalid native trim display coordinate");
            }
            low.SetCoord(j, std::min(low.Coord(j), p.Coord(j)));
            high.SetCoord(j, std::max(high.Coord(j), p.Coord(j)));
        }
    }
    const double reserve = 32 * std::numeric_limits<double>::epsilon()
        * (1 + low.Modulus() + high.Modulus());
    std::vector<Point> points(mesh.Nodes.size());
    result.points.resize(mesh.Nodes.size());

    // Start at the model center. Recenter near a failed triangle to use
    // the finer spacing there. Only if the global frames fail do we try
    // independent rounding of small groups in the centered frame.
    int failedVertex = -1;
    const auto attempt = [&](int anchor, bool local) {
        failedVertex = -1;
        double radius = 0;
        for (int j = 0; j < 3; ++j) {
            const double a = low.Coord(j + 1), b = high.Coord(j + 1);
            result.origin[j] = float(
                anchor >= 0 ? mesh.Nodes.at(anchor).Coord(j + 1) : .5 * a + .5 * b
            );
            radius = std::max({radius, b - result.origin[j], result.origin[j] - a});
        }
        if (!std::isfinite(radius) || !(radius > 0) || radius > 1.e30 || radius < 1.e-25) {
            throw std::runtime_error("Invalid native trim display extent");
        }
        const Grid grid {result.origin, std::scalbn(1., std::ilogb(radius) + 1 - GridBits)};
        for (const auto& shift : roundingOffsets) {
            for (std::size_t i = 0; i < mesh.Nodes.size(); ++i) {
                Work::Checkpoint();
                if (!grid.encode(mesh.Nodes[i].XYZ(), shift, points[i])) {
                    throw std::runtime_error("Native trim coordinate exceeds the binary32 grid");
                }
            }
            if (local && !localRounding(mesh, grid, points)) {
                return false;
            }
            bool valid = true;
            for (std::size_t i = 0; i < mesh.Triangles.size(); ++i) {
                Work::Checkpoint();
                if (!outward(mesh, points, i)) {
                    failedVertex = mesh.Triangles[i][0];
                    valid = false;
                    break;
                }
            }
            if (valid) {
                result.roundoff = 0;
                for (std::size_t i = 0; i < mesh.Nodes.size(); ++i) {
                    Work::Checkpoint();
                    gp_Pnt world;
                    for (int j = 0; j < 3; ++j) {
                        result.points[i][j] = float(points[i][j] * grid.step);
                        world.SetCoord(j + 1, double(result.origin[j]) + result.points[i][j]);
                    }
                    result.roundoff
                        = std::max(result.roundoff, mesh.Nodes[i].Distance(world) + reserve);
                }
                result.surfaceBound = source.SurfaceBound + result.roundoff;
                result.curveBound = source.CurveBound + result.roundoff;
                if (result.surfaceBound <= tolerance
                    && ContactTree(points, mesh.Triangles, result, maximumTests).run()) {
                    Work::Checkpoint();
                    return true;
                }
            }
            if (local) {
                return false;  // All local offsets were already considered.
            }
        }
        return false;
    };
    std::array<int, 4> frames {};
    for (auto current = frames.begin(); current != frames.end(); ++current) {
        if (std::find(frames.begin(), current, failedVertex) != current) {
            break;
        }
        *current = failedVertex;
        if (attempt(*current, false)) {
            return result;
        }
    }
    if (attempt(-1, true)) {
        return result;
    }
    throw std::runtime_error(
        "Cannot preserve native trim distance, orientation or contacts in binary32"
    );
}

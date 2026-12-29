// SPDX-License-Identifier: LGPL-2.1-or-later
#pragma once
#include <algorithm>
#include <array>
#include <cstdint>
#include <vector>
#if !defined(__SIZEOF_INT128__)
# include <boost/multiprecision/cpp_int.hpp>
#endif

namespace Implicit::detail::trim
{
// The checked lattice is bounded by 2^29 in each direction. Coordinate
// differences have magnitude <= 2^30, cross products <= 2^61 per
// component and scalar triple products <= 3 * 2^91.
// Testing projected intervals relative to a vertex avoids large translations.
inline constexpr int GridBits = 29;
inline constexpr std::int64_t GridLimit = std::int64_t {1} << GridBits;
using Point = std::array<std::int64_t, 3>;
using Triangle = std::array<int, 3>;
using Facet = std::array<Point, 3>;
#if defined(__SIZEOF_INT128__)
using Wide = __int128_t;
#else
using Wide = boost::multiprecision::int128_t;
#endif

inline Point delta(const Point& a, const Point& b)
{
    return {a[0] - b[0], a[1] - b[1], a[2] - b[2]};
}

inline Point cross(const Point& u, const Point& v)
{
    return {u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]};
}

inline Wide dot(const Point& u, const Point& v)
{
    return Wide(u[0]) * v[0] + Wide(u[1]) * v[1] + Wide(u[2]) * v[2];
}

inline bool separates(const Point& n, const Facet& a, const Facet& b)
{
    const auto av = std::minmax({dot(n, a[0]), dot(n, a[1]), dot(n, a[2])});
    const auto bv = std::minmax({dot(n, b[0]), dot(n, b[1]), dot(n, b[2])});
    return av.second < bv.first || bv.second < av.first;
}

inline bool coplanar(const Facet& a, const Facet& b, int common, const Point& normal)
{
    // Use all in-plane edge normals. A strict separating axis is required
    // for disjoint triangles. With a shared vertex a supporting line may
    // touch, provided at least one of the two exposed features is a point.
    int drop = 0;
    while (normal[drop] == 0) {
        ++drop;
    }
    const int u = (drop + 1) % 3, v = (drop + 2) % 3;
    const auto side = [u, v](const Point& p, const Point& q, const Point& r) {
        return (q[u] - p[u]) * (r[v] - p[v]) - (q[v] - p[v]) * (r[u] - p[u]);
    };
    if (common == 2) {
        const auto x = side(a[0], a[1], a[2]), y = side(a[0], a[1], b[2]);
        return (x < 0 && y > 0) || (x > 0 && y < 0);
    }
    if (common == 1) {
        // Positive-length overlap exists exactly when a nonzero boundary
        // direction from either cone is in the other's closed angular span.
        const auto contains = [&](const Facet& t, const Point& p) {
            const auto x = side(t[0], t[1], t[2]);
            const auto y = side(t[0], t[1], p);
            const auto z = side(t[0], p, t[2]);
            return x > 0 ? y >= 0 && z >= 0 : y <= 0 && z <= 0;
        };
        return !contains(a, b[1]) && !contains(a, b[2]) && !contains(b, a[1]) && !contains(b, a[2]);
    }
    for (const auto* f : {&a, &b}) {
        for (int i = 0; i < 3; ++i) {
            const auto e = delta((*f)[i], (*f)[(i + 1) % 3]);
            Point n {};
            n[u] = -e[v];
            n[v] = e[u];
            if (separates(n, a, b)) {
                return true;
            }
        }
    }
    return false;
}

// Exact test for contact beyond an indexed point or edge. Both triangles
// have already passed the nondegeneracy and orientation checks.
inline bool compatible(const Triangle& left, const Triangle& right, const std::vector<Point>& points)
{
    Facet a, b;
    int common = 0, tail = 2;
    for (int index : left) {
        if (std::find(right.begin(), right.end(), index) != right.end()) {
            a[common] = b[common] = points[index];
            ++common;
        }
        else {
            a[tail--] = points[index];
        }
    }
    if (common == 3) {
        return false;
    }
    tail = 2;
    for (int index : right) {
        if (std::find(left.begin(), left.end(), index) == left.end()) {
            b[tail--] = points[index];
        }
    }
    const auto u = delta(a[1], a[0]), v = delta(a[2], a[0]);
    const auto w = delta(b[1], b[0]), t = delta(b[2], b[0]);
    const auto na = cross(u, v);
    if (common == 2) {
        return dot(na, t) != 0 || coplanar(a, b, common, na);
    }
    const auto nb = cross(w, t);
    if (common == 1) {
        const auto x = -dot(na, t), y = dot(na, w);
        if (x == 0 && y == 0) {
            return coplanar(a, b, common, na);
        }
        // nb x na = x w + y t = z u + h v. The two truncated cones
        // overlap away from the origin iff one sign works in both bases.
        const auto z = dot(nb, v), h = -dot(nb, u);
        return !(x >= 0 && y >= 0 && z >= 0 && h >= 0) && !(x <= 0 && y <= 0 && z <= 0 && h <= 0);
    }
    if (separates(na, a, b) || separates(nb, a, b)) {
        return true;
    }
    if (dot(na, delta(b[0], a[0])) == 0 && dot(na, w) == 0 && dot(na, t) == 0) {
        return coplanar(a, b, 0, na);
    }
    for (int i = 0; i < 3; ++i) {
        for (int j = 0; j < 3; ++j) {
            if (separates(cross(delta(a[i], a[(i + 1) % 3]), delta(b[j], b[(j + 1) % 3])), a, b)) {
                return true;
            }
        }
    }
    return false;
}
}  // namespace Implicit::detail::trim

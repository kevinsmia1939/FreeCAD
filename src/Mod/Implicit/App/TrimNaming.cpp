// SPDX-License-Identifier: LGPL-2.1-or-later
#include "TrimGeometry.h"
#include <App/ElementMap.h>
#include <Base/Exception.h>
#include <BRepAdaptor_Curve.hxx>
#include <BRepAdaptor_Surface.hxx>
#include <BRepClass3d_ImplicitTrimIO.hxx>
#include <BRep_TImplicitRegion.hxx>
#include <BRep_Tool.hxx>
#include <Geom_BSplineCurve.hxx>
#include <Geom_ImplicitGyroid.hxx>
#include <Geom_ImplicitSphere.hxx>
#include <TopExp_Explorer.hxx>
#include <TopoDS.hxx>
#include <QCryptographicHash>
#include <algorithm>
#include <cmath>
#include <locale>
#include <map>
#include <sstream>

namespace Implicit
{
namespace
{
// The role of a source surface is defined in its own carrier frame. A change
// to the order in a Part shell or to its placement must not swap the two
// planar ends of a cylinder, the walls of two holes, or opposite box sides.
std::string digest(const std::string& value)
{
    return QCryptographicHash::hash(
               QByteArray::fromRawData(value.data(), qsizetype(value.size())),
               QCryptographicHash::Sha256
    )
        .toHex()
        .toStdString();
}

std::string unorderedKey(std::vector<std::string> items)
{
    std::sort(items.begin(), items.end());
    std::string joined;
    for (const auto& s : items) {
        joined += std::to_string(s.size()) + ":" + s;
    }
    return digest(joined);
}

std::string grid(const gp_XYZ& p, double step)
{
    // Dimensionless normal/phase or positioning of parallel bore axes. This
    // bin is only a naming hint. Neither coordinates nor bounds are snapped.
    std::ostringstream result;
    result.imbue(std::locale::classic());
    result << std::hexfloat;
    for (int i = 1; i <= 3; ++i) {
        const double x = p.Coord(i) / step;
        const double n = std::floor(x + .5);
        // Keep exact half-pitch ties independent of the last few bits.
        const double value = std::abs(n - .5 - x) < 1.e-10 ? n - .5
            : std::abs(n + .5 - x) < 1.e-10                ? n + .5
                                                           : n;
        result << (value == 0. ? 0. : value) << ',';
    }
    return result.str();
}

std::string support(const TopoDS_Face& face)
{
    const bool direct = face.Orientation() == TopAbs_FORWARD;
    BRepAdaptor_Surface surface(face, false);
    switch (surface.GetType()) {
        case GeomAbs_Plane: {
            const auto frame = surface.Plane().Position();
            auto normal = frame.Direction();
            if (direct != frame.Direct()) {
                normal.Reverse();
            }
            return "Plane" + grid(normal.XYZ(), 1.e-10);
        }
        case GeomAbs_Sphere:
            return "Sphere";
        case GeomAbs_Cone:
            return "Cone";
        case GeomAbs_Cylinder: {
            const auto frame = surface.Cylinder().Position();
            if (direct == frame.Direct()) {
                return "Cylinder";
            }
            const auto& axis = frame.Direction().XYZ();
            const auto& p = frame.Location().XYZ();
            return "Bore" + grid(p - axis * p.Dot(axis), 1.e-9);
        }
        default:
            throw Base::ValueError("Unknown carrier role for a native trim");
    }
}

// Bounds of native curves or a sparse component cover in field coordinates.
// No tessellation, display resolution or pick index participates in naming.
struct Extent
{
    gp_XYZ low, high;
    bool empty = true;

    void add(const gp_XYZ& p)
    {
        if (empty) {
            low = high = p;
            empty = false;
            return;
        }
        for (int i = 1; i <= 3; ++i) {
            low.SetCoord(i, std::min(low.Coord(i), p.Coord(i)));
            high.SetCoord(i, std::max(high.Coord(i), p.Coord(i)));
        }
    }

    void include(const Extent& other)
    {
        if (!other.empty) {
            add(other.low);
            add(other.high);
        }
    }
};

struct Anchor
{
    std::string role;
    std::vector<std::string> incidence;
    Extent extent;
};

using Anchors = std::vector<Anchor>;
using Names = std::vector<std::string>;

class Naming
{
public:
    explicit Naming(const NativeTrim& source)
        : value(source)
        , g(value.geometry())
    {
        const auto data = occ::down_cast<BRep_TImplicitFace>(value.field.TShape());
        toLocal = (value.field.Location() * data->Location()).Transformation().Inverted();
        if (const auto gyroid = occ::down_cast<Geom_ImplicitGyroid>(data->Field())) {
            family = "Gyroid";
            pitch = gyroid->Period() / 8.;
        }
        else {
            const auto ball = occ::down_cast<Geom_ImplicitSphere>(data->Field());
            if (ball.IsNull()) {
                throw Base::ValueError("Unknown native trim source");
            }
            family = "Sphere";
            origin = ball->Center().XYZ();
            pitch = ball->Radius() / 2.;
        }
        family += value.request.operation == BRepClass3d_ImplicitTrim::Operation::Cut ? "Cut"
                                                                                      : "Common";
        const auto unplaced = value.solid.Located({});
        for (TopExp_Explorer it(unplaced, TopAbs_FACE); it.More(); it.Next()) {
            supports.push_back(support(TopoDS::Face(it.Current())));
        }
    }

    Data::ElementMapPtr build()
    {
        Anchors faces(g.Faces.size()), edges(g.Edges.size()), vertices(g.Vertices.size());
        for (size_t i = 0; i < faces.size(); ++i) {
            faces[i].role = g.Sources[i] < 0 ? "Field" : supports.at(g.Sources[i]);
            if (g.Sources[i] < 0 && !g.Faces[i].NbChildren()) {
                component(faces[i].extent, g.Faces[i]);
            }
        }
        for (size_t i = 0; i < edges.size(); ++i) {
            const auto [a, b] = g.EdgeFaces[i];
            faces[a].incidence.push_back(faces[b].role);
            faces[b].incidence.push_back(faces[a].role);
            const auto& e = g.Edges[i];
            TopLoc_Location location;
            double first, last;
            const auto curve = occ::down_cast<Geom_BSplineCurve>(
                BRep_Tool::Curve(e, location, first, last)
            );
            if (curve.IsNull()) {
                throw Base::ValueError("Unknown native trim curve type");
            }
            const auto frame = toLocal * location.Transformation();
            for (int j = 1; j <= curve->NbPoles(); ++j) {
                edges[i].extent.add(curve->Pole(j).Transformed(frame).XYZ());
            }
            faces[a].extent.include(edges[i].extent);
            faces[b].extent.include(edges[i].extent);
        }
        const auto faceNames = publish("Face", faces);
        for (size_t i = 0; i < edges.size(); ++i) {
            const auto [a, b] = g.EdgeFaces[i];
            edges[i].role = unorderedKey({faceNames[a], faceNames[b]});
            for (int id : value.edgeVertices[i]) {
                vertices.at(id - 1).incidence.push_back(edges[i].role);
            }
        }
        for (size_t i = 0; i < vertices.size(); ++i) {
            auto& v = vertices[i];
            v.role = unorderedKey(std::move(v.incidence));
            v.extent.add(BRep_Tool::Pnt(g.Vertices[i]).Transformed(toLocal).XYZ());
        }
        // A vertex belongs to the incident fan, an edge to its pair of
        // oriented face uses. Endpoint roles distinguish repeated arcs.
        for (size_t i = 0; i < edges.size(); ++i) {
            const auto [a, b] = value.edgeVertices[i];
            vertices[a - 1].incidence.push_back(vertices[b - 1].role);
            vertices[b - 1].incidence.push_back(vertices[a - 1].role);
        }
        const auto pointNames = publish("Vertex", vertices);
        for (size_t i = 0; i < edges.size(); ++i) {
            const auto [a, b] = value.edgeVertices[i];
            edges[i].incidence = {pointNames[a - 1], pointNames[b - 1]};
        }
        publish("Edge", edges);
        material(faceNames);
        contacts();
        return names;
    }

private:
    const NativeTrim& value;
    const BRepClass3d_ImplicitTrim::Result& g;
    Data::ElementMapPtr names = std::make_shared<Data::ElementMap>();
    std::string family, exact;
    Names supports;
    gp_Trsf toLocal;
    gp_XYZ origin;
    double pitch = 0.;

    void component(Extent& extent, const TopoDS_Face& face) const
    {
        const auto region = occ::down_cast<BRep_TImplicitRegion>(face.TShape());
        const auto& cover = region->Component();
        const auto frame = region->FieldToConstruction().Inverted();
        double step = cover.Step;
        for (const auto& level : cover.Levels) {
            for (const auto& cell : level) {
                const auto p = cover.Origin.XYZ() + gp_XYZ(cell[0], cell[1], cell[2]) * step;
                extent.add(gp_Pnt(p + gp_XYZ(step, step, step) * .5).Transformed(frame).XYZ());
            }
            step *= .5;
        }
    }

    void material(const Names& faces)
    {
        const auto& body = value.body;
        Anchors shells(body.Shells.size()), solids(body.Solids.size());
        for (size_t i = 0; i < shells.size(); ++i) {
            const auto& shell = body.Shells[i];
            Names members;
            for (int f : shell.Faces) {
                members.push_back(faces.at(f));
            }
            shells[i].role = (shell.Cavity ? "Cavity" : "Outer") + unorderedKey(std::move(members));
        }
        const auto shellNames = publish("Shell", shells);
        for (size_t i = 0; i < solids.size(); ++i) {
            // A hole may be edited without changing the enclosing solid.
            solids[i].role = shellNames.at(body.Solids[i].Shells.front());
        }
        publish("Solid", solids);
    }

    void contacts()
    {
        Anchors points(g.PointContacts.size()), circles(g.CurveContacts.size());
        if (points.empty() && circles.empty()) {
            return;
        }
        size_t source = 0;
        for (TopExp_Explorer it(value.solid, TopAbs_FACE); it.More(); it.Next(), ++source) {
            const auto& uses = g.History->Generated(it.Current());
            for (size_t j = 0; j < points.size(); ++j) {
                if (uses.Contains(g.PointContacts[j])) {
                    points[j].incidence.push_back(supports[source]);
                }
            }
            for (size_t j = 0; j < circles.size(); ++j) {
                if (uses.Contains(g.CurveContacts[j])) {
                    circles[j].incidence.push_back(supports[source]);
                }
            }
        }
        for (size_t j = 0; j < points.size(); ++j) {
            const auto p = BRep_Tool::Pnt(g.PointContacts[j]).Transformed(toLocal);
            points[j].extent.add(p.XYZ());
            points[j].role = unorderedKey(points[j].incidence);
        }
        for (size_t j = 0; j < circles.size(); ++j) {
            const auto p
                = BRepAdaptor_Curve(g.CurveContacts[j]).Circle().Location().Transformed(toLocal);
            circles[j].extent.add(p.XYZ());
            circles[j].role = unorderedKey(circles[j].incidence);
        }
        publish("ContactVertex", points);
        publish("ContactEdge", circles);
    }

    Names publish(const char* type, const Anchors& elements)
    {
        Names keys;
        for (const auto& element : elements) {
            keys.push_back(element.role);
        }
        // Never number competing children of a split by traversal order.
        // Changes to the number of siblings deliberately retire the old key.
        for (int pass = 0; pass < 3; ++pass) {
            std::map<std::string, size_t> groups;
            for (const auto& key : keys) {
                ++groups[key];
            }
            bool refined = false;
            for (size_t i = 0; i < keys.size(); ++i) {
                auto& key = keys[i];
                const auto count = groups.at(key);
                if (count < 2) {
                    continue;
                }
                refined = true;
                key += "/" + std::to_string(count) + "/";
                if (pass == 0) {
                    key += unorderedKey(elements[i].incidence);
                }
                else if (pass == 1) {
                    const auto& box = elements[i].extent;
                    if (!box.empty) {
                        key += grid((box.low + box.high) * .5 - origin, pitch);
                    }
                }
                else {
                    // True ambiguity. Only an identical native graph can
                    // resolve this name. Never let a nearby or reordered
                    // sheet inherit it on numerical grounds alone.
                    if (exact.empty()) {
                        std::ostringstream bytes;
                        BRepClass3d_ImplicitTrimIO::Write(
                            value.field,
                            value.request.operation,
                            value.body,
                            bytes
                        );
                        exact = digest(bytes.str());
                    }
                    key += exact + "/" + std::to_string(i);
                }
            }
            if (!refined) {
                break;
            }
        }
        for (size_t i = 0; i < keys.size(); ++i) {
            keys[i] = "ImplicitTrimV1_" + family + "_" + type + "_" + digest(keys[i]);
            names->setElementName(
                Data::IndexedName(type, int(i + 1)),
                Data::MappedName(keys[i].c_str()),
                0
            );
        }
        return keys;
    }
};
}  // namespace

Data::ElementMapPtr trimElementMap(const TrimOwner& owner)
{
    try {
        return owner ? Naming(*owner).build() : std::make_shared<Data::ElementMap>();
    }
    catch (const Standard_Failure& error) {
        throw Base::ValueError(error.what());
    }
}
}  // namespace Implicit

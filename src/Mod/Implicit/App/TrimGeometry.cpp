// SPDX-License-Identifier: LGPL-2.1-or-later
#include "TrimGeometry.h"
#include "TrimCapsule.h"
#include "CylinderBoundary.h"
#include <App/ComplexGeoDataPy.h>
#include <App/GeoFeaturePy.h>
#include <App/FeaturePythonPyImp.h>
#include <App/PropertyStandard.h>
#include <Base/BoundBox.h>
#include <Base/Exception.h>
#include <Base/Reader.h>
#include <Base/Writer.h>
#include <BRepAdaptor_Curve.hxx>
#include <BRepBuilderAPI_Copy.hxx>
#include <BRepClass3d_ImplicitTrimIO.hxx>
#include <BRep_Tool.hxx>
#include <BRep_ImplicitTool.hxx>
#include <TopExp_Explorer.hxx>
#include <TopoDS.hxx>
#include <gp_Circ.hxx>
#include <algorithm>
#include <charconv>
#include <cmath>
#include <limits>
#include <map>
#include <cstring>

namespace
{
using Implicit::TrimOwner;

class TrimSegment final: public Data::Segment
{
public:
    TrimOwner owner;
    std::string name;
    TopoDS_Shape shape;
    std::string getName() const override
    {
        return name;
    }
};

const TopoDS_Shape& checked(const Data::Segment* segment, const TrimOwner& owner)
{
    const auto* part = dynamic_cast<const TrimSegment*>(segment);
    if (!part || !owner || part->owner != owner) {
        throw Base::ValueError("Invalid or stale native trim element");
    }
    return part->shape;
}

Base::Vector3d coordinates(const gp_Pnt& p)
{
    return Base::Vector3d(p.X(), p.Y(), p.Z());
}

using MaterialQuery = BRepClass3d_ImplicitBody::PointQuery;

MaterialQuery localQuery(const TrimOwner& owner, const gp_Pnt& p, double tolerance, int solid)
{
    if (owner->request.buildSolid) {
        return owner->body.Query(p, tolerance, solid);
    }
    MaterialQuery result;
    static_cast<BRepClass3d_ImplicitTrim::PointQuery&>(result) = owner->geometry().Query(p, tolerance);
    return result;
}

// A small bracket can collapse under a large translation even when the
// distance bound survives. Check the actual rounded world coordinates
// against the source inequalities and the identity of the interior region.
bool verifyPlacedBracket(
    const TrimOwner& owner,
    const Base::Matrix4D& placement,
    const Base::Vector3d& point,
    double tolerance,
    const MaterialQuery& local,
    Implicit::NativeRegionQuery& result
)
{
    auto inverse = placement;
    inverse.inverse();
    const double reserve = result.placementErrorBound;
    auto& query = result.classification;
    const auto strict = [&](const gp_Pnt& world, TopAbs_State side) {
        const auto w = coordinates(world);
        const auto p = inverse * w;
        const double error = reserve + (placement * p - w).Length();
        const auto q = localQuery(owner, gp_Pnt(p.x, p.y, p.z), 0., -1);
        return q.State == side && q.DistanceLowerBound > 4 * error
            && (side == TopAbs_OUT || q.Region == local.Region);
    };
    const auto verified = [&](const gp_Pnt& in, const gp_Pnt& out) {
        return in.Distance(out) > 0. && strict(in, TopAbs_IN) && strict(out, TopAbs_OUT);
    };
    if (verified(query.WitnessFirst, query.WitnessLast)) {
        return true;
    }

    // Try extending the local segment on both sides. A step may reach
    // a different component, so rerun both sign checks after placement.
    const gp_Vec through(local.Inside, local.Outside);
    const double length = through.Magnitude();
    if (!(length > 0.) || !std::isfinite(length)) {
        return false;
    }
    const auto direction = through / length;
    const gp_Pnt origin(point.x, point.y, point.z);
    const auto placed = [&](const gp_Pnt& p) {
        const auto q = placement * coordinates(p);
        return gp_Pnt(q.x, q.y, q.z);
    };
    const double limit = tolerance / 1024.;
    double step = std::min(limit, 16 * reserve);
    for (int attempt = 0; attempt < 10; ++attempt) {
        const auto in = placed(local.Inside.Translated(-direction * step));
        const auto out = placed(local.Outside.Translated(direction * step));
        const double distance = std::max(origin.Distance(in), origin.Distance(out)) + reserve;
        const double width = in.Distance(out) + 2 * reserve;
        if (distance <= tolerance && width <= tolerance / 256. && verified(in, out)) {
            query.WitnessFirst = in;
            query.WitnessLast = out;
            query.WitnessDistanceUpperBound = distance;
            query.WitnessBracketWidth = width;
            return true;
        }
        if (step >= limit) {
            break;
        }
        step = std::min(limit, 4 * step);
    }
    return false;
}

// A rigid transform can still collapse separate points after rounding.
// Include the field domain, native approximation and the displayed shape
// before exposing any placed view, subelement or conventional measure.
void requireTrimPlacement(const TrimOwner& owner, const Base::Matrix4D& frame)
{
    Implicit::detail::requireRigid(frame);
    if (!owner || frame.isUnity()) {
        return;
    }
    double lo[3], hi[3];
    BRep_ImplicitTool::Bounds(owner->field).Get(lo[0], lo[1], lo[2], hi[0], hi[1], hi[2]);
    double size = 1.;
    for (int i = 0; i < 3; ++i) {
        size += std::abs(frame[i][3]) + std::max(std::abs(lo[i]), std::abs(hi[i]));
    }
    const double reserve = 1024. * std::numeric_limits<double>::epsilon() * size;
    const auto& g = owner->geometry();
    const double cost = std::max(
        {g.TransportBound, g.SurfaceBound, g.CurveBound, owner->display.surfaceBound, owner->display.curveBound}
    );
    if (!(cost + reserve <= owner->request.limits.Boundary.Tolerance)) {
        throw Base::ValueError("Placement exceeds the native geometry tolerance budget");
    }
}

void immutable(const Base::Matrix4D& matrix)
{
    if (matrix != Base::Matrix4D()) {
        throw Base::NotImplementedError("Move the operands to change native trim geometry");
    }
}
}  // namespace

TYPESYSTEM_SOURCE(Implicit::TrimGeometry, Data::ComplexGeoData)
TYPESYSTEM_SOURCE(Implicit::PropertyNativeTrimGeometry, App::PropertyComplexGeoData)
PROPERTY_SOURCE(Implicit::NativeTrimFeature, Implicit::NativeFeatureBase)

namespace Implicit
{
TrimGeometry::TrimGeometry(const TrimGeometry& source, const char* name, const Base::Matrix4D& matrix)
    : owner(source.owner)
    , placement(matrix)
{
    if (name && *name) {
        std::unique_ptr<Data::Segment> element(source.getSubElementByName(name));
        selected = checked(element.get(), owner);
        ensureElementMap();
        setElementName(Data::IndexedName("Element", 1), source.getElementName(name).name, 0);
    }
    else {
        // ComplexGeoDataPy allows a caller to change its element map.
        // Never expose or share the property map through the wrapper.
        setElementMap(source.getElementMap());
    }
    requireTrimPlacement(owner, placement);
}

const TopoDS_Shape& TrimGeometry::topology() const
{
    if (!owner) {
        throw Base::ValueError("Native trim geometry is unavailable");
    }
    if (!selected.IsNull()) {
        return selected;
    }
    return owner->body.IsValidated() ? owner->body.Shape : owner->geometry().Boundary;
}

NativeRegionQuery TrimGeometry::classifyRegion(const Base::Vector3d& point, double tolerance) const
{
    if (!owner) {
        throw Base::ValueError("Native trim geometry is unavailable");
    }
    int solid = -1;
    if (!selected.IsNull()) {
        const auto& solids = owner->body.Solids;
        auto it = std::find_if(solids.begin(), solids.end(), [this](const auto& entry) {
            return entry.Shape.IsEqual(selected);
        });
        if (it == solids.end()) {
            throw Base::NotImplementedError("Select the complete native trim or one of its solids");
        }
        solid = int(it - solids.begin());
    }
    using State = BRepClass3d_ImplicitBox::PointState;
    MaterialQuery source;
    auto placed = detail::classifyPlaced(
        placement,
        owner->field,
        point,
        tolerance,
        [this, solid, &source](const Base::Vector3d& local, double allowed) {
            source = localQuery(owner, gp_Pnt(local.x, local.y, local.z), allowed, solid);
            NativeRegionQuery result;
            auto& query = result.classification;
            query.DistanceLowerBound = source.DistanceLowerBound;
            if (source.State == TopAbs_IN) {
                query.State = State::Inside;
            }
            else if (source.State == TopAbs_OUT) {
                query.State = State::Outside;
            }
            else if (source.State == TopAbs_ON) {
                query.State = State::NearBoundary;
                query.HasBoundaryWitness = true;
                query.WitnessFirst = source.Inside;
                query.WitnessLast = source.Outside;
                query.WitnessDistanceUpperBound = source.WitnessDistanceUpperBound;
                query.WitnessBracketWidth = source.WitnessBracketWidth;
            }
            return result;
        }
    );
    auto& classification = placed.classification;
    if (classification.HasBoundaryWitness
        && !verifyPlacedBracket(owner, placement, point, tolerance, source, placed)) {
        classification = {};
    }
    if (classification.State == State::Inside || classification.HasBoundaryWitness) {
        placed.region = source.Region;
    }
    placed.selectedSolid = solid;
    return placed;
}

std::vector<Base::Vector3d> TrimGeometry::snapPoints(
    const char* mode,
    const Base::Vector3d& cursor,
    double tolerance
) const
{
    if (!owner || selected.IsNull()) {
        throw Base::ValueError("Select a native trim subelement for snapping");
    }
    return detail::snapTopology(selected, owner->field, placement, mode, cursor, tolerance);
}

std::vector<const char*> TrimGeometry::getElementTypes() const
{
    if (!selected.IsNull()) {
        return {"Element"};
    }
    std::vector<const char*> types {"Face", "Edge", "Vertex"};
    if (owner && owner->body.IsValidated()) {
        types.push_back("Shell");
        types.push_back("Solid");
    }
    if (owner && !owner->geometry().PointContacts.empty()) {
        types.push_back("ContactVertex");
    }
    if (owner && !owner->geometry().CurveContacts.empty()) {
        types.push_back("ContactEdge");
    }
    return types;
}

unsigned long TrimGeometry::countSubElements(const char* type) const
{
    if (!owner || !type) {
        return 0;
    }
    if (!selected.IsNull()) {
        return !std::strcmp(type, "Element") ? 1 : 0;
    }
    const auto& g = owner->geometry();
    if (!std::strcmp(type, "Solid")) {
        return owner->body.Solids.size();
    }
    if (!std::strcmp(type, "Shell")) {
        return owner->body.Shells.size();
    }
    if (!std::strcmp(type, "Face")) {
        return g.Faces.size();
    }
    if (!std::strcmp(type, "Edge")) {
        return g.Edges.size();
    }
    if (!std::strcmp(type, "Vertex")) {
        return g.Vertices.size();
    }
    if (!std::strcmp(type, "ContactVertex")) {
        return g.PointContacts.size();
    }
    if (!std::strcmp(type, "ContactEdge")) {
        return g.CurveContacts.size();
    }
    return 0;
}

Data::Segment* TrimGeometry::getSubElement(const char* type, unsigned long index) const
{
    if (!index || index > countSubElements(type)) {
        throw Base::ValueError("Invalid native trim element name or index");
    }
    auto element = std::make_unique<TrimSegment>();
    element->name = std::string(type) + std::to_string(index);
    element->owner = owner;
    const auto& g = owner->geometry();
    if (!selected.IsNull()) {
        element->shape = selected;
    }
    else if (!std::strcmp(type, "Solid")) {
        element->shape = owner->body.Solids[index - 1].Shape;
    }
    else if (!std::strcmp(type, "Shell")) {
        element->shape = owner->body.Shells[index - 1].Shape;
    }
    else if (!std::strcmp(type, "Face")) {
        element->shape = g.Faces[index - 1];
    }
    else if (!std::strcmp(type, "Edge")) {
        element->shape = g.Edges[index - 1];
    }
    else if (!std::strcmp(type, "ContactVertex")) {
        element->shape = g.PointContacts[index - 1];
    }
    else if (!std::strcmp(type, "ContactEdge")) {
        element->shape = g.CurveContacts[index - 1];
    }
    else {
        element->shape = g.Vertices[index - 1];
    }
    return element.release();
}

Data::Segment* TrimGeometry::getSubElementByName(const char* name) const
{
    if (name && Data::isMappedElement(name)) {
        const auto mapped = getElementName(name);
        if (!mapped.index) {
            throw Base::ValueError("Stale native trim reference");
        }
        // A stored numeric suffix may be stale. It cannot change the
        // referenced type or provide a fallback when a name disappears.
        if (const char* suffix = std::strchr(name, '.')) {
            const char* type = mapped.index.getType();
            const auto length = std::strlen(type);
            const auto* end = name + std::strlen(name);
            ++suffix;
            if (std::strncmp(suffix, type, length) || suffix[length] == '0') {
                throw Base::ValueError("Invalid native trim reference type");
            }
            int id = 0;
            const auto parsed = std::from_chars(suffix + length, end, id);
            if (parsed.ec != std::errc() || parsed.ptr != end || id < 1) {
                throw Base::ValueError("Invalid native trim reference suffix");
            }
        }
        return getSubElement(mapped.index.getType(), mapped.index.getIndex());
    }
    if (name) {
        const auto* end = name + std::strlen(name);
        for (const char* type : getElementTypes()) {
            const auto length = std::strlen(type);
            if (std::strncmp(name, type, length) || name[length] == '0') {
                continue;
            }
            unsigned long index = 0;
            const auto parsed = std::from_chars(name + length, end, index);
            if (parsed.ec == std::errc() && parsed.ptr == end) {
                return getSubElement(type, index);
            }
        }
    }
    throw Base::ValueError("Malformed native trim subelement");
}

void TrimGeometry::appendLines(
    const TopoDS_Shape& shape,
    std::vector<Base::Vector3d>& points,
    std::vector<Line>& lines,
    double accuracy
) const
{
    const auto start = points.size();
    // This sampler reads the actual degree-one native curves. It visits
    // endpoints once by TopoDS vertex identity, including closed edges.
    detail::cylinderBoundary(shape, accuracy, points, lines);
    for (auto i = start; i < points.size(); ++i) {
        points[i] = placement * points[i];
    }
}

void TrimGeometry::getLinesFromSubElement(
    const Data::Segment* segment,
    std::vector<Base::Vector3d>& points,
    std::vector<Line>& lines
) const
{
    const auto& shape = checked(segment, owner);
    appendLines(shape, points, lines, owner->request.limits.Boundary.Tolerance);
}

bool TrimGeometry::getFirstVertexFromSubElement(const Data::Segment* segment, Base::Vector3d& point) const
{
    const auto& shape = checked(segment, owner);
    TopExp_Explorer it(shape, TopAbs_VERTEX);
    if (!it.More()) {
        return false;
    }
    point = placement * coordinates(BRep_Tool::Pnt(TopoDS::Vertex(it.Current())));
    return true;
}

void TrimGeometry::getLines(
    std::vector<Base::Vector3d>& points,
    std::vector<Line>& lines,
    double accuracy,
    uint16_t
) const
{
    appendLines(topology(), points, lines, accuracy);
}

void TrimGeometry::getPoints(
    std::vector<Base::Vector3d>& points,
    std::vector<Base::Vector3d>&,
    double,
    uint16_t
) const
{
    const auto& shape = topology();
    if (!selected.IsNull()) {
        // A selected contact can be disjoint from the retained material.
        NCollection_IndexedMap<TopoDS_Shape, TopTools_ShapeMapHasher> included;
        TopExp::MapShapes(shape, TopAbs_VERTEX, included);
        for (const auto& v : included) {
            points.push_back(placement * coordinates(BRep_Tool::Pnt(TopoDS::Vertex(v))));
        }
        return;
    }
    for (const auto& v : owner->geometry().Vertices) {
        points.push_back(placement * coordinates(BRep_Tool::Pnt(v)));
    }
}

void TrimGeometry::appendFaces(
    const TopoDS_Shape& shape,
    std::vector<Base::Vector3d>& points,
    std::vector<Base::Vector3d>* normals,
    std::vector<Facet>& faces
) const
{
    const auto type = shape.ShapeType();
    if (type != TopAbs_FACE && type != TopAbs_COMPOUND && type != TopAbs_SOLID
        && type != TopAbs_SHELL) {
        return;
    }
    NCollection_IndexedMap<TopoDS_Shape, TopTools_ShapeMapHasher> included;
    if (type != TopAbs_COMPOUND) {
        TopExp::MapShapes(shape, TopAbs_FACE, included);
    }
    const auto& g = owner->geometry();
    const auto& d = g.Preview;
    if (points.size() + 3 * d.Triangles.size() > std::numeric_limits<uint32_t>::max()) {
        throw Base::ValueError("Native trim facet index overflow");
    }
    // Ordinary facets reuse one point on both sides of each seam. The
    // per-point normal API needs distinct indices across a crease.
    std::map<std::pair<int, int>, uint32_t> perSupport;
    std::vector<uint32_t> indices(d.Nodes.size(), std::numeric_limits<uint32_t>::max());
    for (std::size_t i = 0; i < d.Triangles.size(); ++i) {
        const int face = d.TriangleFaces[i];
        if (type != TopAbs_COMPOUND && !included.Contains(g.Faces[face])) {
            continue;
        }
        std::array<uint32_t, 3> t;
        for (int j = 0; j < 3; ++j) {
            const auto node = d.Triangles[i][j];
            auto& index = normals && type != TopAbs_FACE
                ? perSupport
                      .try_emplace(
                          std::make_pair(g.Sources[face], node),
                          std::numeric_limits<uint32_t>::max()
                      )
                      .first->second
                : indices[node];
            if (index == std::numeric_limits<uint32_t>::max()) {
                index = uint32_t(points.size());
                points.push_back(placement * coordinates(d.Nodes[node]));
                if (normals) {
                    const auto& n = d.Normals[i][j];
                    Base::Vector3d v;
                    for (int k = 0; k < 3; ++k) {
                        v[k] = placement[k][0] * n.X() + placement[k][1] * n.Y()
                            + placement[k][2] * n.Z();
                    }
                    normals->push_back(v);
                }
            }
            t[j] = index;
        }
        faces.push_back({t[0], t[1], t[2]});
    }
}

void TrimGeometry::getFacesFromSubElement(
    const Data::Segment* segment,
    std::vector<Base::Vector3d>& points,
    std::vector<Base::Vector3d>& normals,
    std::vector<Facet>& faces
) const
{
    appendFaces(checked(segment, owner), points, &normals, faces);
}

void TrimGeometry::getFaces(
    std::vector<Base::Vector3d>& points,
    std::vector<Facet>& faces,
    double accuracy,
    uint16_t
) const
{
    const auto& shape = topology();
    if (!std::isfinite(accuracy) || accuracy <= 0 || accuracy < owner->geometry().SurfaceBound) {
        throw Base::ValueError("Rebuild native trim with a smaller geometric tolerance first");
    }
    appendFaces(shape, points, nullptr, faces);
}

Base::BoundBox3d TrimGeometry::getBoundBox() const
{
    Base::BoundBox3d box;
    if (!owner) {
        return box;
    }
    const auto& g = owner->geometry();
    const auto includeCircle = [&](const TopoDS_Edge& edge) {
        const auto circle = BRepAdaptor_Curve(edge).Circle();
        const auto center = placement * coordinates(circle.Location());
        const auto r = circle.Radius();
        const Base::Vector3d extent(r, r, r);
        box.Add(center - extent);
        box.Add(center + extent);
    };
    if (selected.IsNull()) {
        for (const auto& p : g.Preview.Nodes) {
            box.Add(placement * coordinates(p));
        }
        for (const auto& p : g.PointContacts) {
            box.Add(placement * coordinates(BRep_Tool::Pnt(p)));
        }
        for (const auto& edge : g.CurveContacts) {
            includeCircle(edge);
        }
    }
    else if (
        selected.ShapeType() == TopAbs_FACE || selected.ShapeType() == TopAbs_SOLID
        || selected.ShapeType() == TopAbs_SHELL
    ) {
        NCollection_IndexedMap<TopoDS_Shape, TopTools_ShapeMapHasher> included;
        TopExp::MapShapes(selected, TopAbs_FACE, included);
        for (std::size_t i = 0; i < g.Preview.Triangles.size(); ++i) {
            if (included.Contains(g.Faces[g.Preview.TriangleFaces[i]])) {
                for (int id : g.Preview.Triangles[i]) {
                    box.Add(placement * coordinates(g.Preview.Nodes[id]));
                }
            }
        }
    }
    else if (selected.ShapeType() == TopAbs_VERTEX) {
        box.Add(placement * coordinates(BRep_Tool::Pnt(TopoDS::Vertex(selected))));
        return box;
    }
    else {
        for (const auto& edge : g.CurveContacts) {
            if (edge.IsSame(selected)) {
                includeCircle(edge);
                return box;
            }
        }
        std::vector<Base::Vector3d> points;
        std::vector<Line> lines;
        getLines(points, lines, owner->request.limits.Boundary.Tolerance);
        for (const auto& p : points) {
            box.Add(p);
        }
        return box;
    }
    if (box.IsValid()) {
        box.Enlarge(g.SurfaceBound);
    }
    return box;
}

void TrimGeometry::setTransform(const Base::Matrix4D& matrix)
{
    immutable(matrix);
}

Base::Matrix4D TrimGeometry::getTransform() const
{
    return {};
}

void TrimGeometry::transformGeometry(const Base::Matrix4D& matrix)
{
    immutable(matrix);
}

void TrimGeometry::Save(Base::Writer&) const
{
    throw Base::NotImplementedError("Persist the native trim feature and its linked operands");
}

void TrimGeometry::Restore(Base::XMLReader&)
{
    throw Base::NotImplementedError("Recompute the native trim feature from its operands");
}

unsigned int TrimGeometry::getMemSize() const
{
    if (!owner) {
        return sizeof(*this);
    }
    const auto& mesh = owner->geometry().Preview;
    return sizeof(*this) + owner->request.solid.size() + owner->request.field.size()
        + owner->body.Solids.size() * sizeof(BRepClass3d_ImplicitBody::Solid)
        + owner->body.Shells.size() * sizeof(BRepClass3d_ImplicitBody::Shell)
        + owner->body.RegionCells * 2 * sizeof(int)
        + mesh.Nodes.size() * (sizeof(gp_Pnt) + sizeof(std::array<float, 3>))
        + mesh.Triangles.size() * (sizeof(mesh.Triangles[0]) + sizeof(mesh.Normals[0]) + sizeof(int));
}

void PropertyNativeTrimGeometry::setValue(TrimOwner owner)
{
    replace(std::move(owner), {});
}

void PropertyNativeTrimGeometry::replace(TrimOwner owner, TrimRecord record)
{
    if (data.owner == owner && archive == record) {
        return;
    }
    auto names = trimElementMap(owner);
    aboutToSetValue();
    data.owner = std::move(owner);
    archive = std::move(record);
    data.resetElementMap(std::move(names));
    hasSetValue();
}

const Data::ComplexGeoData* PropertyNativeTrimGeometry::getComplexData() const
{
    return &data;
}

void PropertyNativeTrimGeometry::setTransform(const Base::Matrix4D& matrix)
{
    data.setTransform(matrix);
}

Base::Matrix4D PropertyNativeTrimGeometry::getTransform() const
{
    return data.getTransform();
}

void PropertyNativeTrimGeometry::transformGeometry(const Base::Matrix4D& matrix)
{
    data.transformGeometry(matrix);
}

Base::BoundBox3d PropertyNativeTrimGeometry::getBoundingBox() const
{
    return data.getBoundBox();
}

PyObject* PropertyNativeTrimGeometry::getPyObject()
{
    if (!data.owner) {
        Py_RETURN_NONE;
    }
    auto snapshot = std::make_unique<TrimGeometry>(data, nullptr, Base::Matrix4D());
    auto wrapper = new Data::ComplexGeoDataPy(snapshot.get());
    snapshot.release();
    return wrapper;
}

void PropertyNativeTrimGeometry::setPyObject(PyObject* object)
{
    if (object == Py_None) {
        setValue(nullptr);
        return;
    }
    const auto source = Bindings::readTrim(object);
    if (!source) {
        throw Py::Exception();
    }
    setValue(source);
}

App::Property* PropertyNativeTrimGeometry::Copy() const
{
    auto copy = std::make_unique<PropertyNativeTrimGeometry>();
    copy->data.owner = data.owner;
    copy->archive = archive;
    copy->data.setElementMap(data.getElementMap());
    return copy.release();
}

void PropertyNativeTrimGeometry::Paste(const App::Property& from)
{
    const auto* source = dynamic_cast<const PropertyNativeTrimGeometry*>(&from);
    if (!source) {
        throw Base::TypeError("Incompatible native trim property");
    }
    replace(source->value(), source->archive);
}

void PropertyNativeTrimGeometry::Save(Base::Writer& writer) const
{
    writer.Stream() << writer.ind() << "<NativeTrim schema=\"2\"";
    if (archive && archive->bytes.empty()) {
        writer.Stream() << " damaged=\"1\"/>\n";
    }
    else if (!data.owner && !archive) {
        writer.Stream() << " empty=\"1\"/>\n";
    }
    else if (writer.isForceXML()) {
        writer.Stream() << " inline=\"1\">\n";
        writeNative(writer.beginCharStream(Base::CharStreamFormat::Base64Encoded));
        writer.endCharStream() << writer.ind() << "</NativeTrim>\n";
    }
    else {
        writer.Stream() << " file=\"" << writer.addFile(getFileName(".nativetrim").c_str(), this)
                        << "\"/>\n";
    }
}

void PropertyNativeTrimGeometry::Restore(Base::XMLReader& reader)
{
    // A missing archive in an FCStd file must never look like an earlier
    // recipe-only file. For restorePropertyContent leave the existing value
    // alone until the replacement has been fully decoded.
    awaitingArchive = false;
    auto* obj = dynamic_cast<App::DocumentObject*>(getContainer());
    if (obj && obj->isRestoring()) {
        replace({}, std::make_shared<NativeTrimRecord>());
    }
    reader.readElement("NativeTrim");
    if (!reader.hasAttribute("schema") && reader.getAttribute<int>("recompute", 0) == 1) {
        setValue(nullptr);
        return;
    }
    if (reader.getAttribute<int>("schema", 0) != 2) {
        throw Base::RestoreError("Unsupported native trim property schema");
    }
    const bool empty = reader.getAttribute<int>("empty", 0) != 0;
    const bool inXml = reader.getAttribute<int>("inline", 0) != 0;
    if (reader.hasAttribute("damaged")
        || int(empty) + int(inXml) + int(reader.hasAttribute("file")) != 1) {
        throw Base::RestoreError("Missing or conflicting native trim data");
    }
    if (empty) {
        setValue(nullptr);
    }
    else if (inXml) {
        auto& input = reader.beginCharStream(Base::CharStreamFormat::Base64Encoded);
        TrimRecord record;
        try {
            record = readNative(input);
        }
        catch (...) {
            reader.endCharStream();
            throw;
        }
        reader.endCharStream();
        replace({}, std::move(record));
    }
    else {
        const auto file = reader.getAttribute<std::string>("file");
        if (file.empty()) {
            throw Base::RestoreError("Missing native trim file name");
        }
        awaitingArchive = true;
        reader.addFile(file.c_str(), this);
    }
}

void PropertyNativeTrimGeometry::SaveDocFile(Base::Writer& writer) const
{
    writeNative(writer.Stream());
}

void PropertyNativeTrimGeometry::RestoreDocFile(Base::Reader& reader)
{
    auto record = readNative(reader);
    awaitingArchive = false;
    replace({}, std::move(record));
}

void PropertyNativeTrimGeometry::restoreFinished()
{
    if (awaitingArchive) {
        awaitingArchive = false;
        throw Base::RestoreError("Missing or damaged native trim topology");
    }
}

void PropertyNativeTrimGeometry::writeNative(std::ostream& out) const
{
    if (archive && !archive->bytes.empty()) {
        out.write(archive->bytes.data(), std::streamsize(archive->bytes.size()));
        if (!out) {
            throw Base::ValueError("Could not save checked native trim data");
        }
        return;
    }
    if (!data.owner) {
        throw Base::ValueError("No native trim topology to save");
    }
    const auto& owner = *data.owner;
    try {
        BRepClass3d_ImplicitTrimIO::Write(owner.field, owner.request.operation, owner.body, out);
    }
    catch (const Standard_Failure& error) {
        throw Base::ValueError(error.what());
    }
}

TrimRecord PropertyNativeTrimGeometry::readNative(std::istream& input)
{
    auto record = std::make_shared<NativeTrimRecord>();
    BRepClass3d_ImplicitTrimIO::Snapshot graph;
    try {
        record->bytes = BRepClass3d_ImplicitTrimIO::Read(input, graph);
    }
    catch (const Standard_Failure& error) {
        throw Base::RestoreError(error.what());
    }
    const auto& body = graph.Topology;
    record->material = graph.Material;
    record->faces = body.Boundary.Faces.size();
    record->edges = body.Boundary.Edges.size();
    record->vertices = body.Boundary.Vertices.size();
    record->solids = body.Solids.size();
    record->shells = body.Shells.size();
    return record;
}

unsigned int PropertyNativeTrimGeometry::getMemSize() const
{
    return data.getMemSize() + (archive ? archive->bytes.size() : 0);
}

NativeTrimFeature::NativeTrimFeature()
{
    ADD_PROPERTY_TYPE(
        Geometry,
        (nullptr),
        "Native trim",
        App::Prop_Output,
        "Native field-backed boundary or solids verified against the live operands"
    );
}

const App::PropertyComplexGeoData* NativeTrimFeature::getPropertyOfGeometry() const
{
    return &Geometry;
}

#ifdef IMPLICIT_WITH_PART_BRIDGE
TopoDS_Shape NativeTrimFeature::copyForMeasure(const char* element, const Base::Matrix4D& frame) const
{
    const auto& owner = Geometry.value();
    if (!owner || !element || !*element) {
        return {};
    }
    requireTrimPlacement(owner, frame);
    std::unique_ptr<Data::Segment> segment(Geometry.geometry().getSubElementByName(element));
    const auto& shape = checked(segment.get(), owner);
    if (shape.ShapeType() != TopAbs_EDGE && shape.ShapeType() != TopAbs_VERTEX
        && (shape.ShapeType() != TopAbs_FACE || BRep_Tool::IsImplicit(TopoDS::Face(shape)))) {
        return {};
    }

    // Expose an independent conventional measurement target. Neither a
    // mixed shell nor a field face may ever reach a UV-only algorithm.
    auto copy = BRepBuilderAPI_Copy(shape, true, false).Shape();
    if (!frame.isUnity()) {
        gp_Trsf transform;
        transform.SetValues(
            frame[0][0],
            frame[0][1],
            frame[0][2],
            frame[0][3],
            frame[1][0],
            frame[1][1],
            frame[1][2],
            frame[1][3],
            frame[2][0],
            frame[2][1],
            frame[2][2],
            frame[2][3]
        );
        copy.Move(TopLoc_Location(transform));
    }
    return copy;
}
#endif

App::ElementNamePair NativeTrimFeature::getElementName(const char* name, ElementNameType type) const
{
    // A missing owner cannot tell us whether an element was deleted. This
    // includes a file saved mid-build, where restore flags are already clear
    // when the link is updated and no archive was available. Preserve the
    // PropertyLinkSub shadow until a checked graph (even an empty one) can
    // resolve it. getSubObject still refuses access while unavailable.
    if (type == Export && !Geometry.value() && name && Data::isMappedElement(name)) {
        return {"", Data::oldElementName(name)};
    }
    return App::GeoFeature::getElementName(name, type);
}

bool NativeTrimFeature::mustWaitForInputs()
{
    // An editable gyroid is both a field recipe and a live native result.
    // Wait for that result even if the field equation did not change. A
    // reduced work limit could still invalidate it. Include whole links.
    for (const auto* input : getOutList()) {
        const auto* source = dynamic_cast<const NativeTrimFeature*>(input->getLinkedObject(true));
        if (source && source->getDocument() == getDocument()
            && (!source->isValid() || !source->Geometry.value())) {
            return true;
        }
    }
    return false;
}

void NativeTrimFeature::onRecomputeDeferred()
{
    clearFailedGeometry();
    if (auto* status = dynamic_cast<App::PropertyString*>(getPropertyByName("BackendStatus"))) {
        status->setValue("Waiting for native geometry");
    }
}

void NativeTrimFeature::clearFailedGeometry()
{
    // A damaged record stays blocked until explicitly repaired. A cancelled
    // requalification may reuse its pending record on the next recompute.
    if (Geometry.value()) {
        Geometry.setValue(nullptr);
    }
}

App::DocumentObjectExecReturn* NativeTrimFeature::execute()
{
    // FeaturePython calls this fallback when the recipe explicitly reports
    // failure or is unavailable. Never leave a successful, empty feature.
    clearFailedGeometry();
    const auto* status = dynamic_cast<const App::PropertyString*>(getPropertyByName("BackendStatus"));
    if (status && *status->getValue()) {
        return new App::DocumentObjectExecReturn(status->getValue());
    }
    return new App::DocumentObjectExecReturn("Native trim recipe is unavailable");
}

App::DocumentObject* NativeTrimFeature::getSubObject(
    const char* name,
    PyObject** pyObject,
    Base::Matrix4D* matrix,
    bool transform,
    int depth
) const
{
    const auto& owner = Geometry.value();
    if (!name || !*name) {
        Base::Matrix4D placed = matrix ? *matrix : Base::Matrix4D();
        auto* object = App::GeoFeature::getSubObject(name, pyObject, &placed, transform, depth);
        if (object == this && pyObject && !*pyObject && owner) {
            auto geometry = std::make_unique<TrimGeometry>(Geometry.geometry(), nullptr, placed);
            *pyObject = new Data::ComplexGeoDataPy(geometry.get());
            geometry.release();
        }
        if (matrix) {
            *matrix = placed;
        }
        return object;
    }
    if (std::strchr(name, '.') && !Data::isMappedElement(name)) {
        return App::GeoFeature::getSubObject(name, pyObject, matrix, transform, depth);
    }
    if (!owner) {
        return nullptr;
    }
    Base::Matrix4D placed = matrix ? *matrix : Base::Matrix4D();
    if (transform) {
        placed *= Placement.getValue().toMatrix();
    }
    try {
        auto element = std::make_unique<TrimGeometry>(Geometry.geometry(), name, placed);
        if (pyObject) {
            *pyObject = new Data::ComplexGeoDataPy(element.get());
            element.release();
        }
    }
    catch (const Base::ValueError&) {
        return nullptr;
    }
    if (matrix) {
        *matrix = placed;
    }
    return const_cast<NativeTrimFeature*>(this);
}
}  // namespace Implicit

namespace App
{
PROPERTY_SOURCE_TEMPLATE(Implicit::NativeTrimFeaturePython, Implicit::NativeTrimFeature)
template<>
PyObject* Implicit::NativeTrimFeaturePython::getPyObject()
{
    if (PythonObject.is(Py::_None())) {
        PythonObject = Py::Object(new FeaturePythonPyT<GeoFeaturePy>(this), true);
    }
    return Py::new_reference_to(PythonObject);
}
template class ImplicitExport FeaturePythonT<Implicit::NativeTrimFeature>;
}  // namespace App

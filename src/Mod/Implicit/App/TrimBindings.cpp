// SPDX-License-Identifier: LGPL-2.1-or-later
#include "NativeBindings.h"
#include "TrimCapsule.h"
#include "CylinderBoundary.h"
#include <BRepAdaptor_Curve.hxx>
#include <BRep_Builder.hxx>
#include <BRep_ImplicitIO.hxx>
#include <BRep_ImplicitSphereOps.hxx>
#include <BRep_ImplicitTool.hxx>
#include <BRep_Tool.hxx>
#include <BRepBuilderAPI_Copy.hxx>
#include <BinTools.hxx>
#include <Geom_ImplicitSphere.hxx>
#include <NCollection_IndexedMap.hxx>
#include <TopExp.hxx>
#include <TopExp_Explorer.hxx>
#include <TopTools_ShapeMapHasher.hxx>
#include <TopoDS.hxx>
#include <gp_Circ.hxx>
#include <set>
#include <sstream>

#ifdef IMPLICIT_WITH_PART_BRIDGE
# include <Mod/Part/App/PartPyCXX.h>
# include <Mod/Part/App/TopoShape.h>
#endif

namespace Implicit::Bindings
{
namespace
{
using Trim = BRepClass3d_ImplicitTrim;
using Spheres = BRep_ImplicitSphereOps;
using ShapeMap = NCollection_IndexedMap<TopoDS_Shape, TopTools_ShapeMapHasher>;

PyObject* conventionalCopy(const TopoDS_Shape& shape)
{
#ifdef IMPLICIT_WITH_PART_BRIDGE
    // Part wrappers are mutable. A returned edge, vertex or conventional
    // face must not provide a back door into the shared result.
    BRepBuilderAPI_Copy copy(shape, true, false);
    return Py::new_reference_to(Part::shape2pyshape(copy.Shape()));
#else
    (void)shape;
    throw Standard_NotImplemented("Conventional trim elements require the Part module");
#endif
}

template<typename Item>
PyObject* sequence(std::size_t count, Item item)
{
    Object result(PyList_New(Py_ssize_t(count)));
    if (!result) {
        return nullptr;
    }
    for (std::size_t i = 0; i < count; ++i) {
        auto* entry = item(i);
        if (!entry) {
            return nullptr;
        }
        PyList_SET_ITEM(result.get(), Py_ssize_t(i), entry);
    }
    return result.release();
}

PyObject* numbers(const std::vector<int>& values, int offset)
{
    return sequence(values.size(), [&](std::size_t i) { return PyLong_FromLong(values[i] + offset); });
}

PyObject* pairs(const std::vector<std::array<int, 2>>& values, int offset)
{
    return sequence(values.size(), [&](std::size_t i) {
        return Py_BuildValue("(ii)", values[i][0] + offset, values[i][1] + offset);
    });
}

PyObject* boundedSphere(PyObject* args)
{
    PyObject *center, *minimum, *maximum;
    double radius, tolerance = .1;
    gp_Pnt p, low, high;
    if (!PyArg_ParseTuple(args, "OdOO|d", &center, &radius, &minimum, &maximum, &tolerance)
        || !point(center, p) || !point(minimum, low) || !point(maximum, high)) {
        return nullptr;
    }
    TopoDS_Face face;
    BRep_Builder().MakeImplicitFace(
        face,
        new Geom_ImplicitSphere(p, radius),
        low,
        high,
        TopLoc_Location(),
        tolerance
    );
    return ownFace(face);
}

PyObject* placedFace(PyObject* args)
{
    PyObject *object, *matrix;
    if (!PyArg_ParseTuple(args, "OO", &object, &matrix)) {
        return nullptr;
    }
    const auto* face = getFace(object);
    if (!face) {
        return nullptr;
    }
    Object sequence(PySequence_Fast(matrix, "Expected a row-major 4x4 transformation"));
    if (!sequence || PySequence_Fast_GET_SIZE(sequence.get()) != 16) {
        throw Standard_DomainError("Expected 16 placement coefficients");
    }
    std::array<double, 16> a;
    for (int i = 0; i < 16; ++i) {
        a[i] = PyFloat_AsDouble(PySequence_Fast_GET_ITEM(sequence.get(), i));
        if (PyErr_Occurred()) {
            return nullptr;
        }
        if (!std::isfinite(a[i]) || (i >= 12 && a[i] != (i == 15 ? 1. : 0.))) {
            throw Standard_DomainError("Expected a finite affine transformation");
        }
    }
    const double scale = std::hypot(a[0], a[4], a[8]);
    if (scale < 1.e-10 || scale > 1.e10) {
        throw Standard_DomainError("Field scale outside supported range");
    }
    for (int i = 0; i < 3; ++i) {
        for (int j = i; j < 3; ++j) {
            const double product = (a[i] * a[j] + a[4 + i] * a[4 + j] + a[8 + i] * a[8 + j])
                / (scale * scale);
            if (!(std::abs(product - (i == j ? 1. : 0.)) <= 1.e-12)) {
                throw Standard_DomainError("Field placement contains shear or nonuniform scale");
            }
        }
    }
    gp_Trsf transform;
    transform.SetValues(a[0], a[1], a[2], a[3], a[4], a[5], a[6], a[7], a[8], a[9], a[10], a[11]);
    // Only primitive fields can be located with scale. Trimmed wires have
    // dimensional tolerances and require rebuilding from located operands.
    std::ostringstream snapshot;
    BRep_ImplicitIO::Write(*face, snapshot);
    TopoDS_Face result = *face;
    result.Location(TopLoc_Location(transform) * face->Location(), false);
    BRep_ImplicitTool::Bounds(result);
    return ownFace(result);
}

PyObject* sphereContact(PyObject* args)
{
    PyObject *a, *b;
    const char* operation = nullptr;
    if (!PyArg_ParseTuple(args, "OO|s", &a, &b, &operation)) {
        return nullptr;
    }
    const auto* left = getFace(a);
    const auto* right = getFace(b);
    if (!left || !right) {
        return nullptr;
    }
    const auto contact = Spheres::ClassifyContact(*left, *right);
    constexpr const char* kinds[] = {
        "separate",
        "contained",
        "crossing",
        "external_tangent",
        "internal_tangent",
        "coincident",
        "ambiguous"
    };
    const char* kind = kinds[int(contact)];
    if (!operation) {
        return PyUnicode_FromString(kind);
    }
    const std::string name(operation);
    if (name != "common" && name != "cut" && name != "fuse") {
        throw Standard_DomainError("Expected common, cut or fuse");
    }
    const auto op = name == "common" ? Spheres::Operation::Common
        : name == "cut"              ? Spheres::Operation::Cut
                                     : Spheres::Operation::Fuse;
    const auto r = Spheres::TangentBoolean(*left, *right, op);
    Object result(Py_BuildValue(
        "{s:s,s:(ddd)}",
        "contact",
        kind,
        "point",
        BRep_Tool::Pnt(r.ContactPoint).X(),
        BRep_Tool::Pnt(r.ContactPoint).Y(),
        BRep_Tool::Pnt(r.ContactPoint).Z()
    ));
    if (!result || !set(result.get(), "vertex", conventionalCopy(r.ContactPoint))
        || !set(
            result.get(),
            "faces",
            sequence(r.Region.Faces.size(), [&](std::size_t i) { return ownFace(r.Region.Faces[i]); })
        )
        || !set(result.get(), "sources", numbers(r.Region.Sources, 0))) {
        return nullptr;
    }
    return result.release();
}

// Only our own immutable, triangle-free snapshots can reach the binary
// reader. Text B-Rep export rounds doubles, including placement coefficients.
constexpr const char* carrierName = "ImplicitOCCT.TrimCarrier.v1";

PyObject* freezeCarrier(PyObject* args)
{
#ifdef IMPLICIT_WITH_PART_BRIDGE
    PyObject* object;
    if (!PyArg_ParseTuple(args, "O!", &Part::TopoShapePy::Type, &object)) {
        return nullptr;
    }
    const auto& shape = static_cast<Part::TopoShapePy*>(object)->getTopoShapePtr()->getShape();
    if (shape.IsNull() || shape.ShapeType() != TopAbs_SOLID) {
        throw Standard_DomainError("Expected one Part solid");
    }
    for (TopExp_Explorer it(shape, TopAbs_FACE); it.More(); it.Next()) {
        if (BRep_Tool::IsImplicit(TopoDS::Face(it.Current()))) {
            throw Standard_DomainError("Expected a conventional Part solid");
        }
    }
    // Tessellation toggles OCCT's Checked/Modified cache bits even if the
    // surface definition is unchanged. Canonicalize only private topology.
    // Keep an assembly placement separate. Copying in world coordinates
    // can round a lattice corner before matching the two input locations.
    BRepBuilderAPI_Copy copy(shape.Located(TopLoc_Location()), true, false);
    auto snapshot = copy.Shape();
    snapshot.Location(shape.Location(), false);
    ShapeMap all;
    TopExp::MapShapes(snapshot, all);
    for (int i = 1; i <= all.Extent(); ++i) {
        auto item = all(i);
        item.Modified(false);
        item.Checked(false);
    }
    std::ostringstream stream(std::ios::out | std::ios::binary);
    BinTools::Write(snapshot, stream, false, false, BinTools_FormatVersion_CURRENT);
    auto bytes = std::make_unique<std::string>(stream.str());
    if (!stream || bytes->empty() || bytes->size() > 4 * 1024 * 1024) {
        throw Standard_DomainError("Expected a solid record up to 4 MiB");
    }
    PyObject* capsule = PyCapsule_New(bytes.get(), carrierName, [](PyObject* c) {
        delete static_cast<std::string*>(PyCapsule_GetPointer(c, carrierName));
    });
    if (capsule) {
        bytes.release();
    }
    return capsule;
#else
    (void)args;
    throw Standard_NotImplemented("Native solid trimming requires the Part module");
#endif
}

const std::string& carrierBytes(PyObject* object)
{
    if (!PyCapsule_IsValid(object, carrierName)) {
        throw Standard_DomainError("Expected an immutable carrier snapshot");
    }
    return *static_cast<const std::string*>(PyCapsule_GetPointer(object, carrierName));
}

bool readCarriers(PyObject* object, NativeTrimRequest& request)
{
    if (!PyTuple_Check(object)) {
        request.solid = carrierBytes(object);
        return true;
    }
    PyObject *base, *tool;
    const char* operation;
    if (!PyArg_ParseTuple(object, "OOsd", &base, &tool, &operation, &request.priorAllowance)) {
        return false;
    }
    request.solid = carrierBytes(base);
    request.tool = carrierBytes(tool);
    request.carrierOperation = operation;
    return true;
}

PyObject* carrierSignature(const NativeTrimRequest& request)
{
    Object base(PyBytes_FromStringAndSize(request.solid.data(), Py_ssize_t(request.solid.size())));
    if (!base || request.tool.empty()) {
        return base.release();
    }
    Object tool(PyBytes_FromStringAndSize(request.tool.data(), Py_ssize_t(request.tool.size())));
    if (!tool) {
        return nullptr;
    }
    return Py_BuildValue(
        "(OOsd)",
        base.get(),
        tool.get(),
        request.carrierOperation.c_str(),
        request.priorAllowance
    );
}

PyObject* carrierRecord(PyObject* args)
{
    PyObject* object;
    if (!PyArg_ParseTuple(args, "O", &object)) {
        return nullptr;
    }
    NativeTrimRequest request;
    return readCarriers(object, request) ? carrierSignature(request) : nullptr;
}

// A request owns the exact field and carrier records observed by the caller.
// Neither a Part shape wrapper nor a live document reaches the native worker.
template<bool Async>
PyObject* buildTrim(PyObject* args)
{
    PyObject *face, *solid, *first, *shared;
    PyObject *options = nullptr, *record = nullptr;
    const char* operation;
    NativeTrimRequest trim;
    int cells, triangles, cover;
    int volumeCells = 0, contactTests = 0;
    auto& settings = trim.limits.Boundary;
    if (!PyArg_ParseTuple(
            args,
            "OOsO!diiiiO!|OO",
            &face,
            &solid,
            &operation,
            &PyBool_Type,
            &first,
            &settings.Tolerance,
            &settings.MaximumDepth,
            &cells,
            &triangles,
            &cover,
            &PyBool_Type,
            &shared,
            &options,
            &record
        )) {
        return nullptr;
    }
    const auto* field = getFace(face);
    if (!field) {
        return nullptr;
    }
    const std::string name(operation);
    if (name != "common" && name != "cut") {
        throw Standard_DomainError("Expected common or cut");
    }
    trim.sharedPlacement = shared == Py_True;
    if (record) {
        if (!PyCapsule_IsValid(record, recordName)) {
            throw Standard_DomainError("Expected a checked native trim archive");
        }
        trim.archive = *static_cast<const TrimRecord*>(PyCapsule_GetPointer(record, recordName));
    }
    trim.buildSolid = options && !(record && options == Py_None);
    if (trim.buildSolid) {
        if (!PyTuple_Check(options)) {
            throw Standard_DomainError("Expected native solid settings");
        }
        if (
            !PyArg_ParseTuple(options, "dii", &trim.limits.VolumeTolerance, &volumeCells, &contactTests)
        ) {
            return nullptr;
        }
        trim.limits.MaximumVolumeCells = std::size_t(volumeCells);
        trim.limits.MaximumContactTests = std::size_t(contactTests);
    }
    trim.operation = name == "common" ? Trim::Operation::Common : Trim::Operation::Cut;
    trim.fieldFirst = first == Py_True;
    settings.MaximumCells = std::size_t(cells);
    settings.MaximumTriangles = std::size_t(triangles);
    settings.MaximumCoverCells = std::size_t(cover);
    std::ostringstream primitive;
    BRep_ImplicitIO::Write(*field, primitive);
    trim.field = primitive.str();
    if (!readCarriers(solid, trim)) {
        return nullptr;
    }
    trim.validate();
    if constexpr (Async) {
        NativeSolidRequest request;
        request.trim = std::move(trim);
        return ownNativeJob(std::move(request));
    }
    TrimOwner owner;
    {
        struct Release
        {
            PyThreadState* state = PyEval_SaveThread();
            ~Release()
            {
                PyEval_RestoreThread(state);
            }
        } release;
        owner = buildNativeTrim(trim);
    }
    return ownTrim(owner);
}

PyObject* takeTrim(PyObject* args)
{
    const auto job = readSolidJob(args);
    if (!job) {
        return nullptr;
    }
    if (!job->isTrimJob()) {
        PyErr_SetString(PyExc_TypeError, "Expected a native trim job");
        return nullptr;
    }
    return ownTrim(job->take()->trim);
}

const char* materialState(TopAbs_State state)
{
    switch (state) {
        case TopAbs_IN:
            return "inside";
        case TopAbs_OUT:
            return "outside";
        case TopAbs_ON:
            return "boundary";
        default:
            return "unresolved";
    }
}

PyObject* queryTrimSolid(PyObject* args)
{
    PyObject *object, *position;
    double tolerance = .1;
    int solid = 0;
    gp_Pnt p;
    if (!PyArg_ParseTuple(args, "OO|di", &object, &position, &tolerance, &solid)
        || !point(position, p)) {
        return nullptr;
    }
    const auto owner = readTrim(object);
    if (!owner) {
        return nullptr;
    }
    if (!owner->body.IsValidated()) {
        throw Standard_DomainError("Build a qualified native body before querying solids");
    }
    if (solid < 0) {
        throw Standard_DomainError("Use zero for the union or a one-based solid number");
    }
    const auto query = owner->body.Query(p, tolerance, solid - 1);
    Object result(Py_BuildValue(
        "{s:s,s:i,s:d}",
        "state",
        materialState(query.State),
        "region",
        query.Region + 1,
        "distance_lower_bound",
        query.DistanceLowerBound
    ));
    if (!result) {
        return nullptr;
    }
    if (
        query.State == TopAbs_ON
        && (!set(result.get(), "inside", xyz(query.Inside.XYZ()))
            || !set(result.get(), "outside", xyz(query.Outside.XYZ()))
            || !set(result.get(), "witness_width", PyFloat_FromDouble(query.WitnessBracketWidth))
            || !set(result.get(), "witness_distance", PyFloat_FromDouble(query.WitnessDistanceUpperBound)))
    ) {
        return nullptr;
    }
    return result.release();
}

bool describeBody(PyObject* result, const BRepClass3d_ImplicitBody::Result& body)
{
    // Empty regularized material is a valid result but never a Solid.
    if (!set(result, "material_validated", PyBool_FromLong(body.IsValidated()))
        || !set(result, "solid_validated", PyBool_FromLong(body.IsValidated() && !body.Solids.empty()))
        || !set(result, "solid_generic_occt_supported", PyBool_FromLong(false))
        || !set(result, "solid_count", PyLong_FromSize_t(body.Solids.size()))
        || !set(result, "shell_count", PyLong_FromSize_t(body.Shells.size()))) {
        return false;
    }
    if (!body.IsValidated()) {
        return true;
    }
    const auto shell = [&](std::size_t i) -> PyObject* {
        const auto& s = body.Shells[i];
        Object record(Py_BuildValue(
            "{s:i,s:i,s:O,s:O,s:i,s:n}",
            "region",
            s.Region + 1,
            "parent",
            s.Parent + 1,
            "closed",
            s.Shape.Closed() ? Py_True : Py_False,
            "cavity",
            s.Cavity ? Py_True : Py_False,
            "euler",
            s.Euler,
            "triangle_count",
            Py_ssize_t(s.Triangles)
        ));
        if (!record || !set(record.get(), "faces", numbers(s.Faces, 1))) {
            return nullptr;
        }
        return record.release();
    };
    const auto solid = [&](std::size_t i) -> PyObject* {
        const auto& s = body.Solids[i];
        Object record(Py_BuildValue(
            "{s:s,s:d,s:d,s:d}",
            "shape_type",
            s.Shape.ShapeType() == TopAbs_SOLID ? "Solid" : "Unknown",
            "volume_lower",
            s.VolumeLower,
            "volume_upper",
            s.VolumeUpper,
            "clearance",
            s.Clearance
        ));
        if (!record || !set(record.get(), "shells", numbers(s.Shells, 1))
            || !set(record.get(), "interior", xyz(s.Interior.XYZ()))) {
            return nullptr;
        }
        return record.release();
    };
    return set(result, "shells", sequence(body.Shells.size(), shell))
        && set(result, "solids", sequence(body.Solids.size(), solid))
        && set(result, "volume_lower", PyFloat_FromDouble(body.VolumeLower))
        && set(result, "volume_upper", PyFloat_FromDouble(body.VolumeUpper))
        && set(result, "volume_tolerance", PyFloat_FromDouble(body.VolumeTolerance))
        && set(result, "volume_cells", PyLong_FromSize_t(body.VolumeCells))
        && set(result, "region_cells", PyLong_FromSize_t(body.RegionCells))
        && set(result, "face_witnesses", PyLong_FromSize_t(body.FaceWitnesses))
        && set(result, "seam_segments", PyLong_FromSize_t(body.SeamSegments))
        && set(result, "maximum_tolerance", PyFloat_FromDouble(body.MaxTolerance))
        && set(result, "maximum_pcurve_deviation", PyFloat_FromDouble(body.MaxPCurveDeviation))
        && set(result, "native_contact_tests", PyLong_FromSize_t(body.ContactTests))
        && set(result, "native_contact_pairs", PyLong_FromSize_t(body.ContactPairs));
}

PyObject* classifyTrim(PyObject* args)
{
    PyObject *object, *position;
    double tolerance = .1;
    gp_Pnt p;
    if (!PyArg_ParseTuple(args, "OO|d", &object, &position, &tolerance) || !point(position, p)) {
        return nullptr;
    }
    const auto owner = readTrim(object);
    if (!owner) {
        return nullptr;
    }
    return PyUnicode_FromString(materialState(owner->geometry().Classify(p, tolerance)));
}

PyObject* inspectTrim(PyObject* args)
{
    PyObject* object;
    if (!PyArg_ParseTuple(args, "O", &object)) {
        return nullptr;
    }
    const auto owner = readTrim(object);
    if (!owner) {
        return nullptr;
    }
    const auto& g = owner->geometry();
    const auto& upload = owner->display;
    const auto& request = owner->request;
    const auto& settings = request.limits.Boundary;
    Object result(Py_BuildValue(
        "{s:s,s:O,s:d,s:d,s:d,s:d,s:d,s:d,s:d,s:i}",
        "operation",
        request.operation == Trim::Operation::Common ? "common" : "cut",
        "field_first",
        request.fieldFirst ? Py_True : Py_False,
        "tolerance",
        settings.Tolerance,
        "transport_bound",
        g.TransportBound,
        "native_curve_bound",
        g.CurveBound,
        "native_surface_bound",
        g.SurfaceBound,
        "curve_bound",
        upload.curveBound,
        "surface_bound",
        upload.surfaceBound,
        "upload_bound",
        upload.roundoff,
        "finest_level",
        g.FinestLevel
    ));
    if (!result) {
        return nullptr;
    }
    const auto count = [&](const char* key, std::size_t n) {
        return set(result.get(), key, PyLong_FromSize_t(n));
    };
    if (!describeBody(result.get(), owner->body)
        || !set(result.get(), "periodic_gyroid", PyBool_FromLong(g.UsedPeriodicGyroid))
        || !count("cells", g.Cells)
        || !count("leaves", g.Leaves) || !count("face_count", g.Faces.size())
        || !count("edge_count", g.Edges.size()) || !count("vertex_count", g.Vertices.size())
        || !count("triangle_count", g.Preview.Triangles.size())
        || !count("contact_tests", upload.tests) || !count("contact_pairs", upload.pairs)
        || !count("curve_contact_count", g.CurveContacts.size())
        || !set(result.get(), "carrier_allowance", PyFloat_FromDouble(owner->carrierAllowance))
        || !set(result.get(), "minimum_transversality", PyFloat_FromDouble(g.MinimumTransversality))
        || !set(result.get(), "sources", numbers(g.Sources, 1))
        || !set(result.get(), "components", numbers(g.FaceComponents, 1))
        || !set(result.get(), "regions", numbers(g.FaceRegions, 1))
        || !set(result.get(), "edge_faces", pairs(g.EdgeFaces, 1))
        || !set(result.get(), "edge_vertices", pairs(owner->edgeVertices, 0))
        || !set(
            result.get(),
            "chart_edges",
            sequence(
                g.ChartEdges.size(),
                [&](std::size_t i) { return PyBool_FromLong(g.ChartEdges[i]); }
            )
        )
        || !set(
            result.get(),
            "point_contacts",
            sequence(
                g.PointContacts.size(),
                [&](std::size_t i) {
                    const auto& v = g.PointContacts[i];
                    const auto p = BRep_Tool::Pnt(v);
                    int vertex = 0;
                    for (std::size_t j = 0; j < g.Vertices.size(); ++j) {
                        if (v.IsSame(g.Vertices[j])) {
                            vertex = int(j + 1);
                            break;
                        }
                    }
                    return Py_BuildValue("{s:(ddd),s:i}", "point", p.X(), p.Y(), p.Z(), "vertex", vertex);
                }
            )
        )
        || !set(result.get(), "vertices", sequence(g.Vertices.size(), [&](std::size_t i) {
                    return xyz(BRep_Tool::Pnt(g.Vertices[i]).XYZ());
                }))) {
        return nullptr;
    }
    return result.release();
}

PyObject* trimSupport(PyObject* args)
{
#ifdef IMPLICIT_WITH_PART_BRIDGE
    PyObject* object;
    if (!PyArg_ParseTuple(args, "O", &object)) {
        return nullptr;
    }
    const auto owner = readTrim(object);
    if (!owner) {
        return nullptr;
    }
    if (!owner->body.IsValidated() || owner->body.Solids.empty()) {
        throw Standard_DomainError("Requalify the complete native material before composition");
    }
    // Return the conventional SUPPORT of the original equation. This can
    // be a previous Boolean result. Never expose the mixed body as a Part.
    BRepBuilderAPI_Copy copy(owner->solid.Located(TopLoc_Location()), true, false);
    auto shape = copy.Shape();
    shape.Location(owner->solid.Location(), false);
    return Py::new_reference_to(Part::shape2pyshape(shape));
#else
    (void)args;
    throw Standard_NotImplemented("Conventional trim carriers require the Part module");
#endif
}

PyObject* sameTrim(PyObject* args)
{
    PyObject *first, *second;
    if (!PyArg_ParseTuple(args, "OO", &first, &second)) {
        return nullptr;
    }
    const auto a = readTrim(first);
    if (!a) {
        return nullptr;
    }
    const auto b = readTrim(second);
    if (!b) {
        return nullptr;
    }
    return PyBool_FromLong(a == b);
}

// Keep a non-owning handle to a published array. The document's undo
// history or another reader determines the lifetime of the actual result.
using WeakTrim = std::weak_ptr<const NativeTrim>;
constexpr const char* weakTrimName = "ImplicitOCCT.WeakTrim.v1";

PyObject* weakTrim(PyObject* args)
{
    PyObject* object;
    if (!PyArg_ParseTuple(args, "O", &object)) {
        return nullptr;
    }
    const auto owner = readTrim(object);
    if (!owner) {
        return nullptr;
    }
    if (!owner->geometry().UsedPeriodicGyroid) {
        Py_RETURN_NONE;
    }
    auto handle = std::make_unique<WeakTrim>(owner);
    auto* capsule = PyCapsule_New(handle.get(), weakTrimName, [](PyObject* item) {
        delete static_cast<WeakTrim*>(PyCapsule_GetPointer(item, weakTrimName));
    });
    if (capsule) {
        handle.release();
    }
    return capsule;
}

PyObject* lockTrim(PyObject* args)
{
    PyObject* object;
    if (!PyArg_ParseTuple(args, "O", &object)) {
        return nullptr;
    }
    auto* handle = static_cast<WeakTrim*>(PyCapsule_GetPointer(object, weakTrimName));
    return handle ? ownTrim(handle->lock()) : nullptr;
}

PyObject* trimInputs(PyObject* args)
{
    PyObject* object;
    if (!PyArg_ParseTuple(args, "O", &object)) {
        return nullptr;
    }
    const auto owner = readTrim(object);
    if (!owner) {
        return nullptr;
    }
    const auto& request = owner->request;
    const auto& s = request.limits.Boundary;
    Object record(carrierSignature(request));
    if (!record) {
        return nullptr;
    }
    // Keep the ten-item boundary recipe stable. Only a solid request
    // carries the extra tuple of independent bulk and contact limits.
    return Py_BuildValue(
        request.buildSolid ? "(sOsOdiiiiO(dii))" : "(sOsOdiiiiO)",
        request.field.c_str(),
        record.get(),
        request.operation == Trim::Operation::Common ? "common" : "cut",
        request.fieldFirst ? Py_True : Py_False,
        s.Tolerance,
        s.MaximumDepth,
        int(s.MaximumCells),
        int(s.MaximumTriangles),
        int(s.MaximumCoverCells),
        request.sharedPlacement ? Py_True : Py_False,
        request.limits.VolumeTolerance,
        int(request.limits.MaximumVolumeCells),
        int(request.limits.MaximumContactTests)
    );
}

PyObject* trimFace(PyObject* args)
{
    PyObject* object;
    int index;
    if (!PyArg_ParseTuple(args, "Oi", &object, &index)) {
        return nullptr;
    }
    const auto owner = readTrim(object);
    if (!owner) {
        return nullptr;
    }
    const auto& g = owner->geometry();
    if (index < 1 || std::size_t(index) > g.Faces.size()) {
        throw Standard_DomainError("Native trim face index outside 1..face_count");
    }
    const auto& f = g.Faces[index - 1];
    if (BRep_Tool::IsImplicit(f)) {
        return ownFace(f);
    }
    return conventionalCopy(f);
}

template<TopAbs_ShapeEnum Kind, bool Contact = false>
PyObject* trimElement(PyObject* args)
{
    PyObject* object;
    int index;
    if (!PyArg_ParseTuple(args, "Oi", &object, &index)) {
        return nullptr;
    }
    const auto owner = readTrim(object);
    if (!owner) {
        return nullptr;
    }
    const auto& g = owner->geometry();
    if constexpr (Kind == TopAbs_EDGE) {
        const auto& edges = Contact ? g.CurveContacts : g.Edges;
        if (index >= 1 && std::size_t(index) <= edges.size()) {
            return conventionalCopy(edges[index - 1]);
        }
    }
    else {
        const auto& vertices = Contact ? g.PointContacts : g.Vertices;
        if (index >= 1 && std::size_t(index) <= vertices.size()) {
            return conventionalCopy(vertices[index - 1]);
        }
    }
    throw Standard_DomainError("Native trim element index outside result");
}

PyObject* trimHistory(PyObject* args)
{
    PyObject* object;
    const char* type;
    int index;
    if (!PyArg_ParseTuple(args, "Osi", &object, &type, &index)) {
        return nullptr;
    }
    const auto owner = readTrim(object);
    if (!owner) {
        return nullptr;
    }
    const std::string kind(type);
    const auto& g = owner->geometry();
    TopoDS_Shape original;
    if (kind == "Field" && index == 1) {
        original = owner->field;
    }
    else {
        const auto shapeType = kind == "Face" ? TopAbs_FACE
            : kind == "Edge"                  ? TopAbs_EDGE
            : kind == "Vertex"                ? TopAbs_VERTEX
                                              : TopAbs_SHAPE;
        if (shapeType == TopAbs_SHAPE) {
            throw Standard_DomainError("Expected Field, Face, Edge or Vertex");
        }
        ShapeMap map;
        TopExp::MapShapes(owner->solid, shapeType, map);
        if (index < 1 || index > map.Extent()) {
            throw Standard_DomainError("Source subelement index is out of range");
        }
        original = map(index);
    }
    Object modified(PyList_New(0)), generated(PyList_New(0));
    if (!modified || !generated) {
        return nullptr;
    }
    const auto record = [&](const auto& shapes, const char* prefix) {
        for (std::size_t i = 0; i < shapes.size(); ++i) {
            const bool changed = g.History->Modified(original).Contains(shapes[i]);
            const bool added = g.History->Generated(original).Contains(shapes[i]);
            if (changed || added) {
                Object name(PyUnicode_FromFormat("%s%d", prefix, int(i + 1)));
                if (!name || (changed && PyList_Append(modified.get(), name.get()) < 0)
                    || (added && PyList_Append(generated.get(), name.get()) < 0)) {
                    return false;
                }
            }
        }
        return true;
    };
    if (!record(g.Faces, "Face") || !record(g.Edges, "Edge") || !record(g.Vertices, "Vertex")) {
        return nullptr;
    }
    const auto contactIds = [&](const auto& items) {
        std::vector<int> ids;
        for (std::size_t i = 0; i < items.size(); ++i) {
            if (g.History->Generated(original).Contains(items[i])) {
                ids.push_back(int(i + 1));
            }
        }
        return numbers(ids, 0);
    };
    Object points(contactIds(g.PointContacts)), curves(contactIds(g.CurveContacts));
    if (!points || !curves) {
        return nullptr;
    }
    return Py_BuildValue(
        "{s:O,s:O,s:O,s:O,s:O}",
        "removed",
        g.History->IsRemoved(original) ? Py_True : Py_False,
        "modified",
        modified.get(),
        "generated",
        generated.get(),
        "contacts",
        points.get(),
        "curve_contacts",
        curves.get()
    );
}

// An annotation can be the only trace of a regularized intersection.
// Keep it out of the triangle cache and give its line deflection and
// binary32 upload their own length bound, even for an empty boundary.
PyObject* trimContactDisplay(PyObject* args)
{
    PyObject* object;
    if (!PyArg_ParseTuple(args, "O", &object)) {
        return nullptr;
    }
    const auto owner = readTrim(object);
    if (!owner) {
        return nullptr;
    }
    const auto& g = owner->geometry();
    const double tolerance = owner->request.limits.Boundary.Tolerance;
    std::vector<Base::Vector3d> points;
    std::vector<std::vector<int>> curves;
    for (const auto& vertex : g.PointContacts) {
        const auto p = BRep_Tool::Pnt(vertex);
        points.emplace_back(p.X(), p.Y(), p.Z());
    }
    double deflection = 0;
    for (const auto& edge : g.CurveContacts) {
        const double radius = BRepAdaptor_Curve(edge).Circle().Radius();
        const double accuracy = std::min(tolerance * .5, radius / 2048);
        std::vector<Data::ComplexGeoData::Line> lines;
        std::vector<std::vector<uint32_t>> indices;
        detail::cylinderBoundary(edge, accuracy, points, lines, &indices);
        if (indices.size() != 1 || indices[0].size() < 4 || indices[0].front() != indices[0].back()
            || points.size() > 1000000) {
            throw Standard_DomainError("Invalid or oversized native trim contact circle");
        }
        curves.emplace_back(indices[0].begin(), indices[0].end());
        deflection = std::max(deflection, accuracy);
    }
    auto origin = owner->display.origin;
    if (g.Faces.empty() && !points.empty()) {
        for (int j = 0; j < 3; ++j) {
            origin[j] = float(points.front()[j]);
        }
    }
    double roundoff = 0;
    std::set<std::array<float, 3>> used;
    Object coords(sequence(points.size(), [&](std::size_t i) {
        const auto& p = points[i];
        Base::Vector3d world;
        std::array<float, 3> q;
        for (int j = 0; j < 3; ++j) {
            q[j] = float(p[j] - origin[j]);
            world[j] = double(origin[j]) + q[j];
        }
        const double error = (world - p).Length()
            + 64 * std::numeric_limits<double>::epsilon() * (1 + p.Length() + world.Length());
        if (!std::isfinite(error) || !used.insert(q).second || error + deflection > tolerance) {
            throw Standard_DomainError("Insufficient display precision for native trim contacts");
        }
        roundoff = std::max(roundoff, error);
        return Py_BuildValue("(ddd)", q[0], q[1], q[2]);
    }));
    if (!coords) {
        return nullptr;
    }
    Object result(Py_BuildValue(
        "{s:(ddd),s:O,s:d}",
        "origin",
        origin[0],
        origin[1],
        origin[2],
        "points",
        coords.get(),
        "bound",
        deflection + roundoff
    ));
    if (!result || !set(result.get(), "curves", sequence(curves.size(), [&](std::size_t i) {
                            return numbers(curves[i], 0);
                        }))) {
        return nullptr;
    }
    return result.release();
}

PyObject* trimDisplay(PyObject* args)
{
    PyObject* object;
    int surface = 1;
    if (!PyArg_ParseTuple(args, "O|p", &object, &surface)) {
        return nullptr;
    }
    const auto owner = readTrim(object);
    if (!owner) {
        return nullptr;
    }
    const auto& g = owner->geometry();
    const auto& mesh = g.Preview;
    const auto& upload = owner->display;
    const auto& o = upload.origin;
    Object result(Py_BuildValue("{s:(ddd)}", "origin", o[0], o[1], o[2]));
    if (!result || !set(result.get(), "vertices", numbers(mesh.VertexNodes, 0))
        || !set(result.get(), "edges", sequence(mesh.EdgeNodes.size(), [&](std::size_t i) {
                    return numbers(mesh.EdgeNodes[i], 0);
                }))) {
        return nullptr;
    }
    // The GUI copies the large surface arrays directly to Coin. Keep the
    // complete ordinary Python data available for headless use and inspection.
    if (!surface) {
        return result.release();
    }
    if (!set(result.get(), "points", sequence(upload.points.size(), [&](std::size_t i) {
                 const auto& p = upload.points[i];
                 return Py_BuildValue("(ddd)", p[0], p[1], p[2]);
             }))) {
        return nullptr;
    }
    const auto indexed = Implicit::indexTrimSurface(g);
    // Both Coin index arrays visit each shared vertex many times. Keep the
    // Python lists independent, but share the immutable integers within this
    // one upload. Crease normals can outnumber positions.
    Object ids(sequence(mesh.Nodes.size(), [](std::size_t i) { return PyLong_FromSize_t(i); }));
    if (!ids) {
        return nullptr;
    }
    const auto indicesFor = [&](const std::vector<int>& values) {
        return sequence(values.size(), [&](std::size_t i) {
            const int index = values[i];
            if (index < 0 || std::size_t(index) >= mesh.Nodes.size()) {
                return PyLong_FromLong(index);
            }
            return Py_NewRef(PyList_GET_ITEM(ids.get(), index));
        });
    };
    Object faces(sequence(indexed.faces.size(), [&](std::size_t f) -> PyObject* {
        const auto& face = indexed.faces[f];
        Object a(indicesFor(face.points)), b(indicesFor(face.normals));
        return a && b ? PyTuple_Pack(2, a.get(), b.get()) : nullptr;
    }));
    if (!faces || !set(result.get(), "faces", faces.release())
        || !set(result.get(), "normals", sequence(indexed.normals.size(), [&](std::size_t i) {
                    return xyz(indexed.normals[i].XYZ());
                }))) {
        return nullptr;
    }
    return result.release();
}
}  // namespace

PyMethodDef TrimMethods[] = {
    {"bounded_sphere", checked<boundedSphere>, METH_VARARGS, "Sphere field in an explicit domain."},
    {"placed_field", checked<placedFace>, METH_VARARGS, "Apply a similarity to a primitive field."},
    {"freeze_carrier",
     checked<freezeCarrier>,
     METH_VARARGS,
     "Freeze conventional geometry without display data."},
    {"carrier_record", checked<carrierRecord>, METH_VARARGS, "Return the bytes of a frozen carrier."},
    {"trim_edge", checked<trimElement<TopAbs_EDGE>>, METH_VARARGS, "Copy a one-based native trim edge."},
    {"trim_vertex",
     checked<trimElement<TopAbs_VERTEX>>,
     METH_VARARGS,
     "Copy a one-based native trim vertex."},
    {"trim_contact_vertex",
     checked<trimElement<TopAbs_VERTEX, true>>,
     METH_VARARGS,
     "Copy a one-based analytic contact point, including isolated contacts."},
    {"trim_contact_display",
     checked<trimContactDisplay>,
     METH_VARARGS,
     "Sample contact annotations with their separate binary32 upload and chord error bound."},
    {"trim_contact_edge",
     checked<trimElement<TopAbs_EDGE, true>>,
     METH_VARARGS,
     "Copy a one-based tangent circle, separate from the retained boundaries."},
    {"sphere_contact",
     checked<sphereContact>,
     METH_VARARGS,
     "Classify contact or compute a regularized tangent sphere operation."},
    {"native_trim", checked<buildTrim<false>>, METH_VARARGS, "Build a native mixed boundary."},
    {"start_trim_job",
     checked<buildTrim<true>>,
     METH_VARARGS,
     "Build a private mixed boundary on the worker."},
    {"take_trim_job", checked<takeTrim>, METH_VARARGS, "Consume a native trim job once."},
    {"classify_trim",
     checked<classifyTrim>,
     METH_VARARGS,
     "Query retained material in world coordinates."},
    {"query_trim_solid",
     checked<queryTrimSolid>,
     METH_VARARGS,
     "Classify material in a validated body or one of its native solids."},
    {"inspect_trim",
     checked<inspectTrim>,
     METH_VARARGS,
     "Return native incidence, labels and error bounds."},
    {"trim_support",
     checked<trimSupport>,
     METH_VARARGS,
     "Copy only the conventional carrier used to qualify the material."},
    {"trim_inputs", checked<trimInputs>, METH_VARARGS, "Return the source records and numeric settings."},
    {"same_trim", checked<sameTrim>, METH_VARARGS, "Compare immutable native construction owners."},
    {"_weak_trim", checked<weakTrim>, METH_VARARGS, "Borrow a periodic result without retaining it."},
    {"_lock_trim", checked<lockTrim>, METH_VARARGS, "Return a live borrowed result or None."},
    {"trim_face", checked<trimFace>, METH_VARARGS, "Get an implicit face or a conventional B-Rep record."},
    {"trim_history", checked<trimHistory>, METH_VARARGS, "Map a source to native result subelements."},
    {"trim_display",
     checked<trimDisplay>,
     METH_VARARGS,
     "Get transient viewport buffers. Pass False as the second argument for wire data only."},
    {nullptr, nullptr, 0, nullptr}
};
}  // namespace Implicit::Bindings

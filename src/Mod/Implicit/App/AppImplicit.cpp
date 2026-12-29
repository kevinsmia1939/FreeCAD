// SPDX-License-Identifier: LGPL-2.1-or-later

#include <App/DocumentObjectPy.h>
#include <Base/Interpreter.h>
#include <Base/Exception.h>
#include <Base/PyObjectBase.h>
#include <cmath>
#include <atomic>
#include <vector>

#include "Feature.h"
#include "FieldGraph.h"
#include "SurfaceMesh.h"
#include "PropertyBuildFeedback.h"
#ifdef IMPLICIT_WITH_NATIVE_GEOMETRY
# include "NativeGeometry.h"
# include "TrimGeometry.h"
# ifdef IMPLICIT_WITH_PART_BRIDGE
#  include "NativeReference.h"
# endif
# include "TrimCapsule.h"
# include "CylinderGeometry.h"
# include "CylinderPreview.h"
# include "NativeSolidJob.h"
# include <App/ComplexGeoDataPy.h>
#endif

namespace Implicit
{

namespace
{

#ifdef IMPLICIT_WITH_NATIVE_GEOMETRY
constexpr const char* cylinderJobName = "ImplicitOCCT.NativeSolidJob.v1";
constexpr const char* cylinderSolidName = "ImplicitOCCT.QualifiedStoredCylinder.v1";
using CylinderJobPtr = std::shared_ptr<NativeSolidJob>;
void deleteCylinderJob(PyObject* capsule)
{
    auto* owner = static_cast<CylinderJobPtr*>(PyCapsule_GetPointer(capsule,cylinderJobName));
    if (owner) { (*owner)->cancel(); delete owner; }
}
void deleteCylinderSolid(PyObject* capsule)
{
    delete static_cast<BRepClass3d_ImplicitCylinderIO::Solid*>(PyCapsule_GetPointer(capsule,cylinderSolidName));
}
#endif

constexpr const char* cancellationName = "Implicit.CancellationToken";

std::atomic_bool* cancellationFromPython(PyObject* object)
{
    auto* token = static_cast<std::atomic_bool*>(PyCapsule_GetPointer(object, cancellationName));
    if (!token) {
        throw Py::Exception();
    }
    return token;
}

void deleteCancellation(PyObject* capsule)
{
    delete static_cast<std::atomic_bool*>(PyCapsule_GetPointer(capsule, cancellationName));
}

Feature* featureFromPython(PyObject* object)
{
    if (!PyObject_TypeCheck(object, &App::DocumentObjectPy::Type)) {
        throw Py::TypeError("expected an Implicit::Feature document object");
    }
    auto* documentObject = static_cast<App::DocumentObjectPy*>(object)->getDocumentObjectPtr();
    auto* feature = freecad_cast<Feature*>(documentObject);
    if (!feature) {
        throw Py::TypeError("expected an Implicit::Feature document object");
    }
    return feature;
}

Base::Vector3d vectorFromTuple(const Py::Tuple& args, Py_ssize_t offset)
{
    double coordinates[3];
    for (Py_ssize_t axis = 0; axis < 3; ++axis) {
        coordinates[axis] = PyFloat_AsDouble(args[offset + axis].ptr());
        if (PyErr_Occurred()) {
            throw Py::Exception();
        }
    }
    return Base::Vector3d(coordinates[0], coordinates[1], coordinates[2]);
}

Py::Tuple vectorToPython(const Base::Vector3d& point)
{
    Py::Tuple tuple(3);
    tuple[0] = Py::Float(point.x);
    tuple[1] = Py::Float(point.y);
    tuple[2] = Py::Float(point.z);
    return tuple;
}

}  // namespace

class Module: public Py::ExtensionModule<Module>
{
public:
    Module()
        : Py::ExtensionModule<Module>("Implicit")
    {
#ifdef IMPLICIT_WITH_NATIVE_GEOMETRY
        add_varargs_method(
            "snapNative",
            &Module::snapNative,
            "snapNative(selectedNativeGeometry, mode, cursor, coordinateTolerance=.1) -> points "
            "on stored topology; Near faces use restricted local projection, not global nearest search"
        );
        add_varargs_method(
            "intersectNative",
            &Module::intersectNative,
            "intersectNative(selectedTrimFace, first, last, coordinateTolerance=.1) -> "
            "ordered transverse snap candidates on a finite line segment"
        );
        add_varargs_method(
            "nativeGeometry",
            &Module::nativeGeometry,
            "nativeGeometry(feature) -> owned native ComplexGeoData snapshot; local coordinates"
        );
        add_varargs_method(
            "nativeTrimStatus",
            &Module::nativeTrimStatus,
            "nativeTrimStatus(feature) -> topology source, representation and verified state"
        );
        add_varargs_method(
            "_pendingTrim",
            &Module::pendingTrim,
            "_pendingTrim(feature) -> checked topology for private requalification"
        );
        add_varargs_method("cylinderPreview", &Module::cylinderPreview,
            "cylinderPreview(feature, resolution=16) -> transient preview with distance/contact results");
        add_varargs_method("submitCylinderJob", &Module::submitCylinderJob,
            "submitCylinderJob(featureOrRecord, resolution=16) -> shared native job handle");
        add_varargs_method("takeCylinderJob", &Module::takeCylinderJob,
            "takeCylinderJob(job) -> private qualified geometry, preview and input fingerprint");
        add_varargs_method(
            "classifyNative",
            &Module::classifyNative,
            "classifyNative(nativeGeometryOrTrimSolid, point, distanceTolerance=.1) -> conservative "
            "region query in geometry coordinates"
        );
#endif
        add_varargs_method(
            "evaluate",
            &Module::evaluate,
            "evaluate(feature, x, y, z) -> scalar field value"
        );
        add_varargs_method(
            "evaluateBatch",
            &Module::evaluateBatch,
            "evaluateBatch(feature, points) -> scalar values in feature-local coordinates"
        );
        add_varargs_method("gradient", &Module::gradient, "gradient(feature, x, y, z) -> (dx, dy, dz)");
        add_varargs_method(
            "sampleChart",
            &Module::sampleChart,
            "sampleChart(feature, seed, width, height, depth, pointCount=9, raySamples=128, "
            "distanceTolerance=1e-9, minimumAlignment=0.2, cancellationToken=None) -> local height "
            "chart"
        );
        add_varargs_method(
            "project",
            &Module::project,
            "project(feature, point, distanceTolerance=1e-7, fieldTolerance=1e-9, "
            "maxIterations=64, gradientStep=1e-5) -> local stationary projection diagnostics"
        );
        add_varargs_method(
            "inspectTessellation",
            &Module::inspectTessellation,
            "inspectTessellation(feature, resolution=24, adaptive=False) -> sampled mesh quality "
            "report"
        );
        add_varargs_method(
            "tessellateControlled",
            &Module::tessellateControlled,
            "tessellateControlled(feature, fieldTolerance, minResolution=8, maxResolution=64, "
            "cancellationToken=None) -> mesh, triangle field bound and refinement history"
        );
        add_varargs_method(
            "intersectRay",
            &Module::intersectRay,
            "intersectRay(feature, origin, direction, minDistance, maxDistance, samples=512, "
            "distanceTolerance=1e-7) -> local sampled root dictionaries; direction is normalized"
        );
        add_varargs_method(
            "bounds",
            &Module::bounds,
            "bounds(feature) -> effective local domain (minimum, maximum)"
        );
        add_varargs_method(
            "classify",
            &Module::classify,
            "classify(feature, x, y, z) -> 'inside', 'surface', or 'outside'"
        );
        add_varargs_method(
            "setFieldGraph",
            &Module::setFieldGraph,
            "setFieldGraph(feature, json) -> canonical JSON"
        );
        add_varargs_method(
            "getFieldGraph",
            &Module::getFieldGraph,
            "getFieldGraph(feature) -> canonical JSON, or an empty string"
        );
        add_varargs_method(
            "validateFieldGraph",
            &Module::validateFieldGraph,
            "validateFieldGraph(json) -> canonical JSON"
        );
        add_varargs_method(
            "tessellate",
            &Module::tessellate,
            "tessellate(feature, resolution=24) -> local vertices, normals, triangles, sample_count"
        );
        add_varargs_method(
            "tessellateAdaptive",
            &Module::tessellateAdaptive,
            "tessellateAdaptive(feature, resolution=32) -> mesh with conservative block pruning"
        );
        add_varargs_method(
            "newCancellationToken",
            &Module::newCancellationToken,
            "newCancellationToken() -> one-shot thread-safe extraction token"
        );
        add_varargs_method(
            "cancel",
            &Module::cancel,
            "cancel(token) -> request cancellation of extraction using token"
        );
        add_varargs_method(
            "isCancelled",
            &Module::isCancelled,
            "isCancelled(token) -> current one-shot cancellation state"
        );
        initialize("Native implicit geometry primitives for FreeCAD.");
    }

private:
#ifdef IMPLICIT_WITH_NATIVE_GEOMETRY
    Py::Object snapNative(const Py::Tuple& args)
    {
        PyObject* object = nullptr;
        const char* mode = nullptr;
        Base::Vector3d cursor;
        double tolerance = .1;
        if (!PyArg_ParseTuple(args.ptr(), "O!s(ddd)|d", &Data::ComplexGeoDataPy::Type, &object,
                             &mode, &cursor.x, &cursor.y, &cursor.z, &tolerance)) {
            throw Py::Exception();
        }
        const auto* data = static_cast<Data::ComplexGeoDataPy*>(object)->getComplexGeoDataPtr();
        const auto* geometry = dynamic_cast<const NativeElementGeometry*>(data);
        const auto* trim = dynamic_cast<const TrimGeometry*>(data);
        if (!geometry && !trim) {
            throw Py::TypeError("Native snapping requires an owned selected native subelement");
        }
        try {
            Py::List result;
            const auto points = trim ? trim->snapPoints(mode, cursor, tolerance)
                                     : geometry->snapPoints(mode, cursor, tolerance);
            for (const auto& point : points) {
                result.append(vectorToPython(point));
            }
            return result;
        }
        catch (const Base::Exception& error) {
            throw Py::ValueError(error.what());
        }
    }
    Py::Object intersectNative(const Py::Tuple& args)
    {
        PyObject* object = nullptr;
        Base::Vector3d first;
        Base::Vector3d last;
        double tolerance = .1;
        if (!PyArg_ParseTuple(
                args.ptr(),
                "O!(ddd)(ddd)|d",
                &Data::ComplexGeoDataPy::Type,
                &object,
                &first.x,
                &first.y,
                &first.z,
                &last.x,
                &last.y,
                &last.z,
                &tolerance
            )) {
            throw Py::Exception();
        }
        const auto* data = static_cast<Data::ComplexGeoDataPy*>(object)->getComplexGeoDataPtr();
        const auto* trim = dynamic_cast<const TrimGeometry*>(data);
        if (!trim) {
            throw Py::TypeError("A selected native trim face is required");
        }
        try {
            Py::List result;
            for (const auto& point : trim->intersections(first, last, tolerance)) {
                result.append(vectorToPython(point));
            }
            return result;
        }
        catch (const Base::Exception& error) {
            throw Py::ValueError(error.what());
        }
        catch (const Standard_Failure& error) {
            throw Py::RuntimeError(error.what());
        }
    }

    Py::Object classifyNative(const Py::Tuple& args)
    {
        PyObject* object = nullptr;
        Base::Vector3d point;
        double tolerance = .1;
        if (!PyArg_ParseTuple(
                args.ptr(),
                "O!(ddd)|d",
                &Data::ComplexGeoDataPy::Type,
                &object,
                &point.x,
                &point.y,
                &point.z,
                &tolerance
            )) {
            throw Py::Exception();
        }
        const auto* snapshot = static_cast<Data::ComplexGeoDataPy*>(object)->getComplexGeoDataPtr();
        const auto* geometry = dynamic_cast<const NativeGeometry*>(snapshot);
        const auto* trim = dynamic_cast<const TrimGeometry*>(snapshot);
        if (!geometry && !trim) {
            throw Py::TypeError("Expected whole native mixed geometry");
        }
        NativeRegionQuery result;
        try {
            result = trim ? trim->classifyRegion(point, tolerance)
                          : geometry->classifyRegion(point, tolerance);
        }
        catch (const Base::NotImplementedError& error) {
            PyErr_SetString(PyExc_NotImplementedError, error.what());
            throw Py::Exception();
        }
        catch (const Base::ValueError& error) {
            throw Py::ValueError(error.what());
        }
        const auto& query = result.classification;
        using State = BRepClass3d_ImplicitBox::PointState;
        const char* state = query.State == State::Inside ? "inside"
            : query.State == State::Outside              ? "outside"
            : query.State == State::NearBoundary         ? "near_boundary"
                                                         : "unresolved";
        Py::Dict data;
        data["state"] = Py::String(state);
        data["distance_lower_bound"] = Py::Float(query.DistanceLowerBound);
        data["distance_tolerance"] = Py::Float(tolerance);
        data["placement_error_bound"] = Py::Float(result.placementErrorBound);
        data["placement_resolved"] = Py::Boolean(result.placementResolved);
        data["has_boundary_witness"] = Py::Boolean(query.HasBoundaryWitness);
        if (trim) {
            const auto& body = trim->owner->body;
            const bool validated = body.IsValidated();
            data["material_validated"] = Py::Boolean(validated);
            data["solid_validated"] = Py::Boolean(validated && !body.Solids.empty());
            data["selected_solid"] = Py::Long(result.selectedSolid + 1);
            data["region"] = Py::Long(result.region + 1);
        }
        else {
            data["solid_validated"] = Py::Boolean(geometry->solids && geometry->solids->Validated);
            if (geometry->solidKind) {
                data["region_scope"] = Py::String("authoritative source union, not individual SolidN");
            }
        }
        if (query.HasBoundaryWitness) {
            data["witness_first"] = vectorToPython(
                Base::Vector3d(query.WitnessFirst.X(), query.WitnessFirst.Y(), query.WitnessFirst.Z())
            );
            data["witness_last"] = vectorToPython(
                Base::Vector3d(query.WitnessLast.X(), query.WitnessLast.Y(), query.WitnessLast.Z())
            );
            data["witness_distance_upper_bound"] = Py::Float(query.WitnessDistanceUpperBound);
            data["witness_bracket_width"] = Py::Float(query.WitnessBracketWidth);
        }
        return data;
    }
    Py::Object cylinderPreview(const Py::Tuple& args)
    {
        PyObject* object=nullptr;
        int resolution=16;
        if (!PyArg_ParseTuple(args.ptr(),"O!|i",&App::DocumentObjectPy::Type,&object,&resolution)) throw Py::Exception();
        auto* owner=static_cast<App::DocumentObjectPy*>(object)->getDocumentObjectPtr();
        auto* property=dynamic_cast<PropertyNativeCylinderGeometry*>(owner->getPropertyByName("Geometry"));
        if (!property || !property->ready()) throw Py::ValueError("Expected qualified cylinder document geometry");
        const auto* geometry=static_cast<const CylinderGeometry*>(property->getComplexData());
        CylinderPreview preview;
        try { preview=buildCylinderPreview(*geometry->qualified,unsigned(resolution)); }
        catch (const Base::Exception& error) { throw Py::ValueError(error.what()); }
        catch (const Standard_Failure& error) { throw Py::RuntimeError(error.what()); }
        return cylinderPreviewReport(preview,geometry->qualified->Source.Boundary.Bound);
    }
    Py::Object cylinderPreviewReport(const CylinderPreview& preview, double boundaryAllowance)
    {
        Py::Dict report;
        Py::List points,triangles,faces,normals,edges;
        for (const auto& point:preview.points) points.append(vectorToPython(point));
        for (const auto& normal:preview.cornerNormals) normals.append(vectorToPython(normal));
        for (const auto& triangle:preview.triangles) {
            Py::Tuple value(3);
            for (int i=0;i<3;++i) value[i]=Py::Long(static_cast<unsigned long>(triangle[size_t(i)]));
            triangles.append(value);
        }
        for (auto face:preview.faces) faces.append(Py::Long(static_cast<unsigned long>(face)));
        for (const auto& edge:preview.edges) {
            Py::List value; for (auto index:edge) value.append(Py::Long(static_cast<unsigned long>(index))); edges.append(value);
        }
        report["points"]=points; report["triangles"]=triangles; report["native_faces"]=faces;
        report["corner_normals"]=normals; report["native_edges"]=edges;
        report["native_vertex_count"]=Py::Long(static_cast<unsigned long>(preview.nativeVertices));
        report["source_geometry_verified"]=Py::Boolean(true);
        report["mesh_incidence_verified"]=Py::Boolean(true);
        report["surface_distance_verified"]=Py::Boolean(preview.surfaceDistanceVerified());
        report["surface_distance_bound"]=Py::Float(preview.surfaceDistanceVerified()
            ? std::max({preview.fieldTriangleDistanceBound,preview.sheetReverseDistanceBound,
                        preview.capDiskDistanceBound,preview.sideDistanceBound}) : 0.);
        report["triangle_contacts_verified"]=Py::Boolean(preview.contactsVerified);
        report["contact_pairs"]=Py::Long(preview.contactPairs);
        report["contact_bounds_tests"]=Py::Long(preview.contactBoundsTests);
        report["contact_reason"]=Py::String(preview.contactReason);
        report["field_triangle_distance_verified"]=Py::Boolean(preview.fieldTriangleDistanceVerified);
        report["field_triangle_distance_bound"]=Py::Float(preview.fieldTriangleDistanceBound);
        report["field_triangles_checked"]=Py::Long(preview.fieldTrianglesChecked);
        report["field_triangle_reason"]=Py::String(preview.fieldTriangleReason);
        report["field_triangle_buffer"]=Py::String("binary32_upload");
        report["cap_disk_distance_verified"]=Py::Boolean(preview.capDiskDistanceVerified);
        report["cap_disk_distance_bound"]=Py::Float(preview.capDiskDistanceBound);
        report["cap_disk_reason"]=Py::String(preview.capDiskReason);
        report["sheet_reverse_distance_verified"]=Py::Boolean(preview.sheetReverseDistanceVerified);
        report["sheet_reverse_distance_bound"]=Py::Float(preview.sheetReverseDistanceBound);
        report["sheet_reverse_triangles_checked"]=Py::Long(preview.sheetReverseTrianglesChecked);
        report["sheet_reverse_reason"]=Py::String(preview.sheetReverseReason);
        report["side_distance_verified"]=Py::Boolean(preview.sideDistanceVerified);
        report["side_distance_bound"]=Py::Float(preview.sideDistanceBound);
        report["side_triangles_checked"]=Py::Long(preview.sideTrianglesChecked);
        report["side_distance_reason"]=Py::String(preview.sideDistanceReason);
        report["curve_deflection"]=Py::Float(preview.curveDeflection);
        report["root_point_bound"]=Py::Float(preview.rootPointBound);
        report["upload_bound"]=Py::Float(preview.uploadBound);
        report["source_boundary_allowance"]=Py::Float(boundaryAllowance);
        report["root_tests"]=Py::Long(preview.rootTests);
        return report;
    }
    Py::Object submitCylinderJob(const Py::Tuple& args)
    {
        PyObject* source=nullptr; int resolution=16;
        if (!PyArg_ParseTuple(args.ptr(),"O|i",&source,&resolution)) throw Py::Exception();
        if (resolution<2 || resolution>64) throw Py::ValueError("Cylinder preview resolution must be 2..64");
        NativeCylinderRequest cylinder;
        cylinder.resolution=unsigned(resolution);
        if (PyUnicode_Check(source)) {
            Py_ssize_t length=0; const char* text=PyUnicode_AsUTF8AndSize(source,&length);
            if (!text) throw Py::Exception();
            if (length<=0 || length>16*1024*1024) throw Py::ValueError("Invalid cylinder record size");
            cylinder.record.assign(text,size_t(length));
        }
        else {
            if (!PyObject_TypeCheck(source,&App::DocumentObjectPy::Type))
                throw Py::TypeError("Expected cylinder document object or explicit graph record");
            auto* object=static_cast<App::DocumentObjectPy*>(source)->getDocumentObjectPtr();
            auto* property=dynamic_cast<PropertyNativeCylinderGeometry*>(object->getPropertyByName("Geometry"));
            if (!property) throw Py::TypeError("Expected cylinder geometry property");
            const auto* geometry=static_cast<const CylinderGeometry*>(property->getComplexData());
            cylinder.record=geometry->record;
            if (cylinder.record.empty()) throw Py::ValueError("Cylinder geometry is empty");
        }
        NativeSolidRequest request; request.cylinder=std::move(cylinder);
        try {
            auto owner=std::make_unique<CylinderJobPtr>(submitNativeSolid(std::move(request)));
            PyObject* capsule=PyCapsule_New(owner.get(),cylinderJobName,deleteCylinderJob);
            if (!capsule) { (*owner)->cancel(); throw Py::Exception(); }
            owner.release(); return Py::Object(capsule,true);
        }
        catch (const std::exception& error) { throw Py::RuntimeError(error.what()); }
    }
    Py::Object takeCylinderJob(const Py::Tuple& args)
    {
        PyObject* capsule=nullptr;
        if (!PyArg_ParseTuple(args.ptr(),"O",&capsule)) throw Py::Exception();
        if (!PyCapsule_IsValid(capsule,cylinderJobName)) throw Py::TypeError("Expected native cylinder job handle");
        const auto job=*static_cast<CylinderJobPtr*>(PyCapsule_GetPointer(capsule,cylinderJobName));
        if (!job->isCylinderJob()) throw Py::TypeError("Expected cylinder requalification/preview job");
        std::unique_ptr<NativeSolidResult> data;
        try { data=job->take(); }
        catch (const std::exception& error) { throw Py::RuntimeError(error.what()); }
        if (!data->cylinder || !data->cylinder->Verified || !data->cylinderPreview)
            throw Py::RuntimeError("Cylinder job has no qualified result");
        Py::Dict report;
        report["input_record"]=Py::String(data->request.cylinder->record);
        report["resolution"]=Py::Long(static_cast<unsigned long>(data->request.cylinder->resolution));
        report["preview"]
            = cylinderPreviewReport(*data->cylinderPreview, data->cylinder->Source.Boundary.Bound);
        PyObject* owner = PyCapsule_New(data->cylinder.get(), cylinderSolidName, deleteCylinderSolid);
        if (!owner) {
            throw Py::Exception();
        }
        data->cylinder.release();
        report["geometry_handle"] = Py::Object(owner, true);
        return report;
    }
    static const PropertyNativeTrimGeometry& trimProperty(const Py::Tuple& args)
    {
        PyObject* object = nullptr;
        if (!PyArg_ParseTuple(args.ptr(), "O!", &App::DocumentObjectPy::Type, &object)) {
            throw Py::Exception();
        }
        auto* owner = static_cast<App::DocumentObjectPy*>(object)->getDocumentObjectPtr();
        auto* trim = dynamic_cast<const NativeTrimFeature*>(owner);
        if (!trim) {
            throw Py::TypeError("Expected a native trim feature");
        }
        return trim->Geometry;
    }

    Py::Object pendingTrim(const Py::Tuple& args)
    {
        auto* record = Bindings::pendingTrim(trimProperty(args).pending());
        if (!record) {
            throw Py::Exception();
        }
        return Py::Object(record, true);
    }

    Py::Object nativeTrimStatus(const Py::Tuple& args)
    {
        const auto& property = trimProperty(args);
        const auto& saved = property.pending();
        const auto& owner = property.value();
        const char* state = "empty";
        NativeTrimRecord counts;
        if (owner) {
            const auto& g = owner->geometry();
            counts.material = owner->body.IsValidated();
            counts.faces = g.Faces.size();
            counts.edges = g.Edges.size();
            counts.vertices = g.Vertices.size();
            counts.solids = owner->body.Solids.size();
            counts.shells = owner->body.Shells.size();
            switch (owner->origin) {
                case NativeTrim::Origin::Built:
                    state = "built";
                    break;
                case NativeTrim::Origin::Restored:
                    state = "restored";
                    break;
                case NativeTrim::Origin::Rebuilt:
                    state = "rebuilt";
                    break;
            }
        }
        else if (saved) {
            state = saved->bytes.empty() ? "damaged" : "pending";
        }
        const auto& info = saved ? *saved : counts;
        Py::Dict status;
        status["schema"] = Py::Long(2);
        status["state"] = Py::String(state);
        status["verified"] = Py::Boolean(bool(owner));
        status["representation"] = Py::String(
            (!owner && (!saved || saved->bytes.empty())) ? "none"
                : info.material                          ? "material"
                                                         : "boundary"
        );
        status["faces"] = Py::Long(static_cast<unsigned long>(info.faces));
        status["edges"] = Py::Long(static_cast<unsigned long>(info.edges));
        status["vertices"] = Py::Long(static_cast<unsigned long>(info.vertices));
        status["shells"] = Py::Long(static_cast<unsigned long>(info.shells));
        status["solids"] = Py::Long(static_cast<unsigned long>(info.solids));
        return status;
    }

    Py::Object nativeGeometry(const Py::Tuple& args)
    {
        PyObject* object = nullptr;
        if (!PyArg_ParseTuple(args.ptr(), "O!", &App::DocumentObjectPy::Type, &object)) {
            throw Py::Exception();
        }
        auto* owner = static_cast<App::DocumentObjectPy*>(object)->getDocumentObjectPtr();
        if (auto* trim = dynamic_cast<PropertyNativeTrimGeometry*>(owner->getPropertyByName("Geometry"))) {
            auto snapshot = std::make_unique<TrimGeometry>(trim->geometry(), nullptr, Base::Matrix4D());
            auto* wrapper = new Data::ComplexGeoDataPy(snapshot.get());
            snapshot.release();
            return Py::Object(wrapper, true);
        }
        if (auto* cylinder = dynamic_cast<PropertyNativeCylinderGeometry*>(owner->getPropertyByName("Geometry"))) {
            const auto* source = static_cast<const CylinderGeometry*>(cylinder->getComplexData());
            auto snapshot = std::make_unique<CylinderGeometry>();
            snapshot->qualified = source->qualified;
            snapshot->stored = source->stored;
            auto* wrapper = new Data::ComplexGeoDataPy(snapshot.get());
            snapshot.release();
            return Py::Object(wrapper, true);
        }
        auto* property = dynamic_cast<PropertyNativeGeometry*>(owner->getPropertyByName("Geometry"));
        if (!property) {
            throw Py::TypeError("Expected a feature with native mixed geometry");
        }
        auto snapshot = std::make_unique<NativeGeometry>();
        const auto* source = static_cast<const NativeGeometry*>(property->getComplexData());
        if (source->solidKind) {
            snapshot->setSolids(source->solids);
        }
        else {
            snapshot->setBoundary(source->boundary);
        }
        auto* wrapper = new Data::ComplexGeoDataPy(snapshot.get());
        snapshot.release();  // ComplexGeoDataPy owns the reference-counted snapshot.
        return Py::Object(wrapper, true);
    }
#endif
    Py::Object isCancelled(const Py::Tuple& args)
    {
        if (args.size() != 1) {
            throw Py::TypeError("isCancelled expects (token)");
        }
        return Py::Boolean(cancellationFromPython(args[0].ptr())->load(std::memory_order_relaxed));
    }

    Py::Object sampleChart(const Py::Tuple& args)
    {
        PyObject* object = nullptr;
        PyObject* token = Py_None;
        Base::Vector3d seed;
        double width, height, depth, tolerance = 1e-9, alignment = 0.2;
        int count = 9, samples = 128;
        if (!PyArg_ParseTuple(
                args.ptr(),
                "O(ddd)ddd|iiddO",
                &object,
                &seed.x,
                &seed.y,
                &seed.z,
                &width,
                &height,
                &depth,
                &count,
                &samples,
                &tolerance,
                &alignment,
                &token
            )) {
            throw Py::Exception();
        }
        const Shape shape = featureFromPython(object)->makeShape();
        const auto* cancelled = token == Py_None ? nullptr : cancellationFromPython(token);
        Shape::Chart chart;
        {
            Base::PyGILStateRelease release;
            chart = shape.sampleChart(
                seed,
                width,
                height,
                depth,
                count,
                samples,
                tolerance,
                alignment,
                cancelled
            );
        }
        Py::List points;
        for (int u = 0; u < chart.count; ++u) {
            Py::List row;
            for (int v = 0; v < chart.count; ++v) {
                row.append(vectorToPython(chart.points[u * chart.count + v]));
            }
            points.append(row);
        }
        Py::Dict result;
        result["points"] = points;
        result["center"] = vectorToPython(chart.center);
        result["u_axis"] = vectorToPython(chart.u);
        result["v_axis"] = vectorToPython(chart.v);
        result["normal"] = vectorToPython(chart.normal);
        result["max_residual"] = Py::Float(chart.maxResidual);
        result["minimum_alignment"] = Py::Float(chart.minimumAlignment);
        return result;
    }

    Py::Object tessellateControlled(const Py::Tuple& args)
    {
        PyObject* object = nullptr;
        PyObject* token = Py_None;
        double tolerance;
        int minimum = 8, maximum = 64;
        if (!PyArg_ParseTuple(args.ptr(), "Od|iiO", &object, &tolerance, &minimum, &maximum, &token)) {
            throw Py::Exception();
        }
        const Shape shape = featureFromPython(object)->makeShape();
        const auto* cancelled = token == Py_None ? nullptr : cancellationFromPython(token);
        ControlledMesh extraction;
        {
            Base::PyGILStateRelease release;
            extraction = Implicit::tessellateControlled(shape, tolerance, minimum, maximum, cancelled);
        }
        Py::Dict result = meshToPython(extraction.mesh);
        result["quality"] = qualityToPython(extraction.mesh, extraction.quality);
        result["tolerance_met"] = Py::Boolean(extraction.toleranceMet);
        result["surface_coverage_verified"] = Py::Boolean(false);
        result["status"] = Py::String(extraction.status);
        Py::List history;
        for (const auto& step : extraction.history) {
            Py::Dict entry;
            entry["resolution"] = Py::Long(static_cast<unsigned long>(step.resolution));
            entry["triangles"] = Py::Long(step.triangles);
            entry["residual_bound"] = Py::Float(step.residualBound);
            history.append(entry);
        }
        result["history"] = history;
        return result;
    }

    Py::Object inspectTessellation(const Py::Tuple& args)
    {
        PyObject* object = nullptr;
        int resolution = 24;
        int adaptive = 0;
        if (!PyArg_ParseTuple(args.ptr(), "O|ip", &object, &resolution, &adaptive)) {
            throw Py::Exception();
        }
        const Shape shape = featureFromPython(object)->makeShape();
        SurfaceMesh mesh;
        MeshQuality quality;
        {
            Base::PyGILStateRelease release;
            mesh = adaptive ? Implicit::tessellateAdaptive(shape, resolution)
                            : Implicit::tessellate(shape, resolution);
            quality = inspectMesh(shape, mesh);
        }
        return qualityToPython(mesh, quality);
    }

    Py::Dict qualityToPython(const SurfaceMesh& mesh, const MeshQuality& quality)
    {
        Py::Dict result;
        result["max_triangle_residual_bound"] = Py::Float(quality.maxTriangleResidualBound);
        result["vertices"] = Py::Long(mesh.vertices.size());
        result["triangles"] = Py::Long(mesh.triangles.size());
        result["max_vertex_residual"] = Py::Float(quality.maxVertexResidual);
        result["max_centroid_residual"] = Py::Float(quality.maxCentroidResidual);
        result["max_edge_midpoint_residual"] = Py::Float(quality.maxEdgeMidpointResidual);
        result["boundary_edges"] = Py::Long(quality.boundaryEdges);
        result["non_manifold_edges"] = Py::Long(quality.nonManifoldEdges);
        result["inconsistent_edges"] = Py::Long(quality.inconsistentEdges);
        result["degenerate_triangles"] = Py::Long(quality.degenerateTriangles);
        return result;
    }

    Py::Object project(const Py::Tuple& args)
    {
        PyObject* object = nullptr;
        Base::Vector3d point;
        double distanceTolerance = 1e-7, fieldTolerance = 1e-9, gradientStep = 1e-5;
        int iterations = 64;
        if (!PyArg_ParseTuple(
                args.ptr(),
                "O(ddd)|ddid",
                &object,
                &point.x,
                &point.y,
                &point.z,
                &distanceTolerance,
                &fieldTolerance,
                &iterations,
                &gradientStep
            )) {
            throw Py::Exception();
        }
        const Shape shape = featureFromPython(object)->makeShape();
        Shape::Projection projection;
        {
            Base::PyGILStateRelease release;
            projection
                = shape.project(point, distanceTolerance, fieldTolerance, iterations, gradientStep);
        }
        Py::Dict result;
        result["point"] = vectorToPython(projection.point);
        result["distance"] = Py::Float(projection.distance);
        result["residual"] = Py::Float(projection.residual);
        result["stationarity"] = Py::Float(projection.stationarity);
        result["iterations"] = Py::Long(projection.iterations);
        result["converged"] = Py::Boolean(projection.converged);
        result["status"] = Py::String(projection.status);
        return result;
    }

    Py::Object intersectRay(const Py::Tuple& args)
    {
        PyObject* object = nullptr;
        Base::Vector3d origin, direction;
        double minimum, maximum, tolerance = 1e-7;
        int samples = 512;
        if (!PyArg_ParseTuple(
                args.ptr(),
                "O(ddd)(ddd)dd|id",
                &object,
                &origin.x,
                &origin.y,
                &origin.z,
                &direction.x,
                &direction.y,
                &direction.z,
                &minimum,
                &maximum,
                &samples,
                &tolerance
            )) {
            throw Py::Exception();
        }
        const Shape shape = featureFromPython(object)->makeShape();
        std::vector<Shape::RayHit> hits;
        {
            Base::PyGILStateRelease release;
            hits = shape.intersectRay(origin, direction, minimum, maximum, samples, tolerance);
        }
        Py::List result;
        for (const auto& hit : hits) {
            Py::Dict item;
            item["distance"] = Py::Float(hit.distance);
            item["point"] = vectorToPython(hit.point);
            item["residual"] = Py::Float(hit.residual);
            item["bracket_width"] = Py::Float(hit.bracketWidth);
            result.append(item);
        }
        return result;
    }

    Py::Object bounds(const Py::Tuple& args)
    {
        if (args.size() != 1) {
            throw Py::TypeError("bounds expects (feature)");
        }
        const auto shape = featureFromPython(args[0].ptr())->makeShape();
        Py::Tuple result(2);
        result[0] = vectorToPython(shape.getDomain().minimum);
        result[1] = vectorToPython(shape.getDomain().maximum);
        return result;
    }

    Py::Object newCancellationToken(const Py::Tuple& args)
    {
        if (args.size() != 0) {
            throw Py::TypeError("newCancellationToken expects no arguments");
        }
        auto token = std::make_unique<std::atomic_bool>(false);
        PyObject* capsule = PyCapsule_New(token.get(), cancellationName, deleteCancellation);
        if (!capsule) {
            throw Py::Exception();
        }
        token.release();
        return Py::Object(capsule, true);
    }

    Py::Object cancel(const Py::Tuple& args)
    {
        if (args.size() != 1) {
            throw Py::TypeError("cancel expects (token)");
        }
        cancellationFromPython(args[0].ptr())->store(true, std::memory_order_relaxed);
        return Py::None();
    }

    Py::Object evaluateBatch(const Py::Tuple& args)
    {
        if (args.size() != 2) {
            throw Py::TypeError("evaluateBatch expects (feature, points)");
        }
        const Shape shape = featureFromPython(args[0].ptr())->makeShape();
        PyObject* rawSequence = PySequence_Fast(args[1].ptr(), "points must be a sequence");
        if (!rawSequence) {
            throw Py::Exception();
        }
        Py::Object sequence(rawSequence, true);
        const auto count = PySequence_Fast_GET_SIZE(sequence.ptr());
        if (count > 1000000) {
            throw Py::ValueError("batch point budget exceeded");
        }
        std::vector<Base::Vector3d> points;
        points.reserve(static_cast<std::size_t>(count));
        for (Py_ssize_t index = 0; index < count; ++index) {
            PyObject* rawCoordinates = PySequence_Fast(
                PySequence_Fast_GET_ITEM(sequence.ptr(), index),
                "each point must be a sequence"
            );
            if (!rawCoordinates) {
                throw Py::Exception();
            }
            Py::Object coordinates(rawCoordinates, true);
            if (PySequence_Fast_GET_SIZE(coordinates.ptr()) != 3) {
                throw Py::ValueError("each point must have three coordinates");
            }
            double point[3];
            for (Py_ssize_t axis = 0; axis < 3; ++axis) {
                point[axis] = PyFloat_AsDouble(PySequence_Fast_GET_ITEM(coordinates.ptr(), axis));
                if (PyErr_Occurred()) {
                    throw Py::Exception();
                }
                if (!std::isfinite(point[axis])) {
                    throw Py::ValueError("point coordinates must be finite");
                }
            }
            points.emplace_back(point[0], point[1], point[2]);
        }
        std::vector<double> results(points.size());
        {
            Base::PyGILStateRelease release;
            for (std::size_t index = 0; index < points.size(); ++index) {
                results[index] = shape.value(points[index]);
            }
        }
        Py::List values;
        for (const auto value : results) {
            values.append(Py::Float(value));
        }
        return values;
    }

    Py::Object tessellate(const Py::Tuple& args)
    {
        return extractMesh(args, false);
    }
    Py::Object tessellateAdaptive(const Py::Tuple& args)
    {
        return extractMesh(args, true);
    }

    Py::Object extractMesh(const Py::Tuple& args, bool adaptive)
    {
        if (args.size() < 1 || args.size() > 3) {
            throw Py::TypeError("tessellate expects (feature, resolution=24, cancellationToken=None)");
        }
        long resolution = adaptive ? 32 : 24;
        if (args.size() >= 2) {
            if (!PyLong_Check(args[1].ptr()) || PyBool_Check(args[1].ptr())) {
                throw Py::TypeError("tessellation resolution must be an integer");
            }
            resolution = PyLong_AsLong(args[1].ptr());
            if (PyErr_Occurred()) {
                throw Py::Exception();
            }
        }
        if (resolution < 2 || resolution > 64) {
            throw Py::ValueError("tessellation resolution must be between 2 and 64");
        }
        const Shape shape = featureFromPython(args[0].ptr())->makeShape();
        const auto* cancelled = args.size() == 3 && args[2].ptr() != Py_None
            ? cancellationFromPython(args[2].ptr())
            : nullptr;
        SurfaceMesh mesh;
        {
            // Capture immutable geometry while holding the GIL; never access
            // FreeCAD document objects or Python containers in the released region.
            Base::PyGILStateRelease release;
            mesh = adaptive
                ? Implicit::tessellateAdaptive(shape, static_cast<unsigned int>(resolution), cancelled)
                : Implicit::tessellate(shape, static_cast<unsigned int>(resolution), cancelled);
        }
        return meshToPython(mesh);
    }

    Py::Dict meshToPython(const SurfaceMesh& mesh)
    {
        Py::List vertices;
        Py::List normals;
        Py::List triangles;
        for (const auto& vertex : mesh.vertices) {
            Py::Tuple tuple(3);
            tuple[0] = Py::Float(vertex.x);
            tuple[1] = Py::Float(vertex.y);
            tuple[2] = Py::Float(vertex.z);
            vertices.append(tuple);
        }
        for (const auto& normal : mesh.normals) {
            Py::Tuple tuple(3);
            tuple[0] = Py::Float(normal.x);
            tuple[1] = Py::Float(normal.y);
            tuple[2] = Py::Float(normal.z);
            normals.append(tuple);
        }
        for (const auto& triangle : mesh.triangles) {
            Py::Tuple tuple(3);
            for (std::size_t i = 0; i < 3; ++i) {
                tuple[i] = Py::Long(static_cast<unsigned long>(triangle[i]));
            }
            triangles.append(tuple);
        }
        Py::Dict result;
        result["vertices"] = vertices;
        result["normals"] = normals;
        result["triangles"] = triangles;
        result["sample_count"] = Py::Long(static_cast<unsigned long>(mesh.sampleCount));
        result["pruned_blocks"] = Py::Long(static_cast<unsigned long>(mesh.prunedBlocks));
        return result;
    }

    Py::Object invoke_method_varargs(void* methodDefinition, const Py::Tuple& args) override
    {
        try {
            return Py::ExtensionModule<Module>::invoke_method_varargs(methodDefinition, args);
        }
        catch (const Base::Exception& error) {
            throw Py::RuntimeError(error.what());
        }
        catch (const std::exception& error) {
            throw Py::RuntimeError(error.what());
        }
    }

    Py::Object evaluate(const Py::Tuple& args)
    {
        if (args.size() != 4) {
            throw Py::TypeError("evaluate expects (feature, x, y, z)");
        }
        const Shape shape = featureFromPython(args[0].ptr())->makeShape();
        return Py::Float(shape.value(vectorFromTuple(args, 1)));
    }

    Py::Object gradient(const Py::Tuple& args)
    {
        if (args.size() != 4) {
            throw Py::TypeError("gradient expects (feature, x, y, z)");
        }
        const Shape shape = featureFromPython(args[0].ptr())->makeShape();
        const Base::Vector3d result = shape.gradient(vectorFromTuple(args, 1));
        Py::Tuple tuple(3);
        tuple[0] = Py::Float(result.x);
        tuple[1] = Py::Float(result.y);
        tuple[2] = Py::Float(result.z);
        return tuple;
    }

    Py::Object classify(const Py::Tuple& args)
    {
        if (args.size() != 4) {
            throw Py::TypeError("classify expects (feature, x, y, z)");
        }
        const Shape shape = featureFromPython(args[0].ptr())->makeShape();
        switch (shape.classify(vectorFromTuple(args, 1))) {
            case PointClassification::Inside:
                return Py::String("inside");
            case PointClassification::OnSurface:
                return Py::String("surface");
            case PointClassification::Outside:
                return Py::String("outside");
        }
        throw Py::RuntimeError("invalid implicit classification");
    }

    Py::Object setFieldGraph(const Py::Tuple& args)
    {
        if (args.size() != 2 || !PyUnicode_Check(args[1].ptr())) {
            throw Py::TypeError("setFieldGraph expects (feature, json)");
        }
        Feature* feature = featureFromPython(args[0].ptr());
        const std::string canonical = FieldGraph::canonicalize(PyUnicode_AsUTF8(args[1].ptr()));
        feature->FieldGraph.setValue(canonical);
        return Py::String(canonical);
    }

    Py::Object getFieldGraph(const Py::Tuple& args)
    {
        if (args.size() != 1) {
            throw Py::TypeError("getFieldGraph expects (feature)");
        }
        const std::string serialized = featureFromPython(args[0].ptr())->FieldGraph.getValue();
        if (serialized.empty()) {
            return Py::String();
        }
        return Py::String(FieldGraph::canonicalize(serialized));
    }

    Py::Object validateFieldGraph(const Py::Tuple& args)
    {
        if (args.size() != 1 || !PyUnicode_Check(args[0].ptr())) {
            throw Py::TypeError("validateFieldGraph expects (json)");
        }
        return Py::String(FieldGraph::canonicalize(PyUnicode_AsUTF8(args[0].ptr())));
    }
};

PyObject* initModule()
{
    return Base::Interpreter().addModule(new Module);
}

}  // namespace Implicit

PyMOD_INIT_FUNC(Implicit)
{
#if defined(IMPLICIT_WITH_NATIVE_GEOMETRY) && defined(IMPLICIT_WITH_PART_BRIDGE)
    // The conventional reference derives from Part::Feature. Its parent
    // must be registered even when Init.py imports Implicit before Part.
    try {
        Base::Interpreter().loadModule("Part");
    }
    catch (const Base::Exception& e) {
        PyErr_SetString(PyExc_ImportError, e.what());
        PyMOD_Return(nullptr);
    }
#endif
    PyObject* module = Implicit::initModule();
    Implicit::Feature::init();
    Implicit::PropertyBuildFeedback::init();
#ifdef IMPLICIT_WITH_NATIVE_GEOMETRY
    Implicit::NativeGeometry::init();
    Implicit::CylinderGeometry::init();
    Implicit::PropertyNativeCylinderGeometry::init();
    Implicit::NativeCylinderFeature::init();
    Implicit::NativeElementGeometry::init();
    Implicit::NativePlacedGeometry::init();
    Implicit::PropertyNativeGeometry::init();
    Implicit::PropertyNativeSolidGeometry::init();
    Implicit::NativeFeatureBase::init();
    Implicit::TrimGeometry::init();
    Implicit::PropertyNativeTrimGeometry::init();
    Implicit::NativeTrimFeature::init();
    Implicit::NativeTrimFeaturePython::init();
# ifdef IMPLICIT_WITH_PART_BRIDGE
    Implicit::NativeReference::init();
# endif
    Implicit::NativeFeature::init();
    Implicit::NativeFeaturePython::init();
    Implicit::NativeSolidFeature::init();
    Implicit::NativeSolidFeaturePython::init();
#endif
    PyMOD_Return(module);
}

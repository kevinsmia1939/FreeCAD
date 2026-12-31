// SPDX-License-Identifier: LGPL-2.1-or-later
#pragma once
#include "NativeGeometry.h"
#include "NativeTrim.h"
#include <App/DeferredRecompute.h>
#ifdef IMPLICIT_WITH_PART_BRIDGE
# include <Mod/Part/App/MeasureClient.h>
#endif

namespace Implicit
{
Data::ElementMapPtr trimElementMap(const TrimOwner&);

// An immutable snapshot or one selected native subelement. Numeric subnames
// always refer to topology in this snapshot, never to tessellation indices.
class ImplicitExport TrimGeometry: public Data::ComplexGeoData, public TrimOwnerAccess
{
    TYPESYSTEM_HEADER_WITH_OVERRIDE();

public:
    TrimGeometry() = default;
    TrimGeometry(const TrimGeometry&, const char* name, const Base::Matrix4D&);
    TrimOwner owner;
    TrimOwner localTrim() const override
    {
        return selected.IsNull() && placement.isUnity() ? owner : nullptr;
    }
    NativeRegionQuery classifyRegion(const Base::Vector3d&, double) const;
    std::vector<Base::Vector3d> snapPoints(const char*, const Base::Vector3d&, double) const;
    std::vector<Base::Vector3d> intersections(const Base::Vector3d&, const Base::Vector3d&, double) const;
    std::vector<const char*> getElementTypes() const override;
    unsigned long countSubElements(const char*) const override;
    Data::Segment* getSubElement(const char*, unsigned long) const override;
    Data::Segment* getSubElementByName(const char*) const override;
    void getLinesFromSubElement(
        const Data::Segment*,
        std::vector<Base::Vector3d>&,
        std::vector<Line>&
    ) const override;
    bool getFirstVertexFromSubElement(const Data::Segment*, Base::Vector3d&) const override;
    void getFacesFromSubElement(
        const Data::Segment*,
        std::vector<Base::Vector3d>&,
        std::vector<Base::Vector3d>&,
        std::vector<Facet>&
    ) const override;
    void setTransform(const Base::Matrix4D&) override;
    Base::Matrix4D getTransform() const override;
    void transformGeometry(const Base::Matrix4D&) override;
    Base::BoundBox3d getBoundBox() const override;
    void getFaces(std::vector<Base::Vector3d>&, std::vector<Facet>&, double, uint16_t = 0) const override;
    void getPoints(
        std::vector<Base::Vector3d>&,
        std::vector<Base::Vector3d>&,
        double,
        uint16_t = 0
    ) const override;
    void getLines(std::vector<Base::Vector3d>&, std::vector<Line>&, double, uint16_t = 0) const override;
    void Save(Base::Writer&) const override;
    void Restore(Base::XMLReader&) override;
    unsigned int getMemSize() const override;

private:
    Base::Matrix4D placement;
    TopoDS_Shape selected;
    const TopoDS_Shape& topology() const;
    void appendFaces(
        const TopoDS_Shape&,
        std::vector<Base::Vector3d>&,
        std::vector<Base::Vector3d>*,
        std::vector<Facet>&
    ) const;
    void appendLines(
        const TopoDS_Shape&,
        std::vector<Base::Vector3d>&,
        std::vector<Line>&,
        double accuracy
    ) const;
};

// A checked graph waits for the live operands before becoming selectable.
// Pending records never expose an owner, display or qualification flags.
class ImplicitExport PropertyNativeTrimGeometry: public App::PropertyComplexGeoData
{
    TYPESYSTEM_HEADER_WITH_OVERRIDE();

public:
    void setValue(TrimOwner);
    const TrimRecord& pending() const
    {
        return archive;
    }
    const TrimOwner& value() const
    {
        return data.owner;
    }
    const Data::ComplexGeoData* getComplexData() const override;
    const TrimGeometry& geometry() const
    {
        return data;
    }
    void setTransform(const Base::Matrix4D&) override;
    Base::Matrix4D getTransform() const override;
    void transformGeometry(const Base::Matrix4D&) override;
    Base::BoundBox3d getBoundingBox() const override;
    PyObject* getPyObject() override;
    void setPyObject(PyObject*) override;
    App::Property* Copy() const override;
    void Paste(const App::Property&) override;
    void Save(Base::Writer&) const override;
    void Restore(Base::XMLReader&) override;
    void SaveDocFile(Base::Writer&) const override;
    void RestoreDocFile(Base::Reader&) override;
    void restoreFinished() override;
    unsigned int getMemSize() const override;

private:
    void replace(TrimOwner, TrimRecord);
    void writeNative(std::ostream&) const;
    static TrimRecord readNative(std::istream&);
    TrimGeometry data;
    TrimRecord archive;
    bool awaitingArchive = false;
};

class ImplicitExport NativeTrimFeature: public NativeFeatureBase,
                                        public App::DeferredRecompute
#ifdef IMPLICIT_WITH_PART_BRIDGE
    ,
                                        public Part::MeasureShapeProvider
#endif
{
    PROPERTY_HEADER_WITH_OVERRIDE(Implicit::NativeTrimFeature);

public:
    NativeTrimFeature();
    const char* getViewProviderName() const override
    {
        return "ImplicitGui::ViewProviderNativeTrim";
    }

    PropertyNativeTrimGeometry Geometry;
    bool mustWaitForInputs() override;
    void onRecomputeDeferred() override;
#ifdef IMPLICIT_WITH_PART_BRIDGE
    bool hasMeasureGeometry() const override
    {
        return isValid() && Geometry.value();
    }
    TopoDS_Shape copyForMeasure(const char* element, const Base::Matrix4D& frame) const override;
#endif
    App::ElementNamePair getElementName(const char* name, ElementNameType type = Normal) const override;
    const App::PropertyComplexGeoData* getPropertyOfGeometry() const override;
    App::DocumentObject* getSubObject(
        const char*,
        PyObject** = nullptr,
        Base::Matrix4D* = nullptr,
        bool = true,
        int = 0
    ) const override;

protected:
    App::DocumentObjectExecReturn* execute() override;
    void clearFailedGeometry() override;
};
using NativeTrimFeaturePython = App::FeaturePythonT<NativeTrimFeature>;
}  // namespace Implicit

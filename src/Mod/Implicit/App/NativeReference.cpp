// SPDX-License-Identifier: LGPL-2.1-or-later
#include "NativeReference.h"
#include "TrimGeometry.h"

#include <App/Document.h>
#include <App/GeoFeatureGroupExtension.h>
#include <Base/Exception.h>
#include <algorithm>
#include <cmath>
#include <limits>
#include <string_view>

PROPERTY_SOURCE(Implicit::NativeReference, Part::Feature)

namespace Implicit
{
namespace
{
const NativeTrimFeature* sourceTarget(const App::DocumentObject* root, const std::string& path)
{
    const auto* element = Data::findElementName(path.c_str());
    if (!element || !*element) {
        return nullptr;
    }
    const auto* leaf = root->getSubObject(path.substr(0, element - path.c_str()).c_str());
    return leaf ? dynamic_cast<const NativeTrimFeature*>(leaf->getLinkedObject(true)) : nullptr;
}
}  // namespace

NativeReference::NativeReference()
{
    const auto output = static_cast<App::PropertyType>(
        App::Prop_Transient | App::Prop_Output | App::Prop_ReadOnly
    );
    ADD_PROPERTY_TYPE(
        Source,
        (nullptr),
        "Reference",
        App::Prop_ReadOnly,
        "Live native edge, vertex or conventional cap"
    );
    ADD_PROPERTY_TYPE(
        NativeElementKey,
        (""),
        "Reference",
        App::Prop_Hidden,
        "Identity of the original selection"
    );
    ADD_PROPERTY_TYPE(
        ErrorBound,
        (0.),
        "Reference",
        output,
        "Geometric error bound for this reference in millimetres"
    );
    ADD_PROPERTY_TYPE(ReferenceStatus, (""), "Reference", output, "Status of the live native reference");
    Shape.setStatus(App::Property::Transient, true);
    Placement.setStatus(App::Property::ReadOnly, true);
}

void NativeReference::invalidate(const char* reason)
{
    if (!Shape.getValue().IsNull()) {
        Shape.setValue(TopoDS_Shape());
    }
    ErrorBound.setValue(0.);
    ReferenceStatus.setValue(reason);
}

void NativeReference::onSettingDocument()
{
    Part::Feature::onSettingDocument();
    recomputed.disconnect();
    if (getDocument()) {
        // An invalid input can prevent FreeCAD from executing the reference.
        recomputed = getDocument()->signalRecomputed.connect(
            [this](const App::Document&, const std::vector<App::DocumentObject*>&) {
                if (isRestoring() || (Shape.getValue().IsNull() && !waitingForSource)) {
                    return;
                }
                const auto* root = Source.getValue();
                const auto subs = Source.getSubValues(true);
                if (root && subs.size() == 1) {
                    const auto* target = sourceTarget(root, subs.front());
                    if (target && target->isValid()
                        && (waitingForSource || target->Geometry.value())) {
                        return;
                    }
                }
                waitingForSource = false;
                invalidate("The native reference is unavailable");
                setError();
            }
        );
    }
}

void NativeReference::onDocumentRestored()
{
    Part::Feature::onDocumentRestored();
    // Shape is transient. A broken or missing link must also invalidate
    // consumers until execute() can verify the original element identity.
    restoring = true;
    setError();
}

bool NativeReference::mustWaitForInputs()
{
    const auto* root = Source.getValue();
    const auto subs = Source.getSubValues(true);
    if (!root || root->getDocument() != getDocument() || subs.size() != 1) {
        return false;
    }
    const auto* target = sourceTarget(root, subs.front());
    return target && target->getDocument() == getDocument() && !target->hasMeasureGeometry();
}

void NativeReference::onRecomputeDeferred()
{
    invalidate("Waiting for native geometry");
    waitingForSource = true;
}

short NativeReference::mustExecute() const
{
    // Geometry is an output property. Its publication need not touch the
    // group's PropertyLinkSub when the original element number is unchanged.
    if (waitingForSource && Source.getValue()) {
        const auto subs = Source.getSubValues(true);
        if (subs.size() == 1) {
            const auto* target = sourceTarget(Source.getValue(), subs.front());
            if (target && target->isValid() && target->Geometry.value()) {
                return 1;
            }
        }
    }
    return restoring || Source.isTouched() || NativeElementKey.isTouched()
        ? 1
        : Part::Feature::mustExecute();
}

App::DocumentObjectExecReturn* NativeReference::execute()
{
    restoring = false;
    waitingForSource = false;
    auto fail = [&](const char* message) {
        invalidate(message);
        return new App::DocumentObjectExecReturn(message);
    };
    try {
        const auto* root = Source.getValue();
        const auto subs = Source.getSubValues(true);
        if (!root || root->getDocument() != getDocument() || subs.size() != 1) {
            return fail("A single native reference in this document is required");
        }
        const auto* path = subs.front().c_str();
        App::ElementNamePair names;
        App::GeoFeature* feature = nullptr;
        const char* element = nullptr;
        App::GeoFeature::resolveElement(
            root,
            path,
            names,
            false,
            App::GeoFeature::Normal,
            nullptr,
            &element,
            &feature
        );
        const auto* target = dynamic_cast<const NativeTrimFeature*>(feature);
        if (!target || target->getDocument() != getDocument() || !target->isValid()
            || !target->Geometry.value() || !element || !*element) {
            return fail("The native reference source is unavailable");
        }
        // Verify identity independently of the visible numeric suffix,
        // including files with a missing or rewritten link shadow.
        const std::string_view key = NativeElementKey.getValue();
        const std::string_view name = names.newName;
        if (key.empty() || !name.starts_with(';') || name.substr(1, name.find('.') - 1) != key) {
            return fail("The original native reference is unavailable");
        }
        auto provided = Part::MeasureClient::providedShape(root, path);
        if (!provided || provided->IsNull()) {
            return fail("Select a native edge, vertex or conventional cap with a rigid placement");
        }

        // Part::Feature applies its own placement during Shape assignment.
        // Set the complete relative placement once, including a placed cap.
        auto frame = Part::TopoShape(*provided).getTransform();
        auto relative = frame;
        if (const auto* group = App::GeoFeatureGroupExtension::getGroupOfObject(this)) {
            relative = App::GeoFeature::getGlobalPlacement(group).inverse().toMatrix() * frame;
        }
        detail::requireRigid(relative);
        const auto& g = target->Geometry.value()->geometry();
        const auto bounds = target->Geometry.geometry().getBoundBox();
        double size = bounds.IsValid() ? bounds.GetCenter().Length() + bounds.CalcDiagonalLength()
                                       : 1.;
        for (int i = 0; i < 3; ++i) {
            size += std::abs(frame[i][3]) + std::abs(relative[i][3]);
        }
        const auto bound = (provided->ShapeType() == TopAbs_FACE ? g.SurfaceBound : g.CurveBound)
            + 1024. * std::numeric_limits<double>::epsilon() * std::max(1., size);
        if (!std::isfinite(bound) || bound > .1) {
            return fail("Native reference placement exceeds the 0.1 mm tolerance budget");
        }
        Placement.setValueIfChanged(Base::Placement(relative));
        Shape.setValue(*provided);
        ErrorBound.setValue(bound);
        ReferenceStatus.setValue("Live native reference");
        return App::DocumentObject::StdReturn;
    }
    catch (const Base::Exception& error) {
        return fail(error.what());
    }
    catch (const Standard_Failure& error) {
        return fail(error.what());
    }
}
}  // namespace Implicit

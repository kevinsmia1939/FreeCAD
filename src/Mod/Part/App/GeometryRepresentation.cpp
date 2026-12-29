// SPDX-License-Identifier: LGPL-2.1-or-later

#include "GeometryRepresentation.h"
#include "PartFeature.h"

#include <App/GroupExtension.h>
#include <App/Link.h>
#include <string_view>
#include <unordered_set>
#include <vector>

bool Part::containsImplicitGeometry(const App::DocumentObject* object)
{
    if (!object || object->isDerivedFrom<Part::Feature>()) {
        return false;
    }
    // Inspect ownership, never the dependency graph. A conventional feature
    // such as a native reference has its own Part output. Hiding an input in
    // an assembly must not silently change its representation.
    std::vector<const App::DocumentObject*> pending {object};
    std::unordered_set<const App::DocumentObject*> visited;
    while (!pending.empty()) {
        const auto* obj = pending.back();
        pending.pop_back();
        if (!obj || obj->isDerivedFrom<Part::Feature>() || !visited.insert(obj).second) {
            continue;
        }
        // Implicit is optional and may be loaded after Part.
        const auto* geometry = obj->getPropertyByName("Geometry");
        const auto type = geometry ? geometry->getTypeId().getName() : std::string_view {};
        if (obj->getTypeId().getName().starts_with("Implicit::")
            || type == "Implicit::PropertyNativeGeometry"
            || type == "Implicit::PropertyNativeSolidGeometry"
            || type == "Implicit::PropertyNativeTrimGeometry") {
            return true;
        }
        if (const auto* group = obj->getExtensionByType<App::GroupExtension>(true)) {
            const auto& children = group->getObjects();
            pending.insert(pending.end(), children.begin(), children.end());
        }
        if (const auto* link = obj->getExtensionByType<App::LinkBaseExtension>(true)) {
            pending.push_back(link->getTrueLinkedObject(false));
            const auto& elements = link->_getElementListValue();
            pending.insert(pending.end(), elements.begin(), elements.end());
        }
    }
    return false;
}

bool Part::ShapeConsumer::mustWaitForInputs()
{
    const auto& feature = dynamic_cast<const Part::Feature&>(*this);
    for (const auto* input : feature.getOutList()) {
        const auto* source = input->getLinkedObject(true);
        if (source && !source->isValid() && dynamic_cast<const App::DeferredRecompute*>(source)) {
            return true;
        }
    }
    return false;
}

void Part::ShapeConsumer::onRecomputeDeferred()
{
    auto& output = dynamic_cast<Part::Feature&>(*this).Shape;
    if (!output.getValue().IsNull()) {
        output.setValue(TopoDS_Shape());
    }
}

App::DocumentObjectExecReturn* Part::ShapeConsumer::rejectImplicitInput()
{
    onRecomputeDeferred();
    return new App::DocumentObjectExecReturn(
        "This Part feature needs conventional shapes. Use a native Boolean or create a "
        "reference to a native vertex, edge or conventional cap."
    );
}

// SPDX-License-Identifier: LGPL-2.1-or-later
#pragma once

#include <App/DeferredRecompute.h>
#include <App/PropertyLinks.h>
#include <App/PropertyUnits.h>
#include <Mod/Implicit/ImplicitGlobal.h>
#include <Mod/Part/App/PartFeature.h>

namespace Implicit
{
// A conventional subshape binder. Only the reference and identity persist.
// A whole body, shell or implicit face can never populate this Part property.
class ImplicitExport NativeReference final: public Part::Feature, public App::DeferredRecompute
{
    PROPERTY_HEADER_WITH_OVERRIDE(Implicit::NativeReference);

public:
    NativeReference();
    App::PropertyLinkSubGlobal Source;
    App::PropertyString NativeElementKey;
    App::PropertyLength ErrorBound;
    App::PropertyString ReferenceStatus;
    short mustExecute() const override;
    bool mustWaitForInputs() override;
    void onRecomputeDeferred() override;

protected:
    App::DocumentObjectExecReturn* execute() override;
    void onDocumentRestored() override;
    void onSettingDocument() override;

private:
    void invalidate(const char* reason);
    bool restoring = false;
    bool waitingForSource = false;
    fastsignals::scoped_connection recomputed;
};
}  // namespace Implicit

// SPDX-License-Identifier: LGPL-2.1-or-later

#pragma once

#include <App/DeferredRecompute.h>
#include <Mod/Part/PartGlobal.h>

namespace App
{
class DocumentObject;
class DocumentObjectExecReturn;
}  // namespace App

namespace Part
{
//! True if treating this whole object as a Part shape would lose implicit
//! geometry. Explicit conventional subobjects remain usable in mixed groups.
PartExport bool containsImplicitGeometry(const App::DocumentObject* object);

//! Opt-in for Part features consuming a conventional shape, including live
//! references. A suspended operand must not leave the previous result visible.
class PartExport ShapeConsumer: public App::DeferredRecompute
{
public:
    bool mustWaitForInputs() override;
    void onRecomputeDeferred() override;

protected:
    App::DocumentObjectExecReturn* rejectImplicitInput();
};
}  // namespace Part

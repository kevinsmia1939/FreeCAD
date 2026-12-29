// SPDX-License-Identifier: LGPL-2.1-or-later
#pragma once

#include <FCGlobal.h>

namespace App
{
//! Opt-in for consumers of asynchronous geometry. During a document
//! restore or recompute an unavailable input invalidates this output and
//! suspends dependents. Producers request recompute after publication.
//! Implementations must only inspect the inputs and never change the graph.
class AppExport DeferredRecompute
{
public:
    virtual ~DeferredRecompute() = default;
    virtual bool mustWaitForInputs() = 0;
    //! Withdraw stale outputs without touching inputs or changing the graph.
    virtual void onRecomputeDeferred()
    {}
};
}  // namespace App

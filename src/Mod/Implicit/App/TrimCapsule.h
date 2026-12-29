// SPDX-License-Identifier: LGPL-2.1-or-later
#pragma once
#include <Python.h>
#include "NativeTrim.h"
#include <App/ComplexGeoData.h>
#include <App/ComplexGeoDataPy.h>

namespace Implicit::Bindings
{
inline constexpr const char* trimName = "ImplicitOCCT.NativeTrim.v1";

inline constexpr const char* recordName = "ImplicitOCCT.TrimRecord.v1";

inline PyObject* pendingTrim(const TrimRecord& record)
{
    if (!record) {
        Py_RETURN_NONE;
    }
    if (record->bytes.empty()) {
        PyErr_SetString(
            PyExc_ValueError,
            "Missing or damaged native trim topology. Repair from operands."
        );
        return nullptr;
    }
    auto data = std::make_unique<TrimRecord>(record);
    auto capsule = PyCapsule_New(data.get(), recordName, [](PyObject* object) {
        delete static_cast<TrimRecord*>(PyCapsule_GetPointer(object, recordName));
    });
    if (capsule) {
        data.release();
    }
    return capsule;
}

inline PyObject* ownTrim(const TrimOwner& owner)
{
    if (!owner) {
        Py_RETURN_NONE;
    }
    auto data = std::make_unique<TrimOwner>(owner);
    auto capsule = PyCapsule_New(data.get(), trimName, [](PyObject* object) {
        delete static_cast<TrimOwner*>(PyCapsule_GetPointer(object, trimName));
    });
    if (capsule) {
        data.release();
    }
    return capsule;
}

inline TrimOwner readTrim(PyObject* object)
{
    if (PyObject_TypeCheck(object, &Data::ComplexGeoDataPy::Type)) {
        auto* geometry = static_cast<Data::ComplexGeoDataPy*>(object)->getComplexGeoDataPtr();
        if (const auto* snapshot = dynamic_cast<const TrimOwnerAccess*>(geometry)) {
            if (auto owner = snapshot->localTrim()) {
                return owner;
            }
        }
    }
    if (!PyCapsule_IsValid(object, trimName)) {
        PyErr_SetString(PyExc_TypeError, "Expected an immutable native trim boundary");
        return {};
    }
    return *static_cast<const TrimOwner*>(PyCapsule_GetPointer(object, trimName));
}
}  // namespace Implicit::Bindings

// SPDX-License-Identifier: LGPL-2.1-or-later
#pragma once
#include <Python.h>
#include "NativeSolidJob.h"
#include <Standard_DomainError.hxx>
#include <Standard_NotImplemented.hxx>
#include <cmath>
#include <memory>
#include <stdexcept>

namespace Implicit::Bindings
{
inline constexpr const char* faceName = "ImplicitOCCT.NativeFace.v1";
struct Decref
{
    void operator()(PyObject* p) const
    {
        Py_XDECREF(p);
    }
};
using Object = std::unique_ptr<PyObject, Decref>;

inline void destroyFace(PyObject* capsule)
{
    if (PyCapsule_IsValid(capsule, faceName)) {
        delete static_cast<TopoDS_Face*>(PyCapsule_GetPointer(capsule, faceName));
    }
}

inline PyObject* ownFace(const TopoDS_Face& face)
{
    auto owned = std::make_unique<TopoDS_Face>(face);
    PyObject* result = PyCapsule_New(owned.get(), faceName, destroyFace);
    if (result) {
        owned.release();
    }
    return result;
}

inline const TopoDS_Face* getFace(PyObject* object)
{
    if (!PyCapsule_IsValid(object, faceName)) {
        PyErr_SetString(PyExc_TypeError, "expected an immutable ImplicitOCCT native-face handle");
        return nullptr;
    }
    return static_cast<const TopoDS_Face*>(PyCapsule_GetPointer(object, faceName));
}

inline bool point(PyObject* object, gp_Pnt& result)
{
    Object sequence(PySequence_Fast(object, "expected three coordinates"));
    if (!sequence) {
        return false;
    }
    if (PySequence_Fast_GET_SIZE(sequence.get()) != 3) {
        PyErr_SetString(PyExc_ValueError, "expected three coordinates");
        return false;
    }
    double xyz[3];
    for (int i = 0; i < 3; ++i) {
        xyz[i] = PyFloat_AsDouble(PySequence_Fast_GET_ITEM(sequence.get(), i));
        if (PyErr_Occurred()) {
            return false;
        }
        if (!std::isfinite(xyz[i])) {
            PyErr_SetString(PyExc_ValueError, "coordinates must be finite");
            return false;
        }
    }
    result.SetCoord(xyz[0], xyz[1], xyz[2]);
    return true;
}

inline PyObject* xyz(const gp_XYZ& p)
{
    return Py_BuildValue("(ddd)", p.X(), p.Y(), p.Z());
}
inline bool set(PyObject* dictionary, const char* key, PyObject* value)
{
    Object owned(value);
    return owned && PyDict_SetItemString(dictionary, key, owned.get()) == 0;
}

template<PyObject* (*Function)(PyObject*)>
PyObject* checked(PyObject*, PyObject* args)
{
    try {
        return Function(args);
    }
    catch (const Standard_NotImplemented& error) {
        PyErr_SetString(PyExc_NotImplementedError, error.what());
    }
    catch (const Standard_DomainError& error) {
        PyErr_SetString(PyExc_ValueError, error.what());
    }
    catch (const Standard_Failure& error) {
        PyErr_SetString(PyExc_RuntimeError, error.what());
    }
    catch (const std::invalid_argument& error) {
        PyErr_SetString(PyExc_ValueError, error.what());
    }
    catch (const std::bad_alloc&) {
        return PyErr_NoMemory();
    }
    catch (const std::exception& error) {
        PyErr_SetString(PyExc_RuntimeError, error.what());
    }
    catch (...) {
        PyErr_SetString(PyExc_RuntimeError, "unknown native implicit-face failure");
    }
    return nullptr;
}

inline constexpr const char* solidJobName = "ImplicitOCCT.NativeSolidJob.v1";
using SolidJobPtr = std::shared_ptr<Implicit::NativeSolidJob>;

inline void destroySolidJob(PyObject* capsule)
{
    if (PyCapsule_IsValid(capsule, solidJobName)) {
        auto* job = static_cast<SolidJobPtr*>(PyCapsule_GetPointer(capsule, solidJobName));
        (*job)->cancel();
        delete job;
    }
}

inline SolidJobPtr readSolidJob(PyObject* args)
{
    PyObject* object;
    if (!PyArg_ParseTuple(args, "O", &object)) {
        return {};
    }
    if (!PyCapsule_IsValid(object, solidJobName)) {
        PyErr_SetString(PyExc_TypeError, "expected a native geometry job handle");
        return {};
    }
    return *static_cast<SolidJobPtr*>(PyCapsule_GetPointer(object, solidJobName));
}

inline PyObject* ownNativeJob(Implicit::NativeSolidRequest request)
{
    auto job = std::make_unique<SolidJobPtr>(Implicit::submitNativeSolid(std::move(request)));
    PyObject* capsule = PyCapsule_New(job.get(), solidJobName, destroySolidJob);
    if (!capsule) {
        (*job)->cancel();
        return nullptr;
    }
    job.release();
    return capsule;
}

extern PyMethodDef TrimMethods[];
}  // namespace Implicit::Bindings

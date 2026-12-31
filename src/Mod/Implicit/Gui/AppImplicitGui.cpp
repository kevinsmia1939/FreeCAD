// SPDX-License-Identifier: LGPL-2.1-or-later
#include <Base/Interpreter.h>
#include <Base/PyObjectBase.h>
#include <Gui/Application.h>
#include "ViewProviderShape.h"
#ifdef IMPLICIT_WITH_NATIVE_GEOMETRY
#include <Gui/ViewProviderFeaturePython.h>
#include <Inventor/nodes/SoCoordinate3.h>
#include <Inventor/nodes/SoIndexedFaceSet.h>
#include <Inventor/nodes/SoNormal.h>
#include <Mod/Implicit/App/TrimCapsule.h>
#endif

namespace ImplicitGui
{
#ifdef IMPLICIT_WITH_NATIVE_GEOMETRY
class ViewProviderNativeTrim: public Gui::ViewProviderGeometryPython
{
    PROPERTY_HEADER_WITH_OVERRIDE(ImplicitGui::ViewProviderNativeTrim);

public:
    const char* getTransactionText() const override
    {
        // A tree double-click opens a private preview. The editor starts
        // its own undo transaction only when the user commits an edit.
        return nullptr;
    }
};

namespace
{
template<typename Node>
Node* coinNode(PyObject* object)
{
    void* pointer = nullptr;
    Base::Interpreter().convertSWIGPointerObj("pivy.coin", "SoNode *", object, &pointer, 0);
    auto* node = static_cast<SoNode*>(pointer);
    if (!node || !node->isOfType(Node::getClassTypeId())) {
        throw Py::TypeError("Unexpected Coin node for a native trim");
    }
    return static_cast<Node*>(node);
}
}  // namespace
#endif

class Module: public Py::ExtensionModule<Module>
{
public:
    Module()
        : Py::ExtensionModule<Module>("ImplicitGui")
    {
#ifdef IMPLICIT_WITH_NATIVE_GEOMETRY
        add_varargs_method("_uploadTrimSurface", &Module::uploadTrimSurface);
#endif
        initialize("Native implicit feature visualization.");
    }

#ifdef IMPLICIT_WITH_NATIVE_GEOMETRY
private:
    // Populate new, unattached nodes. Coin owns its copies even after the
    // preview, document or native job goes away. Keep all scene operations
    // on the GUI thread and the app-side geometry independent of Coin.
    Py::Object uploadTrimSurface(const Py::Tuple& args)
    {
        PyObject *source, *coordinates, *normals, *nodes;
        if (!PyArg_ParseTuple(args.ptr(), "OOOO!", &source, &coordinates, &normals,
                              &PyTuple_Type, &nodes)) {
            throw Py::Exception();
        }
        const auto owner = Implicit::Bindings::readTrim(source);
        if (!owner) {
            throw Py::Exception();
        }
        const auto count = owner->geometry().Faces.size();
        if (std::size_t(PyTuple_GET_SIZE(nodes)) != count) {
            throw Py::ValueError("Expected one Coin face set per native face");
        }
        try {
            Gui::requireMainThread("ImplicitGui._uploadTrimSurface");
            auto& points = coinNode<SoCoordinate3>(coordinates)->point;
            auto& vectors = coinNode<SoNormal>(normals)->vector;
            std::vector<SoIndexedFaceSet*> faces;
            faces.reserve(count);
            for (std::size_t i = 0; i < count; ++i) {
                faces.push_back(coinNode<SoIndexedFaceSet>(PyTuple_GET_ITEM(nodes, i)));
            }
            const auto indexed = Implicit::indexTrimSurface(owner->geometry());
            const auto& xyz = owner->display.points;
            points.setNum(int(xyz.size()));
            auto* p = points.startEditing();
            for (const auto& v : xyz) {
                (p++)->setValue(v.data());
            }
            points.finishEditing();
            vectors.setNum(int(indexed.normals.size()));
            auto* n = vectors.startEditing();
            for (const auto& v : indexed.normals) {
                (n++)->setValue(float(v.X()), float(v.Y()), float(v.Z()));
            }
            vectors.finishEditing();
            for (std::size_t i = 0; i < count; ++i) {
                const auto& face = indexed.faces[i];
                faces[i]->coordIndex.setValues(0, int(face.points.size()), face.points.data());
                faces[i]->normalIndex.setValues(0, int(face.normals.size()), face.normals.data());
            }
            return Py::None();
        }
        catch (const Base::Exception& error) {
            throw Py::RuntimeError(error.what());
        }
    }
#endif
};
}  // namespace ImplicitGui

#ifdef IMPLICIT_WITH_NATIVE_GEOMETRY
PROPERTY_SOURCE(ImplicitGui::ViewProviderNativeTrim, Gui::ViewProviderGeometryPython)
#endif

PyMOD_INIT_FUNC(ImplicitGui)
{
    if (!Gui::Application::Instance) {
        PyErr_SetString(PyExc_ImportError, "ImplicitGui requires the FreeCAD GUI");
        PyMOD_Return(nullptr);
    }
    try {
        Base::Interpreter().loadModule("Implicit");
    }
    catch (const Base::Exception& error) {
        PyErr_SetString(PyExc_ImportError, error.what());
        PyMOD_Return(nullptr);
    }
    ImplicitGui::ViewProviderShape::init();
#ifdef IMPLICIT_WITH_NATIVE_GEOMETRY
    ImplicitGui::ViewProviderNativeTrim::init();
#endif
    PyMOD_Return(Base::Interpreter().addModule(new ImplicitGui::Module));
}

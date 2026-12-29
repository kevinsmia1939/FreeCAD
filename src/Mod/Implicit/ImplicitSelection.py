# SPDX-License-Identifier: LGPL-2.1-or-later
"""Map Coin pick paths to individual native subelements."""


def region_choices():
    """Cheap command enablement. Resolve and check the full placed path on activation."""
    import FreeCADGui as Gui

    if not Gui.activeDocument() or Gui.Control.activeDialog():
        return ()
    items = Gui.Selection.getSelectionEx("", 0)
    if len(items) != 1 or len(items[0].SubElementNames) != 1:
        return ()
    source, = items[0].SubElementNames
    prefix, marker, key = source.partition(";ImplicitTrimV1_")
    if not marker:
        return ()
    root = items[0].Object
    obj = root.getSubObject(prefix, retType=1) if prefix else root
    obj = obj.getLinkedObject(True) if obj else None
    if (not obj or obj.TypeId != "Implicit::NativeTrimFeaturePython"
            or not obj.isValid() or not getattr(obj, "SolidValidated", False)):
        return ()
    name = key.rsplit(".", 1)[-1]
    if name.startswith(("Face", "Edge", "Vertex")):
        return "shell", "solid"
    return ("solid",) if name.startswith("Shell") else ()


def select_containing(kind):
    """Select the owning native region without discarding the picked instance path."""
    import FreeCAD as App
    import FreeCADGui as Gui
    from ImplicitConsumers import select

    items = Gui.Selection.getSelectionEx("", 0)
    if Gui.Control.activeDialog() or len(items) != 1 or len(items[0].SubElementNames) != 1:
        raise ValueError(App.Qt.translate("Implicit", "Select one element of a native solid"))
    root = items[0].Object
    source, = items[0].SubElementNames
    picked = select(root, source)
    if "containing_" + kind not in picked.operations:
        raise ValueError(App.Qt.translate(
            "Implicit", "Select a face, edge or vertex belonging to one validated native solid"))
    path = picked.containing_path(kind)
    # A selection gate can refuse a region. Keep the original pick in that case.
    Gui.Selection.addSelection(root, path)
    if not any(item.Object == root and path in item.SubElementNames
               for item in Gui.Selection.getSelectionEx("", 0)):
        raise ValueError(App.Qt.translate(
            "Implicit", "The current selection does not allow this region"))
    Gui.Selection.removeSelection(root, source)


class NativePickMap:
    @staticmethod
    def _index_nodes(elements):
        # getNodeId() is a revision number. Highlighting touches the node
        # between mouse movement and click. Keep the actual nodes alive in
        # _elements for the lifetime of this reverse index.
        return {int(node.this): name for name, node in elements.items()}

    def getElementPicked(self, picked):
        return self._picked.get(int(picked.getPath().getTail().this)) if self._mesh else None

    def getDetailPath(self, name, path, append):
        return self._node_path(self._elements.get(name), path, append)

    def _node_path(self, node, path, append):
        from pivy import coin
        if node is None:
            return False
        search = coin.SoSearchAction()
        search.setNode(node)
        # A link supplies its own mode switch above the shared display nodes.
        # Search below that switch to keep the selection on the picked instance.
        if path.getLength():
            search.apply(path.getTail())
            start = 1
        elif append:
            search.apply(self._view.RootNode)
            start = 0
        else:
            return False
        found = search.getPath()
        if found is None:
            return False
        for index in range(start, found.getLength()):
            path.append(found.getNode(index))
        return True

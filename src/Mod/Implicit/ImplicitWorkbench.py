# SPDX-License-Identifier: LGPL-2.1-or-later
"""Focused modelling workbench, backed by the compiled Implicit module."""
import FreeCAD as App
import FreeCADGui as Gui

from ImplicitCommands import Command, GYROID_ICON
from ImplicitSelection import region_choices, select_containing


class _SelectRegion(Command):
    def __init__(self, kind, title):
        super().__init__(title, lambda: select_containing(kind))
        self.kind = kind

    def IsActive(self):
        return self.kind in region_choices()


class ImplicitModelingWorkbench(Gui.Workbench):
    MenuText = "Implicit Modelling"
    ToolTip = "Editable implicit geometry using the native field core"
    Icon = GYROID_ICON

    def Initialize(self):
        import ImplicitCommands
        commands = ImplicitCommands.register()
        trims = [name for name in ("Implicit_TrimCommon", "Implicit_TrimCut") if name in commands]
        # A compatibility build has the native field but no OCCT 8
        # boundary or solid factory. Keep its one available command usable.
        button = "Implicit_Gyroid"
        gyroids = [button]
        if "Implicit_GyroidBoundary" in commands:
            group = ImplicitCommands.GyroidCommands()
            gyroids = list(group.GetCommands())
            button = "Implicit_AddGyroid"
            Gui.addCommand(button, group)
        tools = [name for name in ("Implicit_EditNative", "Implicit_NativeReference") if name in commands]
        self.appendToolbar("Implicit Modelling", [button, *trims, *tools])
        self.appendMenu("Implicit Modelling", gyroids)
        if tools:
            self.appendMenu("Implicit Modelling", tools)
        self._regions = {}
        if "Implicit_GyroidBoundary" in commands:
            for kind, title in (
                    ("shell", App.Qt.translate("Implicit", "Select Containing Shell")),
                    ("solid", App.Qt.translate("Implicit", "Select Containing Solid"))):
                name = "Implicit_Select" + kind.capitalize()
                Gui.addCommand(name, _SelectRegion(kind, title))
                self._regions[kind] = name
            self.appendMenu("Implicit Modelling", list(self._regions.values()))
        if trims:
            self.appendMenu(["Implicit Modelling", "Native trim"], trims)
        native = [name for name in ("Implicit_NativeTopologyDemo", "Implicit_OCCTMixedCommon",
                                   "Implicit_OCCTMixedBoxMinusField") if name in commands]
        if native:
            self.appendMenu(["Implicit Modelling", "Native boundaries (experimental)"], native)
        solids = [name for name in ("Implicit_NativeSolid", "Implicit_NativeSolidDemo") if name in commands]
        if solids:
            self.appendMenu(["Implicit Modelling", "Native solids (experimental)"], solids)

    def ContextMenu(self, recipient):
        if getattr(self, "_regions", None):
            choices = [self._regions[kind] for kind in region_choices()]
            if choices:
                self.appendContextMenu("", choices)

    def GetClassName(self):
        return "Gui::PythonWorkbench"


def register():
    if "ImplicitModelingWorkbench" not in Gui.listWorkbenches():
        Gui.addWorkbench(ImplicitModelingWorkbench())

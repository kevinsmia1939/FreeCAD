# SPDX-License-Identifier: LGPL-2.1-or-later
"""Test helpers for actual native Part commands and workbench tasks."""
import time

import FreeCAD as App
import FreeCADGui as Gui
import ImplicitPartBoolean as bridge
from ImplicitTrimGui import TrimTask
from PySide import QtCore


def wait(condition, why):
    deadline = time.monotonic() + 90
    while not condition():
        assert time.monotonic() < deadline, why()
        loop = QtCore.QEventLoop()
        QtCore.QTimer.singleShot(20, loop.quit)
        loop.exec()
    Gui.updateGui()


def ready(*results):
    wait(lambda: all(o.Proxy._recompute_request is None and o.Geometry for o in results),
         lambda: [(o.State, o.BackendStatus) for o in results])
    assert all(o.isValid() and o.SurfaceErrorBound.Value <= .1 for o in results)


def choose(parent, *paths):
    Gui.Selection.clearSelection()
    for path in paths:
        Gui.Selection.addSelection(parent, path)
    Gui.updateGui()


def operation(command, parent, *objects, solid=True):
    choose(parent, *(o.Name + "." for o in objects))
    Gui.runCommand(command)
    task = bridge.current_task()
    assert isinstance(task, TrimTask) and Gui.Control.activeDialog(), (command, bridge._error)
    assert task.container == parent and not App.getActiveTransaction()
    task.solid.setChecked(solid)
    task.hide.setChecked(False)
    task.accept()
    wait(lambda: task.job is None, lambda: task.status.text())
    assert task.closed and task.result, task.status.text()
    assert task.result.getParentGeoFeatureGroup() == parent
    assert task.result.BuildSolid == solid
    return task.result


def edit(obj):
    parent = obj.getParentGeoFeatureGroup()
    choose(parent, obj.Name + ".")
    Gui.runCommand("Implicit_EditNative")
    Gui.updateGui()
    task = obj.ViewObject.Proxy._task
    assert task and task.obj == obj and not task.stale
    return task

# SPDX-License-Identifier: LGPL-2.1-or-later
"""Stage private mixed geometry and publish one verified edit in one transaction."""
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, localcontext
from types import SimpleNamespace

import FreeCAD as App
import FreeCADGui as Gui
import Implicit
import ImplicitOCCT as native
from ImplicitOperands import parents
from ImplicitSourceEdit import driven
from ImplicitTrim import TrimBoundary, failure_message, signature
from PySide import QtCore, QtWidgets


def tr(text):
    return App.Qt.translate("Implicit", text)


def _bound(value, rounding=ROUND_CEILING):
    # Formatting to nearest could understate an error or narrow a volume interval.
    with localcontext() as context:
        context.prec = 6
        context.rounding = rounding
        return str(+Decimal(str(value)))


def selected():
    items = Gui.Selection.getSelectionEx("", 0)
    if len(items) != 1 or len(items[0].SubElementNames) > 1:
        raise ValueError(tr("Select an editable gyroid or a native trim"))
    root = items[0].Object
    subs = items[0].SubElementNames
    obj = root.getSubObject(subs[0], retType=1) if subs else root
    if not obj or not isinstance(getattr(obj, "Proxy", None), TrimBoundary):
        raise ValueError(tr("Select the source feature to edit native parameters"))
    if not obj.ViewObject.Proxy.doubleClicked(obj.ViewObject):
        raise RuntimeError(tr("Finish any active task or recompute before editing native geometry"))


class _Settings:
    """Override only numeric inputs in the recipe reader, without document writes."""

    def __init__(self, obj, changes):
        self._source = obj
        for name, value in changes.items():
            current = getattr(obj, name)
            setattr(self, name, SimpleNamespace(Value=value) if hasattr(current, "Value") else value)

    def __getattr__(self, name):
        return getattr(self._source, name)


class _Number(QtWidgets.QDoubleSpinBox):
    """Keep the editor's eight decimal places available without padding integers."""

    def textFromValue(self, value):
        text = super().textFromValue(value)
        locale = self.locale()
        point = locale.decimalPoint()
        if point in text:
            return text.rstrip(locale.zeroDigit()).removesuffix(point)
        return text


class EditTask:
    def __init__(self, obj):
        self.obj, self.proxy = obj, obj.Proxy
        self.view = obj.ViewObject.Proxy
        self.doc, self.document_name = obj.Document, obj.Document.Name
        if self.proxy._recompute_request is not None:
            raise RuntimeError(tr("Wait for the current native build to finish"))
        if Implicit.nativeTrimStatus(obj)["state"] in ("pending", "damaged"):
            raise ValueError(tr("Verify or repair the saved native geometry before editing"))
        self.closed = self.stale = self.publishing = self.accept_when_ready = False
        self.job = self.owner = self.expected = None
        self.controls = {}
        self.inputs = {}
        self.primitive = None
        self.operands = self.proxy.operands(obj)
        if any(o is None or not o.isValid() for o in self.operands):
            raise ValueError(tr("Restore the missing or invalid operands before editing"))
        self.watched = {obj, *obj.OutListRecursive}
        self.watched.update(p for o in tuple(self.watched) for p in parents(o))
        self.form = QtWidgets.QWidget()
        self.form.setObjectName("ImplicitTrimEditor")
        self.form.setWindowTitle(tr("Edit native geometry"))
        # FreeCAD's task view supplies the outer scroll area.
        self.layout = QtWidgets.QFormLayout(self.form)
        self.layout.setContentsMargins(6, 6, 6, 6)
        self.layout.setVerticalSpacing(4)
        self.layout.setRowWrapPolicy(QtWidgets.QFormLayout.WrapLongRows)
        self._geometry_controls()
        self._control(obj, "Operation", tr("Operation"))
        self._control(obj, "GeometricTolerance", tr("Tolerance"), .000001, .1, .01)
        self._control(obj, "BuildSolid", tr("Build solid"))
        self._control(obj, "VolumeTolerance", tr("Volume interval"), 0., 1.e12, .1)
        self.controls["VolumeTolerance"].setSpecialValueText(tr("Automatic"))
        self._enable_volume()
        self.controls["BuildSolid"].toggled.connect(self._enable_volume)
        self.status = QtWidgets.QLabel(tr("Apply previews the edit. OK updates the model."))
        self.status.setTextFormat(QtCore.Qt.PlainText)
        self.status.setWordWrap(True)
        self.layout.addRow(self.status)
        self.timer = QtCore.QTimer(self.form)
        self.timer.setInterval(40)
        self.timer.timeout.connect(self._poll)
        self.form.destroyed.connect(self.stop)
        # A whole-object highlight washes out the shading of a private
        # preview. Leave subelement and instance selections with the view.
        selection = Gui.Selection.getSelectionEx(self.document_name, 0)
        self.reselect = (len(selection) == 1 and selection[0].Object == obj
                         and not selection[0].SubElementNames)
        if self.reselect:
            Gui.Selection.removeSelection(obj)
        App.addDocumentObserver(self)

    def _geometry_controls(self):
        if not self.proxy.linked:
            for name, label in (("Length", tr("Length")), ("Width", tr("Width")),
                                ("Height", tr("Height")), ("Period", tr("Period"))):
                self._control(self.obj, name, label)
            self._control(self.obj, "IsoValue", tr("Gyroid level"), -1.e6, 1.e6, .05)
            return
        field, carrier = self.operands
        labels = (tr("Base"), tr("Tool")) if self.proxy.composition else (tr("Field"), tr("Carrier"))
        for label, item in zip(labels, (field, carrier)):
            name = QtWidgets.QLabel(item.Label)
            name.setTextFormat(QtCore.Qt.PlainText)
            name.setWordWrap(True)
            self.layout.addRow(label, name)
        # Shared geometry is edited explicitly at its source. A link also
        # may be scaled, so never present world values as source parameters.
        if field.TypeId != "Implicit::Feature":
            return
        self.primitive = field
        note = QtWidgets.QLabel(tr("Changing the field updates every result that uses it."))
        note.setWordWrap(True)
        self.layout.addRow(note)
        if str(field.Function) == "Sphere":
            self._control(field, "Radius", tr("Field radius"))
        elif str(field.Function) == "Gyroid":
            self._control(field, "Period", tr("Field period"))
            self._control(field, "IsoValue", tr("Gyroid level"), -1.e6, 1.e6, .05)

    def _control(self, source, name, title, low=.000001, high=1.e9, step=.5):
        original = getattr(source, name)
        if name == "Operation":
            widget = QtWidgets.QComboBox()
            widget.addItems(list(self.proxy.operations))
            widget.setCurrentText(str(original))
            read = widget.currentText
            widget.currentIndexChanged.connect(self._changed)
        elif name == "BuildSolid":
            widget = QtWidgets.QCheckBox()
            widget.setChecked(original)
            read = widget.isChecked
            widget.toggled.connect(self._changed)
        else:
            widget = _Number()
            widget.setDecimals(8)
            widget.setSingleStep(step)
            if hasattr(original, "Value"):
                widget.setSuffix(" mm³" if name == "VolumeTolerance" else " mm")
                original = original.Value
            widget.setRange(min(low, original), max(high, original))
            widget.setValue(original)
            read = widget.value
            widget.valueChanged.connect(self._changed)
        widget.setObjectName("Native" + name)
        if driven(source, name):
            widget.setEnabled(False)
            widget.setToolTip(tr("Controlled by an expression"))
        else:
            widget.setToolTip(source.getDocumentationOfProperty(name))
        self.layout.addRow(title, widget)
        self.controls[name] = widget
        self.inputs[name] = source, read, read()

    def _enable_volume(self):
        self.controls["VolumeTolerance"].setEnabled(
            self.controls["BuildSolid"].isChecked() and not driven(self.obj, "VolumeTolerance"))

    def getStandardButtons(self):
        buttons = QtWidgets.QDialogButtonBox
        return buttons.Ok | buttons.Apply | buttons.Cancel

    def isAllowedAlterDocument(self):
        return False

    def isAllowedAlterSelection(self):
        return False

    def isAllowedAlterView(self):
        return True

    def _changed(self, *_):
        if self.closed or self.stale:
            return
        self._discard()
        self.status.setText(tr("Parameters changed. Apply to check the new geometry."))

    def _changes(self):
        changes, field = {}, {}
        for name, (source, read, initial) in self.inputs.items():
            value = read()
            if value != initial:
                if driven(source, name):
                    raise ValueError(tr("A parameter is controlled by an expression"))
                (changes if source == self.obj else field)[name] = value
        return changes, field

    def _capture(self):
        if (self.closed or self.stale or self.doc != App.getDocument(self.document_name)
                or self.obj.Document != self.doc or self.obj.Proxy is not self.proxy
                or self.proxy.operands(self.obj) != self.operands):
            raise RuntimeError(tr("The source changed. Close this task and reopen the editor."))
        if App.getActiveTransaction():
            raise RuntimeError(tr("Finish the current transaction before accepting this edit"))
        if (self.proxy._recompute_request is not None
                or any(not o.isValid() or "Touched" in o.State for o in self.obj.OutListRecursive)):
            raise ValueError(tr("Recompute the live operands before editing"))
        changes, field = self._changes()
        settings = _Settings(self.obj, changes)
        if self.proxy.linked:
            return self.proxy._capture(settings, field_parameters=field)
        return self.proxy._capture(settings)

    def _discard(self):
        if self.job is not None:
            native.cancel_native_job(self.job)
        self.job = self.owner = self.expected = None
        self.accept_when_ready = False
        try:
            self.timer.stop()
            self.view.preview(None)
        except (RuntimeError, ReferenceError):
            pass  # Qt or FreeCAD has already removed the view.

    def _existing(self, current):
        geometry = self.obj.Geometry
        if geometry is None:
            return None
        inputs = native.trim_inputs(geometry)
        if inputs == current:
            return geometry
        if self.proxy.linked:
            return None
        # A previous edit of this self-contained gyroid can still be in
        # undo history. Index only published results, never a private preview.
        # Bound the small recipe records even if the undo limit is increased.
        recent = self.view._recent_gyroids
        handle = native._weak_trim(geometry)
        if handle is not None:
            recent.pop(inputs, None)
            recent[inputs] = handle
            if len(recent) > 20:
                del recent[next(iter(recent))]
        if current in recent:
            previous = native._lock_trim(recent[current])
            if previous is not None and native.trim_inputs(previous) == current:
                return previous
            del recent[current]
        return None

    def _start(self, commit):
        if self.closed or self.stale:
            return False
        try:
            args = self._capture()
            current = signature(args)
            if current != self.expected:
                self._discard()
            self.accept_when_ready = commit
            if self.owner is not None:
                if commit:
                    self._commit()
                return False
            if self.job is None:
                self.expected = current
                self.owner = self._existing(current)
                if self.owner is not None:
                    self._ready()
                    return False
                self.job = native._start_trim_job(*args)
                self.status.setText(tr("Checking native geometry…"))
                self.timer.start()
        except Exception as error:
            self._discard()
            self.status.setText(failure_message(error))
        return False

    def _poll(self):
        if self.closed or self.job is None:
            return
        try:
            result = native.native_job_status(self.job)
            if result["state"] in ("queued", "running", "cancelling"):
                self.status.setText(tr("Checking native geometry ({0})").format(result["phase"]))
                return
            if result["state"] != "ready":
                raise ValueError(result["error"] or result["state"])
            if self.expected != signature(self._capture()):
                raise ValueError(tr("The operands changed during the build"))
            self.owner = native.take_trim_job(self.job)
            self.job = None
            self.timer.stop()
            if native.trim_inputs(self.owner) != self.expected:
                raise ValueError(tr("The candidate does not match the edited inputs"))
            self._ready()
        except Exception as error:
            self._discard()
            self.status.setText(failure_message(error))

    def _ready(self):
        if self.accept_when_ready:
            self._commit()
            return
        info = native.inspect_trim(self.owner)
        self.view.preview(self.owner)
        lines = [
            tr("Preview only. Surface error ≤ {0} mm").format(_bound(info["surface_bound"])),
            tr("Faces {0}    Edges {1}    Vertices {2}").format(
                info["face_count"], info["edge_count"], info["vertex_count"]),
        ]
        if info["material_validated"]:
            lines.append(tr("Solids {0}    Volume {1} to {2} mm³").format(
                info["solid_count"], _bound(info["volume_lower"], ROUND_FLOOR), _bound(info["volume_upper"])))
        self.status.setText("\n".join(lines))

    def _commit(self):
        if signature(self._capture()) != self.expected:
            raise ValueError(tr("The preview has expired"))
        changes, field = self._changes()
        if changes or field or self.obj.Geometry is None:
            # Keep an applied preview installed until the property receives
            # this exact owner. On rollback _discard restores the document.
            self._publish(changes, field)
        self.finish()

    def _publish(self, changes, field):
        self.doc.openTransaction(tr("Edit native geometry"))
        transaction = App.getActiveTransaction()[1]

        def check():
            active = App.getActiveTransaction()
            if not active or active[1] != transaction:
                raise RuntimeError(tr("The native edit transaction changed"))

        self.publishing = True
        try:
            for source, values in ((self.primitive, field), (self.obj, changes)):
                for name, value in values.items():
                    check()
                    setattr(source, name, value)
            check()
            self.proxy.publish(self.obj, self.owner, self.expected)
            check()
            self.doc.recompute()
            check()
            if (not self.obj.isValid() or self.obj.Geometry is None
                    or native.trim_inputs(self.obj.Geometry) != self.expected
                    or signature(self.proxy._capture(self.obj)) != self.expected):
                raise ValueError(tr("The edited result no longer matches its operands"))
            self.doc.commitTransaction()
        except BaseException:
            active = App.getActiveTransaction()
            if active and active[1] == transaction:
                self.doc.abortTransaction()
                self.doc.recompute()
            raise
        finally:
            self.publishing = False

    def clicked(self, button):
        if button == QtWidgets.QDialogButtonBox.Apply:
            self._start(False)

    def accept(self):
        return self._start(True)

    def reject(self):
        return self.finish()

    def finish(self):
        if not self.closed:
            self.stop()
            if self.document_name in App.listDocuments():
                Gui.getDocument(self.document_name).resetEdit()
        return True

    def stop(self, *_):
        if not self.closed:
            self.closed = True
            App.removeDocumentObserver(self)
            self._discard()
            if (self.reselect and not self.stale and App.ActiveDocument == self.doc
                    and not Gui.Selection.getSelection(self.document_name)):
                Gui.Selection.addSelection(self.obj)

    def _invalidate(self):
        if self.closed or self.stale or self.publishing:
            return
        self.stale = True
        self._discard()
        self.status.setText(tr("The source changed. Cancel and reopen the editor."))

    def slotChangedObject(self, obj, prop):
        if obj in self.watched and prop not in ("Visibility", "Label", "Label2"):
            self._invalidate()

    def slotDeletedObject(self, obj):
        if obj in self.watched:
            self._invalidate()

    def slotDeletedDocument(self, doc):
        if doc == self.doc:
            self.stop()

    def slotUndoDocument(self, doc):
        if doc == self.doc:
            self._invalidate()

    slotRedoDocument = slotUndoDocument

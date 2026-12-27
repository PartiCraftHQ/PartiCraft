"""Exercise an actual bottom-map node hit and native context-menu reference.

Scheduled after the task's save so references match the visible saved revision.
No geometry is created or changed by this acceptance probe.
"""
import json
from pathlib import Path
from PySide6 import QtTest

host = publish.__globals__
QtCore, QtGui, QtWidgets = host['QtCore'], host['QtGui'], host['QtWidgets']
graph = host['FEATURE_MAP']
output = Path.cwd() / 'reports/feature-map-reference-ui.json'


def record(value):
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def trigger_reference():
    try:
        popup = QtWidgets.QApplication.activePopupWidget()
        assert isinstance(popup, QtWidgets.QMenu), 'Feature context menu did not open'
        actions = [action for action in popup.actions() if action.text() == '引用到对话']
        assert len(actions) == 1, 'Reference action must not be duplicated by the global menu observer'
        selected = Gui.Selection.getSelectionEx()
        assert len(selected) == 1 and selected[0].ObjectName == key[1]
        labels = [action.text() for action in popup.actions() if action.text()]
        actions[0].trigger()
        popup.close()
        record(dict(ok=True, document=key[0], object=key[1], node_hit=True,
                    native_context_menu=True, native_selection=True, menu_labels=labels))
    except Exception as exc:
        record(dict(ok=False, error=str(exc)))


def open_context():
    global key
    try:
        doc = App.ActiveDocument
        obj = next(o for o in doc.Objects if o.TypeId == 'PartDesign::Pocket')
        key = (doc.Name, obj.Name)
        graph.refresh()
        item = graph.items[key]
        graph.view.ensureVisible(item, 24, 12)
        point = graph.view.mapFromScene(item.sceneBoundingRect().center())
        QtTest.QTest.mouseClick(graph.view.viewport(), QtCore.Qt.LeftButton, pos=point)
        assert Gui.Selection.getSelection()[0].Name == obj.Name
        QtCore.QTimer.singleShot(900, trigger_reference)
        event = QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Mouse, point,
                                       graph.view.viewport().mapToGlobal(point))
        QtWidgets.QApplication.sendEvent(graph.view.viewport(), event)
    except Exception as exc:
        record(dict(ok=False, error=str(exc)))


QtCore.QTimer.singleShot(200, open_context)

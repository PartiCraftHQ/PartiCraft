"""Exercise the real native tree context menu; never change model geometry."""
import json
from pathlib import Path
from PySide6 import QtCore, QtGui, QtWidgets, QtTest

doc = App.ActiveDocument
obj = doc.getObject('ThroughHole')
assert obj is not None
output = Path.cwd() / 'reports/native-reference-ui.json'


def record(value):
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def trigger_reference():
    try:
        popup = QtWidgets.QApplication.activePopupWidget()
        assert isinstance(popup, QtWidgets.QMenu), 'Native tree context menu did not open'
        action = next(action for action in popup.actions() if action.text() == '引用到对话')
        selection = Gui.Selection.getSelectionEx()
        assert len(selection) == 1 and selection[0].ObjectName == obj.Name
        action.trigger()
        popup.close()
        Gui.Selection.clearSelection()
        record(dict(ok=True, document=doc.Name, object=obj.Name, label=obj.Label,
                    native_context_menu=True, native_selection=True))
    except Exception as exc:
        record(dict(ok=False, error=str(exc)))


def open_context():
    try:
        window = Gui.getMainWindow()
        match = None
        for tree in window.findChildren(QtWidgets.QTreeWidget):
            # Native lazy expansion can replace QTreeWidgetItems; resolve a
            # fresh item after expanding, never retain its old C++ wrapper.
            tree.expandToDepth(2)
            Gui.updateGui()
            items = tree.findItems(obj.Label, QtCore.Qt.MatchExactly | QtCore.Qt.MatchRecursive)
            if items:
                match = tree, items[0]
                break
        assert match is not None, 'Native feature tree item missing'
        tree, item = match
        tree.scrollToItem(item)
        position = tree.visualItemRect(item).center()
        QtTest.QTest.mouseClick(tree.viewport(), QtCore.Qt.LeftButton, pos=position)
        QtCore.QTimer.singleShot(200, trigger_reference)
        # QTest mouseClick does not synthesize the platform context-menu event.
        event = QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Mouse, position,
                                       tree.viewport().mapToGlobal(position))
        QtWidgets.QApplication.sendEvent(tree.viewport(), event)
    except Exception as exc:
        record(dict(ok=False, error=str(exc)))


# Run after the task's final save so the actual UI reference uses that saved
# file's current revision/hash, just as an ordinary user context-menu action.
QtCore.QTimer.singleShot(200, open_context)

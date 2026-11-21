import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python3.11libs'))


class ReleaseFixesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from PySide6.QtWidgets import QApplication
            cls._app = QApplication.instance() or QApplication(sys.argv[:1])
            cls._qt = 'PySide6'
        except ImportError:
            from PySide2.QtWidgets import QApplication
            cls._app = QApplication.instance() or QApplication(sys.argv[:1])
            cls._qt = 'PySide2'

    def test_prompt_text_accepts_return_and_enter(self):
        if self._qt == 'PySide6':
            from PySide6.QtCore import Qt, QTimer
            from PySide6.QtTest import QTest
            from PySide6.QtWidgets import QApplication, QLineEdit
        else:
            from PySide2.QtCore import Qt, QTimer
            from PySide2.QtTest import QTest
            from PySide2.QtWidgets import QApplication, QLineEdit
        from soul_asset_browser.ui_helpers import prompt_text

        for key in (Qt.Key_Return, Qt.Key_Enter):
            def _send(k=key):
                dlg = QApplication.activeModalWidget()
                self.assertIsNotNone(dlg)
                le = dlg.findChild(QLineEdit)
                self.assertIsNotNone(le)
                le.setText('NewSubdir')
                QTest.keyClick(le, k)

            QTimer.singleShot(50, _send)
            text, ok = prompt_text(None, 'New Directory', 'Name:')
            self.assertTrue(ok)
            self.assertEqual(text, 'NewSubdir')

    def test_drop_event_defers_asset_move_signal(self):
        if self._qt == 'PySide6':
            from PySide6.QtCore import QByteArray, QMimeData, QPointF, Qt
            from PySide6.QtGui import QDropEvent
            from PySide6.QtWidgets import QApplication, QTreeWidgetItem
        else:
            from PySide2.QtCore import QByteArray, QMimeData, QPoint, Qt
            from PySide2.QtGui import QDropEvent
            from PySide2.QtWidgets import QApplication, QTreeWidgetItem
        from soul_asset_browser.asset_tree import AssetNavTree

        tmp = tempfile.mkdtemp(prefix='soul_test_drop_defer_')
        try:
            target_dir = os.path.join(tmp, 'Dest')
            os.makedirs(target_dir, exist_ok=True)
            tree = AssetNavTree()
            item = QTreeWidgetItem(tree, ['Dest'])
            item.setData(0, Qt.UserRole + 1, target_dir)
            tree.resize(300, 200)
            rect = tree.visualItemRect(item)
            pos = rect.center()

            mime = QMimeData()
            payloads = [{'name': 'cube', 'type': 'model', 'library_type': 'user', 'path': os.path.join(tmp, 'cube.fbx')}]
            mime.setData(tree._ASSET_MIME, QByteArray(json.dumps(payloads).encode('utf-8')))

            emitted = []
            tree.asset_move_requested.connect(lambda p, tf: emitted.append((p, tf)))

            if self._qt == 'PySide6':
                ev = QDropEvent(QPointF(pos), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
            else:
                ev = QDropEvent(QPoint(pos), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)

            tree.dropEvent(ev)
            # Must NOT have emitted synchronously inside dropEvent
            self.assertEqual(emitted, [])

            # After event loop processes QTimer.singleShot(0, ...), signal fires
            QApplication.processEvents()
            self.assertEqual(len(emitted), 1)
            self.assertEqual(emitted[0][1], target_dir)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

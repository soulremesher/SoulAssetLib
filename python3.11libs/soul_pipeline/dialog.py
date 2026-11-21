"""Original SoulAssetLib dependency inspector and operation previews."""
import json
import os
from pathlib import Path
import subprocess
import threading
import time

try:
    from PySide6 import QtCore, QtWidgets
except ImportError:
    from PySide2 import QtCore, QtWidgets

from . import files, houdini, usd, companions


class Job(QtCore.QThread):
    progress = QtCore.Signal(int, int, str)
    def __init__(self, function, parent):
        super().__init__(parent)
        self.function = function
        self.cancelled = threading.Event()
        self.result = None
        self.error = None

    def run(self):
        try:
            self.result = self.function(self.cancelled.is_set, self.progress.emit)
        except Exception as exc:
            self.error = str(exc)


class DependencyDialog(QtWidgets.QDialog):
    def __init__(self, mode, parent=None):
        super().__init__(parent)
        self.mode, self.rows, self.proposals, self.job = mode, [], [], None
        self.setWindowTitle('SoulAssetLib — ' + ('Relink Files' if mode == 'relink' else 'Collect Files'))
        self.resize(1100, 640)
        layout = QtWidgets.QVBoxLayout(self)
        intro = QtWidgets.QLabel('Scan → review → apply. Originals stay in place. Sequences include all matching files; frame gaps are not validated.')
        intro.setWordWrap(True)
        layout.addWidget(intro)
        controls = QtWidgets.QHBoxLayout()
        self.scan_button = QtWidgets.QPushButton('Scan scene')
        self.scan_button.clicked.connect(self.scan)
        controls.addWidget(self.scan_button)
        self.action_button = QtWidgets.QPushButton('Find replacements' if mode == 'relink' else 'Collect to new folder')
        self.action_button.clicked.connect(self.find if mode == 'relink' else self.collect)
        self.action_button.setEnabled(False)
        controls.addWidget(self.action_button)
        self.apply_button = QtWidgets.QPushButton('Apply checked replacements')
        self.apply_button.clicked.connect(self.apply)
        self.apply_button.setVisible(mode == 'relink')
        self.apply_button.setEnabled(False)
        controls.addWidget(self.apply_button)
        self.manual_button = QtWidgets.QPushButton('Choose replacement for row')
        self.manual_button.setVisible(mode == 'relink')
        self.manual_button.setEnabled(False)
        self.manual_button.clicked.connect(self.choose_replacement)
        controls.addWidget(self.manual_button)
        self.cancel_button = QtWidgets.QPushButton('Cancel operation')
        self.cancel_button.clicked.connect(self.cancel)
        self.cancel_button.setEnabled(False)
        controls.addWidget(self.cancel_button)
        controls.addStretch()
        layout.addLayout(controls)
        self.options = QtWidgets.QWidget()
        form = QtWidgets.QFormLayout(self.options)
        if mode == 'relink':
            self.old_root, self.new_root = QtWidgets.QLineEdit(), QtWidgets.QLineEdit()
            self.old_root.setPlaceholderText('Optional: old folder root')
            self.new_root.setPlaceholderText('Optional: new folder root')
            form.addRow('Root remap from', self.old_root)
            form.addRow('Root remap to', self.new_root)
        else:
            self.include_scene = QtWidgets.QCheckBox('Create remapped copy of the saved scene (requires a separate Houdini process)')
            self.include_scene.setChecked(True)
            self.zip_output = QtWidgets.QCheckBox('Also create ZIP archive')
            form.addRow(self.include_scene)
            form.addRow(self.zip_output)
        layout.addWidget(self.options)
        self.table = QtWidgets.QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(['Use', 'Status', 'Parameter / USD layer', 'Original path', 'Replacement / details'])
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setColumnWidth(0, 40)
        self.table.setColumnWidth(1, 130)
        self.table.setColumnWidth(2, 220)
        self.table.setColumnWidth(3, 300)
        layout.addWidget(self.table)
        self.progress = QtWidgets.QProgressBar()
        layout.addWidget(self.progress)
        self.status = QtWidgets.QLabel('Scan the current scene to begin.')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        QtWidgets.QApplication.instance().aboutToQuit.connect(self.shutdown)

    def shutdown(self):
        if self.job:
            self.job.cancelled.set()
            self.job.wait()

    def cancel(self):
        if self.job:
            self.job.cancelled.set()
            self.status.setText('Cancelling after the current file operation…')

    def closeEvent(self, event):
        if self.job:
            self.cancel()
            event.ignore()
        else:
            event.accept()

    def reject(self):
        if self.job:
            self.cancel()
        else:
            super().reject()

    def start(self, function, done):
        if self.job:
            return
        for widget in (self.scan_button, self.action_button, self.apply_button, self.manual_button, self.options):
            widget.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.progress.setRange(0, 0)
        self.job = Job(function, self)
        def progress(current, total, label):
            self.progress.setRange(0, total)
            self.progress.setValue(current)
            self.status.setText(label)
        self.job.progress.connect(progress)
        def finished():
            job, self.job = self.job, None
            self.scan_button.setEnabled(True)
            self.options.setEnabled(True)
            self.action_button.setEnabled(bool(self.rows))
            self.apply_button.setEnabled(bool(self.proposals))
            self.manual_button.setEnabled(bool(self.proposals))
            self.cancel_button.setEnabled(False)
            self.progress.setRange(0, 1)
            self.progress.setValue(1)
            if job.error:
                self.status.setText(job.error)
                QtWidgets.QMessageBox.warning(self, 'Operation stopped', job.error)
            else:
                done(job.result)
            job.deleteLater()
        self.job.finished.connect(finished)
        self.job.start()

    def show_rows(self, rows, proposals=False):
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            check = QtWidgets.QTableWidgetItem()
            check.setFlags(QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsUserCheckable)
            check.setCheckState(QtCore.Qt.Checked if proposals and row.get('proposal') else QtCore.Qt.Unchecked)
            self.table.setItem(index, 0, check)
            detail = row.get('proposal') or row.get('note') or ('{} files'.format(len(row.get('files', []))))
            if row.get('match') == 'ambiguous':
                detail = 'Choose a narrower search root or an explicit root remap. Candidates: ' + '; '.join(row['candidates'])
            values = [row.get('match', row['status']), row.get('parm') or row.get('usd_layer') or row.get('companion_owner', 'Scene'), row['raw'], detail]
            for column, value in enumerate(values, 1):
                item = QtWidgets.QTableWidgetItem(str(value))
                item.setToolTip(str(value))
                self.table.setItem(index, column, item)

    def scan(self):
        try:
            import hou
            path = Path(hou.hipFile.path())
            self.scan_signature = (files.normalize(path), path.stat().st_mtime_ns, path.stat().st_size) if path.is_file() else None
            records = houdini.references()
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, 'Scan failed', str(exc))
            return
        self.proposals = []
        self.apply_button.setEnabled(False)
        self.manual_button.setEnabled(False)
        def run(cancel, progress):
            rows = files.scan(records, cancel, progress)
            return companions.expand(usd.expand(rows, cancel, progress), cancel, progress)
        def done(rows):
            self.rows = rows
            self.show_rows(rows)
            self.action_button.setEnabled(bool(rows))
            missing = sum(r['status'] == 'missing' for r in rows)
            unsupported = sum(r['status'] == 'unsupported' for r in rows)
            unique = {p for r in rows for p in r.get('files', [])}
            self.status.setText('{} references · {} unique files · {} missing · {} require manual review'.format(len(rows), len(unique), missing, unsupported))
        self.start(run, done)

    def find(self):
        root = QtWidgets.QFileDialog.getExistingDirectory(self, 'Search for missing files')
        if not root:
            return
        old, new = self.old_root.text().strip(), self.new_root.text().strip()
        def done(rows):
            self.proposals = rows
            self.show_rows(rows, True)
            self.apply_button.setEnabled(bool(rows))
            self.manual_button.setEnabled(bool(rows))
            self.status.setText('Review checked replacements. USD repairs create new layer copies and repoint scene roots; originals stay unchanged.')
        self.start(lambda cancel, progress: files.propose(self.rows, root, old, new, cancel, progress), done)

    def choose_replacement(self):
        index = self.table.currentRow()
        if index < 0 or index >= len(self.proposals):
            return
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, 'Choose replacement file (one file, not a sequence)')
        if path:
            self.proposals[index].update(proposal=path.replace('\\', '/'), match='manual choice')
            self.show_rows(self.proposals, True)

    def apply(self):
        selected = [r for i, r in enumerate(self.proposals)
                    if self.table.item(i, 0).checkState() == QtCore.Qt.Checked and r.get('proposal')]
        direct = [r for r in selected if r.get('parm')]
        if any(r.get('usd_layer') for r in selected):
            parent = QtWidgets.QFileDialog.getExistingDirectory(self, 'Store repaired USD copies under this folder')
            if not parent:
                return
            destination = str(Path(parent) / ('SoulUSDRepair-' + str(time.time_ns())))
            self.start(lambda cancel, progress: direct + usd.repair_copies(self.rows, selected, destination, cancel, progress),
                       self.apply_result)
        else:
            self.apply_result(direct)

    def apply_result(self, selected):
        try:
            count, report = houdini.apply_relinks(selected)
            self.status.setText('Updated {} parameters. Undo is available. History: {}'.format(count, report))
            self.proposals = []
            self.apply_button.setEnabled(False)
            self.manual_button.setEnabled(False)
            self.action_button.setEnabled(False)
        except Exception as exc:
            QtWidgets.QMessageBox.warning(self, 'Relink stopped', str(exc))

    def collect(self):
        import hou
        source = hou.hipFile.path()
        scene = self.include_scene.isChecked()
        archive = self.zip_output.isChecked()
        if scene and (hou.hipFile.hasUnsavedChanges() or not Path(source).is_file()):
            QtWidgets.QMessageBox.information(self, 'Save scene first', 'Save the scene, then scan it again before collecting a scene copy.')
            return
        if scene:
            stat = Path(source).stat()
            if getattr(self, 'scan_signature', None) != (files.normalize(source), stat.st_mtime_ns, stat.st_size):
                QtWidgets.QMessageBox.information(self, 'Rescan required', 'The saved scene changed since scanning. Run Scan scene again.')
                return
        parent = QtWidgets.QFileDialog.getExistingDirectory(self, 'Choose parent folder for a NEW collected package')
        if not parent:
            return
        name = 'SoulCollect-' + time.strftime('%Y%m%d-%H%M%S')
        destination = str(Path(parent) / name)
        if QtWidgets.QMessageBox.question(self, 'Collect files',
                'Create {}?\nAll found dependencies will be copied. Missing or unsupported inputs block collection.\nThe current scene and source files remain unchanged.'.format(destination),
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No, QtWidgets.QMessageBox.No) != QtWidgets.QMessageBox.Yes:
            return
        hython = str(Path(hou.getenv('HFS')) / 'bin' / ('hython.exe' if os.name == 'nt' else 'hython'))
        def run(cancel, progress):
            def rewrite(rows, folder, mapping, token):
                usd.rewrite(rows, folder, mapping, token)
                companions.rewrite(rows, folder, mapping, token)
            files.collect(self.rows, destination, cancel, progress, rewrite)
            if scene:
                marker = Path(destination) / 'INCOMPLETE.txt'
                marker.write_text('Scene collection has not completed.\n')
                log = Path(destination) / 'scene-collection.log'
                with log.open('w', encoding='utf-8') as stream:
                    process = subprocess.Popen([hython, str(Path(__file__).with_name('scene_worker.py')), source, destination],
                        stdout=stream, stderr=subprocess.STDOUT,
                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
                    try:
                        while process.poll() is None:
                            if cancel():
                                process.terminate()
                                try:
                                    process.wait(timeout=5)
                                except subprocess.TimeoutExpired:
                                    process.kill()
                                raise RuntimeError('Cancelled. Incomplete output remains marked: ' + destination)
                            time.sleep(0.1)
                    finally:
                        if process.poll() is None:
                            process.kill()
                        process.wait()
                if process.returncode:
                    raise RuntimeError('Dependencies copied, but scene creation failed. See ' + str(log))
                marker.unlink()
            if archive:
                files.archive_folder(destination, cancel)
            return destination
        self.start(run, lambda path: self.status.setText('Collection completed: ' + path))


_dialogs = []


def show(mode):
    import hou
    dialog = DependencyDialog(mode, hou.qt.mainWindow())
    _dialogs.append(dialog)
    dialog.setAttribute(QtCore.Qt.WA_DeleteOnClose)
    dialog.destroyed.connect(lambda *_: _dialogs.remove(dialog) if dialog in _dialogs else None)
    dialog.show()
    return dialog

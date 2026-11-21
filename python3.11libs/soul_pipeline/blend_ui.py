"""Modal conversion queue; Blender runs off Houdini's UI thread."""
from pathlib import Path
from .dialog import QtCore, QtWidgets, Job
from . import blend


class BlendDialog(QtWidgets.QDialog):
    def __init__(self, sources=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle('SoulAssetLib - Blender to USD')
        self.resize(780, 530)
        self.sources = [str(p) for p in sources or []]
        self.results = {}
        self.job = None
        self.scanning = False
        self.auto_import = False
        self.settings = QtCore.QSettings('SoulAssetLib', 'BlenderConversion')
        layout = QtWidgets.QVBoxLayout(self)
        description = QtWidgets.QLabel('Save a USD beside each Blender model, with dependencies in a hidden sibling folder.\nOriginals stay untouched. Standard materials transfer; procedural shaders are not baked.')
        description.setWordWrap(True)
        layout.addWidget(description)
        self.exe = QtWidgets.QLineEdit(self.settings.value('executable', blend.detect_blender()))
        self.cache = QtWidgets.QLineEdit(self.settings.value('cache', str(blend.default_cache())))
        for title, field, is_file in [('Blender executable', self.exe, True)]:
            row = QtWidgets.QHBoxLayout()
            row.addWidget(QtWidgets.QLabel(title))
            row.addWidget(field, 1)
            button = QtWidgets.QPushButton('Browse...')
            button.clicked.connect(lambda checked=False, f=field, file=is_file: self.browse(f, file))
            row.addWidget(button)
            layout.addLayout(row)
        self.list = QtWidgets.QListWidget()
        self.list.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        layout.addWidget(self.list, 1)
        row = QtWidgets.QHBoxLayout()
        self.add = QtWidgets.QPushButton('Scan library folder...')
        self.add.clicked.connect(self.scan)
        row.addWidget(self.add)
        self.force = QtWidgets.QCheckBox('Rebuild cached assets')
        row.addWidget(self.force)
        self.run = QtWidgets.QPushButton('Convert selected / all')
        self.run.clicked.connect(self.start)
        row.addWidget(self.run)
        layout.addLayout(row)
        self.progress = QtWidgets.QProgressBar()
        layout.addWidget(self.progress)
        self.status = QtWidgets.QLabel('Select rows to convert, or leave unselected to convert all listed files.')
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.close_button = QtWidgets.QPushButton('Close')
        self.close_button.clicked.connect(self.reject)
        layout.addWidget(self.close_button)
        self.refresh()
        QtWidgets.QApplication.instance().aboutToQuit.connect(self.shutdown)

    def browse(self, field, file):
        path = (QtWidgets.QFileDialog.getOpenFileName(self, 'Choose Blender executable', field.text())[0]
                if file else QtWidgets.QFileDialog.getExistingDirectory(self, 'Choose cache folder', field.text()))
        if path:
            field.setText(path)

    def refresh(self):
        self.list.clear()
        self.list.addItems(self.sources)

    def scan(self):
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, 'Select your Blender / Poly Haven library')
        if folder:
            def work(cancel, progress):
                paths = []
                for path in Path(folder).rglob('*.blend'):
                    if cancel():
                        break
                    if blend.is_model(path):
                        paths.append(str(path))
                    progress(len(paths), 0, path.stem)
                return sorted(paths)
            self.scanning = True
            self.job = Job(work, self)
            self.job.progress.connect(self.on_progress)
            self.job.finished.connect(self.finished_job)
            self.set_busy(True)
            self.job.start()

    def set_busy(self, active):
        for widget in (self.run, self.add, self.exe, self.cache, self.force, self.list):
            widget.setEnabled(not active)
        self.close_button.setText('Cancel' if active else 'Close')

    def start(self):
        if self.job is not None:
            return
        paths = [item.text() for item in self.list.selectedItems()] or list(self.sources)
        executable, cache = self.exe.text().strip(), self.cache.text().strip()
        if not paths or not Path(executable).is_file() or not cache:
            QtWidgets.QMessageBox.warning(self, 'Blender conversion', 'Choose model files, a Blender executable and a cache folder.')
            return
        self.settings.setValue('executable', executable)
        force = self.force.isChecked()
        def work(cancel, progress):
            output, errors = {}, []
            for index, path in enumerate(paths):
                if cancel():
                    break
                progress(index, len(paths), Path(path).stem)
                try:
                    output[path] = blend.convert(path, executable, cache, force, cancel)
                except Exception as exc:
                    errors.append('{}: {}'.format(Path(path).name, exc))
                progress(index + 1, len(paths), Path(path).stem)
            return output, errors, cancel()
        self.job = Job(work, self)
        self.job.progress.connect(self.on_progress)
        self.job.finished.connect(self.finished_job)
        self.set_busy(True)
        self.job.start()

    def on_progress(self, done, total, label):
        self.progress.setRange(0, total)
        self.progress.setValue(done)
        self.status.setText('Processing {} ({}/{})'.format(label, done, total))

    def finished_job(self):
        job, self.job = self.job, None
        if job.error:
            self.status.setText(job.error)
        elif self.scanning:
            self.sources = job.result
            self.refresh()
            self.progress.setRange(0, 1)
            self.progress.setValue(1)
            self.status.setText('{} models found. Poly Haven HDRI/material wrappers excluded.{}'.format(
                len(self.sources), ' Scan cancelled; partial results shown.' if job.cancelled.is_set() else ''))
        else:
            output, errors, cancelled = job.result
            self.results.update(output)
            self.status.setText('{} ready; {} failed. {}'.format(len(output), len(errors), 'Cancelled.' if cancelled else 'Done. Close to continue importing.'))
            if errors:
                message = QtWidgets.QMessageBox(self)
                message.setWindowTitle('Conversion report')
                message.setText('{} conversions failed. Successful files remain cached.'.format(len(errors)))
                message.setDetailedText('\n\n'.join(errors))
                message.exec() if hasattr(message, 'exec') else message.exec_()
        self.scanning = False
        self.set_busy(False)
        job.deleteLater()
        if self.auto_import and not job.error and job.result and isinstance(job.result, tuple):
            output, errors, cancelled = job.result
            if output and not errors and not cancelled:
                self.accept()

    def reject(self):
        if self.job is not None:
            self.job.cancelled.set()
            self.status.setText('Cancelling Blender...')
            return
        super().reject()

    def closeEvent(self, event):
        if self.job is not None:
            self.reject()
            event.ignore()
        else:
            event.accept()

    def shutdown(self):
        if self.job is not None:
            self.job.cancelled.set()
            self.job.wait()


def show(sources=None, auto_import=False):
    import hou
    dialog = BlendDialog(sources, hou.qt.mainWindow())
    dialog.auto_import = auto_import
    if auto_import and dialog.exe.text() and Path(dialog.exe.text()).is_file():
        QtCore.QTimer.singleShot(0, dialog.start)
    dialog.exec() if hasattr(dialog, 'exec') else dialog.exec_()
    return dialog.results


def for_import(source):
    settings = QtCore.QSettings('SoulAssetLib', 'BlenderConversion')
    exe = settings.value('executable', blend.detect_blender())
    cache = settings.value('cache', str(blend.default_cache()))
    if exe and Path(exe).is_file():
        hit = blend.cached(source, exe, cache)
        if hit:
            return hit
    return show([source], auto_import=True).get(source)


def prepare_entries(entries):
    """Convert once before import grouping; original library entries stay intact."""
    from dataclasses import replace
    sources = list(dict.fromkeys(e.metadata.get('file') for e in entries
                   if str(e.metadata.get('file', '')).lower().endswith('.blend')))
    if not sources:
        return entries
    settings = QtCore.QSettings('SoulAssetLib', 'BlenderConversion')
    exe = settings.value('executable', blend.detect_blender())
    cache = settings.value('cache', str(blend.default_cache()))
    ready = {s: blend.cached(s, exe, cache) for s in sources} if exe and Path(exe).is_file() else {}
    pending = [s for s in sources if not ready.get(s)]
    if pending:
        ready.update(show(pending, auto_import=True))
    result = []
    for entry in entries:
        source = entry.metadata.get('file')
        if source not in sources:
            result.append(entry)
        elif ready.get(source):
            result.append(replace(entry, asset_type='model', folder_path=str(Path(ready[source]).parent),
                                  metadata={'file': ready[source], 'blend_source': source}))
    return result

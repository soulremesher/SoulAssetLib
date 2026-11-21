"""Inspectable network revisions and atomic restore with a backup of current content."""
import datetime
import hashlib
import json
import os
from pathlib import Path
import uuid


def history_dir(path):
    path = Path(path)
    from soul_asset_browser.asset_identity import known_identifier
    identifier = known_identifier(path)
    if not identifier:
        try:
            identifier = json.loads(path.read_text(encoding='utf-8')).get('soul_asset_id')
        except (ValueError, OSError, AttributeError):
            pass
    # Consolidate revisions inside the standard 'backup' folder to avoid creating extra folders
    return path.parent / 'backup' / (identifier or path.stem)


def versions(path):
    result = []
    path = Path(path)
    h_dir = history_dir(path)
    legacy = path.parent / '.soulassetlib-revisions' / path.stem
    files = set()
    if h_dir.is_dir():
        files.update(h_dir.glob('*.json'))
    if legacy.is_dir():
        files.update(legacy.glob('*.json'))
    legacy_ident = path.parent / '.soulassetlib-revisions'
    if legacy_ident.is_dir():
        files.update(legacy_ident.glob(f"**/{path.stem}*.json"))
    for file in sorted(files, reverse=True):
        try:
            data = json.loads(file.read_text(encoding='utf-8'))
            result.append({'path': str(file), 'name': file.name, 'revision': data.get('revision', 0),
                           'nodes': len(data['nodes']), 'portable': bool(data.get('dependency_manifest')),
                           'note': data.get('revision_note', '')})
        except (ValueError, OSError, KeyError, TypeError):
            continue
    return result


def restore(path, backup):
    path, backup = Path(path).resolve(), Path(backup).resolve()
    legacy = (path.parent / '.soulassetlib-revisions' / path.stem).resolve()
    h_dir = history_dir(path).resolve()
    backup_parent = backup.parent.resolve()
    valid_parents = {h_dir, legacy, (path.parent / 'backup').resolve()}
    from soul_asset_browser.asset_identity import known_identifier
    ident = known_identifier(path)
    if ident:
        valid_parents.add((path.parent / '.soulassetlib-revisions' / ident).resolve())
        valid_parents.add((path.parent / 'backup' / ident).resolve())
    if backup_parent not in valid_parents:
        raise ValueError('Choose a revision belonging to this asset.')
    current = path.read_bytes()
    previous = json.loads(backup.read_text(encoding='utf-8'))
    if not isinstance(previous, dict) or 'nodes' not in previous or 'schema_version' not in previous:
        raise ValueError('The revision is not a saved node network.')
    checksum = hashlib.sha256(current).hexdigest()
    identifier = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S') + '-' + uuid.uuid4().hex[:8]
    directory = history_dir(path)
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / (identifier + '.json')).open('xb') as stream:
        stream.write(current)
    previous['revision'] = int(json.loads(current).get('revision', 0)) + 1
    previous['soul_asset_id'] = json.loads(current).get('soul_asset_id', previous.get('soul_asset_id'))
    previous['revision_note'] = 'Restored from ' + backup.name
    temporary = directory / (identifier + '.tmp')
    try:
        temporary.write_text(json.dumps(previous, indent=2), encoding='utf-8')
        if hashlib.sha256(path.read_bytes()).hexdigest() != checksum:
            raise ValueError('The asset changed while restoring; refresh and retry.')
        os.replace(temporary, path)
    finally:
        if temporary.exists(): temporary.unlink()
    return previous['revision']


def show(path, on_restored=None, read_only=False):
    import hou
    try:
        from PySide6 import QtWidgets
    except ImportError:
        from PySide2 import QtWidgets
    dialog = QtWidgets.QDialog(hou.qt.mainWindow())
    dialog.setWindowTitle('Revision history - ' + Path(path).stem)
    dialog.resize(760, 400)
    layout = QtWidgets.QVBoxLayout(dialog)
    layout.addWidget(QtWidgets.QLabel('Restoring creates a new revision and preserves the current network. Scene copies stay unchanged.'))
    table = QtWidgets.QListWidget()
    rows = versions(path)
    for row in rows:
        table.addItem('Revision {} | {} nodes | {} | {} {}'.format(row['revision'], row['nodes'],
                      'portable' if row['portable'] else 'referenced files', row['name'], row['note']))
    layout.addWidget(table)
    status = QtWidgets.QLabel('{} saved revisions'.format(len(rows)))
    layout.addWidget(status)
    restore_button = QtWidgets.QPushButton('Restore selected revision')
    restore_button.setEnabled(not read_only)
    def apply():
        index = table.currentRow()
        if index < 0: return
        if QtWidgets.QMessageBox.question(dialog, 'Restore revision', 'Restore this network as a new revision?',
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No, QtWidgets.QMessageBox.No) != QtWidgets.QMessageBox.Yes:
            return
        try:
            number = restore(path, rows[index]['path'])
            status.setText('Restored as revision {}.'.format(number))
            if on_restored: on_restored()
            dialog.accept()
        except Exception as exc:
            QtWidgets.QMessageBox.warning(dialog, 'Restore failed', str(exc))
    restore_button.clicked.connect(apply)
    layout.addWidget(restore_button)
    dialog.exec() if hasattr(dialog, 'exec') else dialog.exec_()

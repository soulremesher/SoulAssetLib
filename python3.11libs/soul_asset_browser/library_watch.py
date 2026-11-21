"""Debounced local-library watching; remote/offline roots retain manual refresh."""
from collections import deque
import os
import time
try:
    from PySide6 import QtCore, QtWidgets
except ImportError:
    from PySide2 import QtCore, QtWidgets
from .asset_identity import representative
from .incremental import under


def snapshot(path):
    result = {}
    try:
        with os.scandir(path) as items:
            for item in items:
                if item.name.startswith('.'):
                    continue
                stat = item.stat(follow_symlinks=False)
                result[item.path] = (stat.st_size, stat.st_mtime_ns, item.is_dir(follow_symlinks=False))
    except OSError:
        pass
    return result


def watch_targets(entries):
    """Build a deduplicated watch plan without filesystem calls on the UI thread."""
    directories, files, providers = set(), set(), {}
    for entry in entries:
        provider = entry.library
        if provider is None:
            continue
        key = id(provider)
        if key not in providers:
            providers[key] = not getattr(provider, '_remote_backed', lambda: False)()
        if not providers[key]:
            continue
        root = os.path.abspath(provider.root)
        folder = os.path.abspath(entry.folder_path)
        if root.startswith('\\\\') or folder.startswith('\\\\'):
            continue
        directories.add(root)
        path = folder
        while path not in directories and under(path, root):
            directories.add(path)
            parent = os.path.dirname(path)
            if parent == path:
                break
            path = parent
        source = representative(entry)
        if source and not source.startswith('\\\\'):
            files.add(os.path.abspath(source))
    file_targets = {f for f in (files - directories) if os.path.dirname(f) not in directories}
    if len(file_targets) > 128:
        file_targets = set()
    return directories, file_targets


class ScopedWatcherSuppression:
    """Temporarily suppress live-index filesystem watcher events for *paths*
    while SoulAssetLib performs self-initiated moves/renames/deletes."""

    def __init__(self, owner, paths=()):
        self._owner = owner
        self._paths = [os.path.normcase(os.path.abspath(p)) for p in paths if p]

    def __enter__(self):
        sup = getattr(self._owner, '_watch_suppressed', None)
        if sup is None:
            sup = {}
            self._owner._watch_suppressed = sup
        for p in self._paths:
            sup[p] = sup.get(p, 0) + 1
        pending = getattr(self._owner, '_watch_pending', None)
        if pending:
            pending_keep = {
                p for p in pending
                if not any(self._is_under_or_equal(p, s) for s in self._paths)
            }
            self._owner._watch_pending = pending_keep
            if not pending_keep and hasattr(self._owner, '_watch_timer'):
                self._owner._watch_timer.stop()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        sup = getattr(self._owner, '_watch_suppressed', None)
        if sup:
            for p in self._paths:
                cnt = sup.get(p, 0)
                if cnt <= 1:
                    sup.pop(p, None)
                else:
                    sup[p] = cnt - 1
        # Absorb queued OS directoryChanged/fileChanged notifications delivered asynchronously after exit.
        until_map = getattr(self._owner, '_watch_suppressed_until', None)
        if until_map is None:
            until_map = {}
            self._owner._watch_suppressed_until = until_map
        deadline = time.monotonic() + 0.35
        for p in self._paths:
            if deadline > until_map.get(p, 0.0):
                until_map[p] = deadline
        pending = getattr(self._owner, '_watch_pending', None)
        if pending:
            self._owner._watch_pending = {
                p for p in pending
                if not any(self._is_under_or_equal(p, s) for s in self._paths)
            }
        snaps = getattr(self._owner, '_watch_snapshots', None)
        if snaps is not None:
            for p in self._paths:
                if p in snaps and os.path.isdir(p):
                    snaps[p] = snapshot(p)
        if hasattr(self._owner, '_sync_library_watch') and hasattr(self._owner, '_all_entries'):
            try:
                self._owner._sync_library_watch()
            except Exception:
                pass
        return False

    @staticmethod
    def _is_under_or_equal(path: str, root: str) -> bool:
        try:
            np = os.path.normcase(os.path.abspath(path))
            nr = os.path.normcase(os.path.abspath(root))
            return np == nr or np.startswith(nr + os.sep)
        except Exception:
            return False


class LibraryWatchMixin:
    def _suppress_watch(self, paths=()):
        return ScopedWatcherSuppression(self, paths)

    def _is_watch_suppressed(self, path: str) -> bool:
        sup = getattr(self, '_watch_suppressed', None)
        until_map = getattr(self, '_watch_suppressed_until', None)
        if not sup and not until_map:
            return False
        np = os.path.normcase(os.path.abspath(path))
        if sup:
            for root in sup:
                if np == root or np.startswith(root + os.sep):
                    return True
        if until_map:
            now = time.monotonic()
            expired = [k for k, ts in until_map.items() if ts <= now]
            for k in expired:
                until_map.pop(k, None)
            for root in until_map:
                if np == root or np.startswith(root + os.sep):
                    return True
        return False

    def _sync_library_watch(self):
        if not hasattr(self, '_library_watcher'):
            self._library_watcher = QtCore.QFileSystemWatcher(self)
            self._watch_snapshots, self._watch_pending = {}, set()
            self._watch_timer = QtCore.QTimer(self)
            self._watch_timer.setSingleShot(True)
            self._watch_timer.setInterval(900)
            self._watch_timer.timeout.connect(self._flush_library_watch)
            self._watch_install_timer = QtCore.QTimer(self)
            self._watch_install_timer.setSingleShot(True)
            self._watch_install_timer.timeout.connect(self._install_watch_batch)
            self._library_watcher.directoryChanged.connect(self._directory_changed)
            self._library_watcher.fileChanged.connect(self._file_changed)
            QtWidgets.QApplication.instance().aboutToQuit.connect(self._watch_timer.stop)
            QtWidgets.QApplication.instance().aboutToQuit.connect(self._watch_install_timer.stop)
        current = self._library_watcher.directories() + self._library_watcher.files()
        directories, files = (watch_targets(self._all_entries) if getattr(self, '_live_index_enabled', True)
                              else (set(), set()))
        wanted = directories | files
        removed = set(current) - wanted
        if removed:
            self._library_watcher.removePaths(list(removed))
            for path in removed:
                self._watch_snapshots.pop(path, None)
        added = wanted - set(current)
        self._watch_install_queue = deque(sorted(added & directories) + sorted(added - directories))
        self._watch_directory_targets = directories
        self._watch_install_failed = 0
        self._watch_install_timer.start(0)

    def _install_watch_batch(self):
        # Keep library presentation responsive; Qt registration and initial
        # directory snapshots are installed over event-loop turns.
        queue = self._watch_install_queue
        batch = []
        while queue and len(batch) < 24:
            batch.append(queue.popleft())
        failed = set(self._library_watcher.addPaths(batch)) if batch else set()
        self._watch_install_failed += len(failed)
        for path in batch:
            if path not in failed and path in self._watch_directory_targets:
                self._watch_snapshots[path] = snapshot(path)
        if queue:
            self._watch_install_timer.start(1)
            return
        count = self._watch_install_failed
        _btn = getattr(self, '_live_index_button', None)
        if _btn is not None:
            _btn.setToolTip('Watch local source files/folders and rescan changed asset subtrees. Remote libraries use manual refresh.' +
                (' {} paths could not be watched; refresh those manually.'.format(count) if count else ''))

    def _directory_changed(self, directory):
        if self._is_watch_suppressed(directory):
            return
        before = self._watch_snapshots.get(directory, {})
        after = snapshot(directory)
        self._watch_snapshots[directory] = after
        self._watch_pending.update(p for p in before.keys() | after.keys() if before.get(p) != after.get(p))
        if self._watch_pending: self._watch_timer.start()

    def _file_changed(self, path):
        if self._is_watch_suppressed(path):
            return
        self._watch_pending.add(path)
        self._watch_timer.start()

    def _flush_library_watch(self):
        changed, self._watch_pending = self._watch_pending, set()
        if not getattr(self, '_live_index_enabled', True): return
        groups = {}
        for path in changed:
            provider = self._provider_for_path(path)
            if provider is not None:
                groups.setdefault(provider, []).append(path)
        for provider, paths in groups.items():
            self._reload_library(provider, force=True, changed_paths=paths)

    def _toggle_live_index(self, checked):
        self._live_index_enabled = checked
        self._sync_library_watch()

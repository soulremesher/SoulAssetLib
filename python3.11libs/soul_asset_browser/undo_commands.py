"""Panel-scoped QUndoCommand subclasses for SoulAssetLib filesystem operations.

Each command captures the *before* and *after* state of an action that the
handler has ALREADY performed, so the first call to ``redo()`` (triggered
by ``QUndoStack.push()``) is a no-op. Subsequent ``undo()`` / ``redo()``
calls replay the captured state.

If a filesystem reversal fails (target relocked, file re-claimed, etc.)
the command marks itself obsolete and forces a full library reload so
the UI never shows stale tiles for paths that no longer reflect reality.
"""

import os
import shutil
from . import usd_catalog

try:
    from PySide6.QtGui import QUndoCommand
    _PYSIDE6 = True
except ImportError:
    from PySide2.QtWidgets import QUndoCommand
    _PYSIDE6 = False


def _notify_failure(action: str, err: Exception) -> None:
    try:
        import hou
        hou.ui.displayMessage(
            'Could not {}: {}'.format(action, err),
            severity=hou.severityType.Warning,
            title='SoulAssetLib',
        )
    except Exception:
        pass


def _refresh_panel(panel, removed_path: str = '') -> None:
    """Re-sync UI with on-disk reality after an undo/redo.

    If *removed_path* is set, the nav tree is re-anchored to the parent
    after the reload — same pattern as ``_on_delete_directory_requested``:
    set the saved scan path to the parent so restore-selection has a
    valid target, and fall back to ``select_folder_path(parent)`` if
    nothing got selected by the rescan.

    Important: ``_load_libraries`` (async) clobbers ``_saved_scan_path``
    at the top of its body and the post-load fallback runs before the
    async worker finishes, so the tree still shows the doomed folder
    selected when ``selectedItems()`` is checked. Prefer the synchronous
    ``_reload_library`` whenever we can pin to a single provider — it
    rebuilds the tree inline so the fallback works.
    """
    import os as _os
    from . import session_snapshot
    from .main_panel import _USER_LIBS_FILE
    session_snapshot.invalidate(_USER_LIBS_FILE)
    if removed_path:
        labels = panel._nav_tree.selected_path()
        if labels:
            labels = labels[:-1]
        panel._saved_scan_path = labels
    if hasattr(panel, '_lib_table') and panel._lib_table is not None:
        try:
            panel._refresh_lib_table()
        except Exception:
            pass

    provider = None
    if removed_path:
        # _provider_for_path matches against the library root, so it still
        # works after removed_path has been deleted from disk.
        provider = panel._provider_for_path(removed_path)
        if provider is None:
            parent = _os.path.dirname(_os.path.normpath(removed_path))
            if parent:
                provider = panel._provider_for_path(parent)
    if provider is not None:
        panel._reload_library(provider, force=True)
    else:
        panel._load_libraries(force=True)

    if removed_path and not panel._nav_tree.selectedItems():
        parent = _os.path.dirname(_os.path.normpath(removed_path))
        if not (parent and panel._nav_tree.select_folder_path(parent)):
            panel._nav_entries = []
            panel._apply_filter()


class _SkipFirstRedo(QUndoCommand):
    """``QUndoStack.push()`` runs ``redo()`` once at push time, but the
    action handler has already executed the action. Skip the first call so
    ``push()`` becomes a pure record."""

    def __init__(self, text: str):
        super().__init__(text)
        self._first_redo = True

    def redo(self):
        if self._first_redo:
            self._first_redo = False
            return
        self._do_redo()

    def undo(self):
        self._do_undo()

    def _do_redo(self):
        raise NotImplementedError

    def _do_undo(self):
        raise NotImplementedError


class MoveAssetsCommand(_SkipFirstRedo):
    """Reverse of ``_on_asset_move_requested``.

    ``file_pairs`` and ``sidecar_pairs`` capture only the moves that
    actually succeeded — partial-failure pairs are filtered by the caller.
    """

    def __init__(self, panel, file_pairs, sidecar_pairs, favs_before, favs_after):
        super().__init__('Move assets')
        self._panel = panel
        self._file_pairs = list(file_pairs)
        self._sidecar_pairs = list(sidecar_pairs)
        self._favs_before = set(favs_before)
        self._favs_after = set(favs_after)

    def _do_redo(self):
        try:
            for src, dst in self._file_pairs:
                shutil.move(src, dst)
                usd_catalog.move_cap_saves(src, dst)
            for src, dst in self._sidecar_pairs:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.move(src, dst)
                usd_catalog.move_cap_saves(src, dst)
        except Exception as e:
            _notify_failure('redo move', e)
            self.setObsolete(True)
            _refresh_panel(self._panel)
            return
        self._panel._favorites = set(self._favs_after)
        self._panel._save_favorites_state()
        _refresh_panel(self._panel)

    def _do_undo(self):
        try:
            for src, dst in reversed(self._sidecar_pairs):
                shutil.move(dst, src)
                usd_catalog.move_cap_saves(dst, src)
            for src, dst in reversed(self._file_pairs):
                shutil.move(dst, src)
                usd_catalog.move_cap_saves(dst, src)
        except Exception as e:
            _notify_failure('undo move', e)
            self.setObsolete(True)
            _refresh_panel(self._panel)
            return
        self._panel._favorites = set(self._favs_before)
        self._panel._save_favorites_state()
        _refresh_panel(self._panel)


class RenameDirectoryCommand(_SkipFirstRedo):
    """Reverse of ``_on_rename_directory_requested``.

    Captures snapshots of ``_user_libs`` and ``_favorites`` because a
    rename of a library root can mutate both (entry path, entry name,
    favorite tuples keyed on lib name + folder).
    """

    def __init__(self, panel, old_path, new_path,
                 libs_before, libs_after, favs_before, favs_after):
        super().__init__('Rename directory')
        self._panel = panel
        self._old_path = old_path
        self._new_path = new_path
        self._libs_before = [dict(e) for e in libs_before]
        self._libs_after = [dict(e) for e in libs_after]
        self._favs_before = set(favs_before)
        self._favs_after = set(favs_after)

    def _do_redo(self):
        try:
            os.rename(self._old_path, self._new_path)
        except OSError as e:
            _notify_failure('redo rename', e)
            self.setObsolete(True)
            _refresh_panel(self._panel)
            return
        self._restore_state(self._libs_after, self._favs_after,
                            removed_path=self._old_path)
        usd_catalog.move_cap_saves(self._old_path, self._new_path)

    def _do_undo(self):
        try:
            os.rename(self._new_path, self._old_path)
        except OSError as e:
            _notify_failure('undo rename', e)
            self.setObsolete(True)
            _refresh_panel(self._panel)
            return
        self._restore_state(self._libs_before, self._favs_before,
                            removed_path=self._new_path)
        usd_catalog.move_cap_saves(self._new_path, self._old_path)

    def _restore_state(self, libs_snapshot, favs_snapshot, removed_path=''):
        restored_libs = [dict(entry) for entry in libs_snapshot]
        renamed = {}
        for row, (current, restored) in enumerate(zip(self._panel._user_libs, restored_libs)):
            if current.get('name', '') != restored.get('name', ''):
                requested = restored.get('name', '')
                restored['name'] = self._panel._migrate_lib_name(current.get('name', ''), requested, exclude_row=row)
                renamed[requested] = restored['name']
        self._panel._user_libs[:] = restored_libs
        # _refresh_panel can reload through the LIVE provider, which still holds the pre-undo override map
        for row in self._panel._user_libs:
            self._panel._set_numbered_map(row, row.get('numbered_files') or {})
        self._panel._save_user_libs_config()
        self._panel._favorites = {(renamed.get(lib, lib), folder, name) for lib, folder, name in favs_snapshot}
        self._panel._save_favorites_state()
        _refresh_panel(self._panel, removed_path=removed_path)


class MoveDirectoryCommand(_SkipFirstRedo):
    """Reverse of ``_on_folder_move_requested``.

    Captures favorites snapshots because folder-move rewrites favorite
    tuples keyed on folder path (``_rewrite_favorite_folder``). Reload +
    re-selection mirror the handler rather than going through the generic
    ``_refresh_panel`` re-anchor, so the moved folder stays selected.
    """

    def __init__(self, panel, src_folder, dst_folder, favs_before, favs_after):
        super().__init__('Move folder')
        self._panel = panel
        self._src = src_folder
        self._dst = dst_folder
        self._favs_before = set(favs_before)
        self._favs_after = set(favs_after)

    def _do_redo(self):
        if self._apply_move(self._src, self._dst):
            self._restore(self._favs_after, select=self._dst)

    def _do_undo(self):
        if self._apply_move(self._dst, self._src):
            self._restore(self._favs_before, select=self._src)

    def _apply_move(self, src, dst):
        if not os.path.isdir(src) or os.path.exists(dst):
            _notify_failure('move folder',
                            OSError('source missing or target exists'))
            self.setObsolete(True)
            _refresh_panel(self._panel)
            return False
        try:
            shutil.move(src, dst)
            usd_catalog.move_cap_saves(src, dst)
        except Exception as e:
            _notify_failure('move folder', e)
            self.setObsolete(True)
            _refresh_panel(self._panel)
            return False
        # directional and idempotent, so the reverse move remaps the override back — no snapshot needed
        if self._panel._rewrite_numbered_override(src, dst):
            self._panel._save_user_libs_config()
        bp = getattr(self._panel, '_browse_path', '')
        if bp:
            from soul_path_utils import path_under
            n_bp = os.path.normcase(os.path.normpath(bp))
            n_src = os.path.normcase(os.path.normpath(src))
            if path_under(n_bp, n_src):
                self._panel._browse_path = ''
        return True

    def _restore(self, favs_snapshot, select):
        self._panel._favorites = set(favs_snapshot)
        self._panel._save_favorites_state()
        provs = set()
        for p in (self._src, self._dst):
            prov = self._panel._provider_for_path(p)
            if prov is not None:
                provs.add(prov)
        for prov in provs:
            self._panel._reload_library(prov, force=True)
        self._panel._select_folder_after_reload(select)


class LibraryConfigCommand(_SkipFirstRedo):
    """Reverse of add / remove / reorder operations on the Libraries tab.

    Pure config + favorites snapshot — no filesystem ops, since library
    rows just point at folders that already exist on disk. Both ``redo``
    and ``undo`` swap ``_user_libs`` and ``_favorites`` for the captured
    snapshot, save, rebuild the table, and trigger a library rescan.
    """

    def __init__(self, panel, libs_before, libs_after, favs_before, favs_after, label):
        super().__init__(label)
        self._panel = panel
        self._libs_before = [dict(e) for e in libs_before]
        self._libs_after = [dict(e) for e in libs_after]
        self._favs_before = set(favs_before)
        self._favs_after = set(favs_after)

    def _do_redo(self):
        self._restore(self._libs_after, self._favs_after)

    def _do_undo(self):
        self._restore(self._libs_before, self._favs_before)

    def _restore(self, libs_snapshot, favs_snapshot):
        self._panel._user_libs[:] = [dict(e) for e in libs_snapshot]
        self._panel._save_user_libs_config()
        if set(self._panel._favorites) != favs_snapshot:
            self._panel._favorites = set(favs_snapshot)
            self._panel._save_favorites_state()
        if hasattr(self._panel, '_lib_table') and self._panel._lib_table is not None:
            try:
                self._panel._refresh_lib_table()
            except Exception:
                pass
        self._panel._load_libraries(force=True)


class CreateDirectoryCommand(_SkipFirstRedo):
    """Reverse of ``_on_new_directory_requested``.

    ``file_pairs`` is the (possibly empty) set of asset files moved into
    the new folder. Undo reverses the moves first, then ``os.rmdir``s the
    (now-empty) new folder. If the folder picked up unexpected content
    after the action, the rmdir silently no-ops to avoid surprise deletes.
    """

    def __init__(self, panel, new_path, file_pairs, favs_before, favs_after):
        super().__init__('Create directory')
        self._panel = panel
        self._new_path = new_path
        self._file_pairs = list(file_pairs)
        self._favs_before = set(favs_before)
        self._favs_after = set(favs_after)

    def _do_redo(self):
        try:
            os.makedirs(self._new_path, exist_ok=False)
            for src, dst in self._file_pairs:
                shutil.move(src, dst)
                usd_catalog.move_cap_saves(src, dst)
        except Exception as e:
            _notify_failure('redo create folder', e)
            self.setObsolete(True)
            _refresh_panel(self._panel)
            return
        self._panel._favorites = set(self._favs_after)
        self._panel._save_favorites_state()
        _refresh_panel(self._panel)

    def _do_undo(self):
        try:
            for src, dst in reversed(self._file_pairs):
                shutil.move(dst, src)
                usd_catalog.move_cap_saves(dst, src)
        except Exception as e:
            _notify_failure('undo create folder', e)
            self.setObsolete(True)
            _refresh_panel(self._panel)
            return
        if os.path.isdir(self._new_path):
            try:
                os.rmdir(self._new_path)
            except OSError:
                pass
        self._panel._favorites = set(self._favs_before)
        self._panel._save_favorites_state()
        _refresh_panel(self._panel, removed_path=self._new_path)

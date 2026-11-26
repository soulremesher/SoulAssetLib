"""FX-Console-style quick-search palette with interactive Houdini placement."""
from __future__ import annotations

import json
import os
import re
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from .favorites import entry_key as favorite_entry_key, load_favorites
from .project_collections import asset_key

TYPE_PREFIXES = {
    'm': frozenset(('material', 'pbr')),
    'g': frozenset(('model', 'plant')),
    'h': frozenset(('hdri',)),
    't': frozenset(('texture', 'atlas')),
    'n': frozenset(('node_tree',)),
    'a': frozenset(('audio',)),
    'f': None,  # favorites filter
}

_TOKEN_SPLIT_RE = re.compile(r'[^a-z0-9]+')
_RECENT_KEYS: List[Tuple[str, str, str]] = []
_MAX_RECENT = 30
_ACTIVE_DIALOG = None
_PLACING = False


def record_recent_entry(entry) -> None:
    """Remember *entry* as recently placed for search result boosting."""
    if entry is None:
        return
    key = favorite_entry_key(entry)
    if key in _RECENT_KEYS:
        _RECENT_KEYS.remove(key)
    _RECENT_KEYS.insert(0, key)
    del _RECENT_KEYS[_MAX_RECENT:]


def recent_keys() -> Tuple[Tuple[str, str, str], ...]:
    return tuple(_RECENT_KEYS)


def parse_query(raw: str) -> Tuple[Optional[str], List[str]]:
    """Parse optional leading type prefix ('m:', 'g:', 'h:', 't:', 'n:', 'a:', 'f:') and tokens."""
    if not raw:
        return None, []
    parts = raw.strip().split()
    if not parts:
        return None, []

    prefix: Optional[str] = None
    first = parts[0]
    if len(first) >= 2 and first[1] == ':' and first[0].lower() in TYPE_PREFIXES:
        prefix = first[0].lower()
        rest = first[2:]
        parts = ([rest] if rest else []) + parts[1:]

    tokens = [p.casefold() for p in parts if p]
    return prefix, tokens


def _entry_tags(entry, tag_lookup: Optional[Dict[str, Iterable[str]]]) -> Tuple[str, ...]:
    tags: List[str] = []
    seen = set()

    def _add(val):
        if not val:
            return
        s = str(val).casefold().strip()
        if s and s not in seen:
            seen.add(s)
            tags.append(s)

    if tag_lookup:
        k = getattr(entry, '_soul_asset_key', None) or asset_key(entry)
        for t in tag_lookup.get(k, ()):
            _add(t)

    for t in getattr(entry, '_filter_tags', ()):
        _add(t)

    meta = getattr(entry, 'metadata', None) or {}
    for field in ('tags', 'categories', 'keywords', 'source_tags'):
        vals = meta.get(field)
        if isinstance(vals, str):
            vals = vals.split(',')
        if isinstance(vals, (list, tuple, set)):
            for v in vals:
                _add(v)
    return tuple(tags)


def score_entry(
    entry,
    tokens: Sequence[str],
    tags_for_entry: Iterable[str] = (),
    recent_rank: Optional[int] = None,
    is_favorite: bool = False,
) -> Optional[float]:
    """Return relevance score for *entry* against *tokens*, or None if excluded."""
    asset_type = (getattr(entry, 'asset_type', '') or '').casefold()
    if asset_type == 'folder':
        return None

    name = (getattr(entry, 'name', '') or '').casefold()
    name_words = [w for w in _TOKEN_SPLIT_RE.split(name) if w]
    tags = [str(t).casefold() for t in (tags_for_entry or ())]
    folder = (getattr(entry, 'folder_path', '') or '').replace('\\', '/').casefold()
    lib_obj = getattr(entry, 'library', None)
    lib_name = (getattr(lib_obj, 'name', '') or '').casefold()

    total = 0.0
    if not tokens:
        total = 10.0
    else:
        for tok in tokens:
            if name == tok:
                best = 120.0
            elif name.startswith(tok):
                best = 90.0
            elif any(w.startswith(tok) for w in name_words):
                best = 70.0
            elif tok in name:
                best = 50.0
            elif any(t == tok for t in tags):
                best = 55.0
            elif any(tok in t for t in tags):
                best = 35.0
            elif tok in folder:
                best = 20.0
            elif tok in lib_name:
                best = 15.0
            elif tok in asset_type:
                best = 12.0
            else:
                return None
            total += best

    if is_favorite:
        total += 8.0
    if recent_rank is not None:
        total += max(1.0, 25.0 - float(recent_rank))
    return total


def search_entries(
    entries: Iterable,
    query: str,
    *,
    tag_lookup: Optional[Dict[str, Iterable[str]]] = None,
    favorites: Optional[set] = None,
    recent_keys_seq: Optional[Sequence[Tuple[str, str, str]]] = None,
    limit: int = 30,
) -> List:
    """Filter, rank, and slice *entries* for *query*."""
    prefix, tokens = parse_query(query)
    favs = favorites if favorites is not None else set()
    recent_list = recent_keys_seq if recent_keys_seq is not None else _RECENT_KEYS
    recent_map = {k: idx for idx, k in enumerate(recent_list)}
    allowed_types = TYPE_PREFIXES.get(prefix) if prefix else None

    scored = []
    for entry in entries or ():
        atype = (getattr(entry, 'asset_type', '') or '').casefold()
        if atype == 'folder':
            continue
        if prefix == 'f':
            if favorite_entry_key(entry) not in favs:
                continue
        elif allowed_types is not None and atype not in allowed_types:
            continue

        ekey = favorite_entry_key(entry)
        is_fav = ekey in favs
        tags = _entry_tags(entry, tag_lookup)
        sc = score_entry(
            entry,
            tokens,
            tags_for_entry=tags,
            recent_rank=recent_map.get(ekey),
            is_favorite=is_fav,
        )
        if sc is None:
            continue
        lib_name = (getattr(getattr(entry, 'library', None), 'name', '') or '').casefold()
        scored.append((-sc, (getattr(entry, 'name', '') or '').casefold(), lib_name, entry))

    scored.sort(key=lambda item: (item[0], item[1], item[2]))
    return [item[3] for item in scored[:limit]]


def _package_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _load_config_dict() -> dict:
    cfg_path = os.path.join(_package_root(), 'user_libraries.json')
    try:
        if os.path.isfile(cfg_path):
            with open(cfg_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _extract_panel_tags(panel_content) -> Dict[str, Iterable[str]]:
    store = getattr(panel_content, '_tag_store', None)
    if store is None:
        return {}
    try:
        return store.assignments()
    except Exception:
        return {}


def collect_available_entries():
    """Return (entries, panel_content, favorites, tag_lookup) without forcing a disk scan."""
    panel_content = None
    try:
        import hou
        shell = getattr(hou.session, 'soul_asset_browser_panel', None)
        panel_content = getattr(shell, '_content', None)
    except Exception:
        panel_content = None

    if panel_content is not None and getattr(panel_content, '_all_entries', None):
        return (
            list(panel_content._all_entries),
            panel_content,
            set(getattr(panel_content, '_favorites', ())),
            _extract_panel_tags(panel_content),
        )

    # Panel hasn't been opened yet — read disk scan caches cleanly without blocking.
    from . import library_paths, machine_config
    from .libraries.generic import GenericLibraryProvider
    from .scan_cache import load_scan_cache
    from .tag_index import TagStore

    machine_config.apply_env(machine_config.load())
    disabled = set(machine_config.disabled_names())
    cfg = _load_config_dict()
    pkg_root = _package_root()
    scan_dir = os.path.join(os.environ.get('SOUL_ASSET_BROWSER', '') or pkg_root, 'cache', 'scan')
    prefer_16bit = bool(cfg.get('prefer_16bit_textures', False))
    numbered_default = cfg.get('numbered_files_default', 'auto')

    entries = []
    for lib in cfg.get('libraries', []) or []:
        lib_name = lib.get('name', '')
        if lib_name in disabled:
            continue
        lib_path = library_paths.root(lib)
        if not lib_path:
            continue
        if not lib_name:
            lib_name = os.path.basename(lib_path)
        provider = GenericLibraryProvider(
            lib_name,
            lib_path,
            read_only=bool(lib.get('read_only', False)),
            ignore_patterns=lib.get('ignore', ''),
            ignore_dir_patterns=lib.get('ignore_dirs', ''),
            prefer_16bit=prefer_16bit,
            numbered_files=lib.get('numbered_files') or {},
            default_numbered_mode=numbered_default,
        )
        cached = load_scan_cache(provider, scan_dir)
        if cached:
            entries.extend(cached)

    favs = load_favorites(os.path.join(pkg_root, 'favorites.json'))
    tag_lookup: Dict[str, Iterable[str]] = {}
    tag_db = os.path.join(pkg_root, 'asset_tags.sqlite3')
    if os.path.isfile(tag_db):
        try:
            tag_lookup = TagStore(tag_db).assignments()
        except Exception:
            tag_lookup = {}

    return entries, panel_content, favs, tag_lookup


def _target_network_editor():
    import hou

    desktop = hou.ui.curDesktop()
    if desktop is None:
        return None
    pane = desktop.paneTabUnderCursor()
    if pane is not None and pane.type() == hou.paneTabType.NetworkEditor:
        return pane
    return desktop.paneTabOfType(hou.paneTabType.NetworkEditor)


def _standalone_loader():
    from .asset_loader import AssetLoader, _DEFAULT_IMPORT_SETTINGS
    from .renderers.karma import KarmaBuilder
    from . import library_paths, machine_config

    machine_config.apply_env(machine_config.load())
    cfg = _load_config_dict()
    loader = AssetLoader()
    loader.register_renderer(KarmaBuilder())
    prefs = dict(_DEFAULT_IMPORT_SETTINGS)
    prefs.update(cfg)
    loader.configure(prefs)
    libs = cfg.get('libraries', []) or []
    if libs:
        loader.set_path_roots(library_paths.path_roots(libs))
    return loader, cfg


def import_entry_interactive(entry, panel_content=None) -> bool:
    """Prompt interactive node placement in the active Network Editor and import *entry*."""
    global _PLACING
    if entry is None or _PLACING:
        return False

    import hou

    _PLACING = True
    try:
        pane = _target_network_editor()
        pos = None
        if pane is not None:
            try:
                pane.setIsCurrentTab()
            except Exception:
                pass
            try:
                if not pane.listMode():
                    pos = pane.selectPosition()
                    if pos is None:
                        return False
            except (hou.OperationInterrupted, KeyboardInterrupt):
                return False

        if panel_content is not None:
            loader = panel_content._loader
            renderer = getattr(panel_content, '_default_renderer', 'Karma') or 'Karma'
            use_abs = bool(getattr(panel_content, '_use_absolute_paths', False))
            if not loader.ensure_local([entry]):
                return False
        else:
            loader, cfg = _standalone_loader()
            renderer = cfg.get('default_renderer', 'Karma') or 'Karma'
            use_abs = bool(cfg.get('use_absolute_paths', False))
            if not loader.ensure_local([entry]):
                return False

        loader.set_drop_net_pos(pane, pos)
        try:
            with hou.undos.group('SoulAssetLib: Quick Place'):
                loader.begin_batch()
                try:
                    if panel_content is not None and hasattr(panel_content, '_load_guarded'):
                        panel_content._load_guarded(
                            [entry.name],
                            lambda: loader.load(entry, renderer, use_absolute=use_abs),
                        )
                    else:
                        loader.load(entry, renderer, use_absolute=use_abs)
                finally:
                    loader.end_batch()
        finally:
            loader.set_drop_net_pos(None, None)

        if panel_content is not None:
            for fn_name, args in (
                ('_show_import_notes', ()),
                ('_refresh_sync_after_load', ([entry],)),
            ):
                fn = getattr(panel_content, fn_name, None)
                if callable(fn):
                    try:
                        fn(*args)
                    except Exception:
                        pass
            pop_err = getattr(loader, 'pop_renderer_unavailable', None)
            warn_err = getattr(panel_content, '_warn_renderer_unavailable', None)
            if callable(pop_err) and callable(warn_err):
                try:
                    err = pop_err()
                    if err:
                        warn_err(err)
                except Exception:
                    pass

        record_recent_entry(entry)
        return True
    finally:
        _PLACING = False


# ---------------------------------------------------------------------------
# Frameless Qt Quick-Search Popup
# ---------------------------------------------------------------------------

def _cache_root(panel_content) -> str:
    if panel_content is not None:
        val = getattr(panel_content, '_thumbnail_cache_path', '') or ''
        if val:
            return val
    cfg = _load_config_dict()
    val = cfg.get('thumbnail_cache_path', '') or ''
    if val:
        return val
    env = os.environ.get('SOUL_ASSET_BROWSER_CACHE', '')
    if env:
        return env
    return os.path.join(_package_root(), 'cache', 'thumbnails')


def _entry_subtitle(entry) -> str:
    atype = (getattr(entry, 'asset_type', '') or '').upper()
    lib_name = getattr(getattr(entry, 'library', None), 'name', '') or ''
    folder = getattr(entry, 'folder_path', '') or ''
    lib_root = getattr(getattr(entry, 'library', None), 'root', '') or ''
    rel_folder = ''
    if folder and lib_root:
        try:
            rel_folder = os.path.relpath(folder, lib_root)
            if rel_folder == '.':
                rel_folder = ''
        except ValueError:
            rel_folder = os.path.basename(folder)
    elif folder:
        rel_folder = os.path.basename(folder)
    parts = [p for p in (atype, lib_name, rel_folder.replace('\\', '/')) if p]
    return '  •  '.join(parts)


def show_quick_search() -> None:
    """Toggle/open the Quick-Search Assets popup near the cursor."""
    global _ACTIVE_DIALOG

    try:
        from PySide6.QtCore import Qt, QEvent, QSize, QTimer
        from PySide6.QtGui import QCursor, QIcon, QPixmap
        from PySide6.QtWidgets import (
            QApplication, QDialog, QHBoxLayout, QLabel, QLineEdit,
            QListWidget, QListWidgetItem, QPushButton, QVBoxLayout, QWidget,
        )
        pyside6 = True
    except ImportError:
        from PySide2.QtCore import Qt, QEvent, QSize, QTimer
        from PySide2.QtGui import QCursor, QIcon, QPixmap
        from PySide2.QtWidgets import (
            QApplication, QDialog, QHBoxLayout, QLabel, QLineEdit,
            QListWidget, QListWidgetItem, QPushButton, QVBoxLayout, QWidget,
        )
        pyside6 = False

    if _ACTIVE_DIALOG is not None:
        try:
            if _ACTIVE_DIALOG.isVisible():
                _ACTIVE_DIALOG.close()
                return
        except Exception:
            _ACTIVE_DIALOG = None

    from .theme import theme
    from .thumbnail_cache import cached_thumb_if_valid

    entries, panel_content, favorites, tag_lookup = collect_available_entries()
    cache_root = _cache_root(panel_content)

    _POPUP = Qt.WindowType.Popup if pyside6 else Qt.Popup
    _FRAMELESS = Qt.WindowType.FramelessWindowHint if pyside6 else Qt.FramelessWindowHint
    _SC_OVR = QEvent.Type.ShortcutOverride if pyside6 else QEvent.ShortcutOverride
    _KEY_PRESS = QEvent.Type.KeyPress if pyside6 else QEvent.KeyPress
    _RET = Qt.Key.Key_Return if pyside6 else Qt.Key_Return
    _ENT = Qt.Key.Key_Enter if pyside6 else Qt.Key_Enter
    _ESC = Qt.Key.Key_Escape if pyside6 else Qt.Key_Escape
    _UP = Qt.Key.Key_Up if pyside6 else Qt.Key_Up
    _DOWN = Qt.Key.Key_Down if pyside6 else Qt.Key_Down
    _PGUP = Qt.Key.Key_PageUp if pyside6 else Qt.Key_PageUp
    _PGDOWN = Qt.Key.Key_PageDown if pyside6 else Qt.Key_PageDown
    _CTRL = Qt.KeyboardModifier.ControlModifier if pyside6 else Qt.ControlModifier
    _ROLE_ENTRY = Qt.ItemDataRole.UserRole.value if pyside6 else Qt.UserRole
    _NO_SCROLL_H = Qt.ScrollBarPolicy.ScrollBarAlwaysOff if pyside6 else Qt.ScrollBarAlwaysOff
    _HAND = Qt.CursorShape.PointingHandCursor if pyside6 else Qt.PointingHandCursor

    def _hou_parent():
        try:
            import hou
            if hou.isUIAvailable():
                return hou.qt.mainWindow()
        except Exception:
            pass
        return None

    class QuickSearchDialog(QDialog):
        def __init__(self, parent=None):
            super().__init__(parent)
            self._committed = False
            self.setWindowFlags(_POPUP | _FRAMELESS)
            self.setObjectName('SoulQuickSearchPopup')
            self.setMinimumWidth(460)
            self.resize(520, 420)

            self.setStyleSheet(
                f'QDialog#SoulQuickSearchPopup {{'
                f' background: {theme.surface_panel};'
                f' border: 1px solid {theme.border_strong};'
                f' border-radius: {theme.radius_md};'
                f'}}'
                f'QLineEdit#QuickSearchInput {{'
                f' background: {theme.input_bg};'
                f' color: {theme.text_primary};'
                f' border: 1px solid {theme.accent};'
                f' border-radius: {theme.radius_sm};'
                f' padding: 7px 10px;'
                f' font-size: 13px;'
                f'}}'
                f'QListWidget#QuickSearchList {{'
                f' background: {theme.surface_canvas};'
                f' color: {theme.text_primary};'
                f' border: 1px solid {theme.border_subtle};'
                f' border-radius: {theme.radius_sm};'
                f' outline: none;'
                f'}}'
                f'QListWidget#QuickSearchList::item {{'
                f' padding: 5px 8px;'
                f' border-radius: 4px;'
                f'}}'
                f'QListWidget#QuickSearchList::item:selected {{'
                f' background: {theme.menu_selected_bg};'
                f' color: {theme.text_on_dark};'
                f'}}'
                f'QListWidget#QuickSearchList::item:hover:!selected {{'
                f' background: {theme.tab_hover_bg};'
                f'}}'
            )

            root = QVBoxLayout(self)
            root.setContentsMargins(10, 10, 10, 8)
            root.setSpacing(8)

            top_row = QHBoxLayout()
            top_row.setContentsMargins(0, 0, 0, 0)
            top_row.setSpacing(8)

            self._input = QLineEdit(self)
            self._input.setObjectName('QuickSearchInput')
            self._input.setPlaceholderText(
                'Search assets…  (m: mat  g: geo  h: hdri  t: tex  f: fav)'
            )
            self._input.installEventFilter(self)
            self._input.textChanged.connect(self._on_text_changed)

            self._count_lbl = QLabel('', self)
            self._count_lbl.setStyleSheet(theme.secondary_label_style())

            top_row.addWidget(self._input, 1)
            top_row.addWidget(self._count_lbl)
            root.addLayout(top_row)

            self._list = QListWidget(self)
            self._list.setObjectName('QuickSearchList')
            self._list.setHorizontalScrollBarPolicy(_NO_SCROLL_H)
            self._list.setIconSize(QSize(32, 32))
            self._list.setUniformItemSizes(True)
            self._list.itemClicked.connect(self._activate_item)
            root.addWidget(self._list, 1)

            footer = QHBoxLayout()
            footer.setContentsMargins(2, 0, 2, 0)
            footer.setSpacing(8)
            hint = QLabel('Enter: Place node   •   Ctrl+Enter: Browse in Panel   •   Esc: Close', self)
            hint.setStyleSheet(theme.secondary_label_style())

            browse_btn = QPushButton('Open in Browser', self)
            browse_btn.setAutoDefault(False)
            browse_btn.setDefault(False)
            browse_btn.setCursor(_HAND)
            browse_btn.setStyleSheet(theme.secondary_btn_style())
            browse_btn.clicked.connect(self._open_in_browser)

            footer.addWidget(hint, 1)
            footer.addWidget(browse_btn)
            root.addLayout(footer)

            self._populate('')

        def _thumb_icon(self, entry) -> QIcon:
            pp = getattr(entry, 'preview_path', '') or ''
            cached = cached_thumb_if_valid(pp, cache_root) if pp else None
            path = cached or (pp if pp and os.path.isfile(pp) else '')
            if path:
                pm = QPixmap(path)
                if not pm.isNull():
                    return QIcon(pm)
            return QIcon()

        def _on_text_changed(self, text: str) -> None:
            self._populate(text)

        def _populate(self, query: str) -> None:
            self._list.clear()
            matches = search_entries(
                entries,
                query,
                tag_lookup=tag_lookup,
                favorites=favorites,
                limit=30,
            )
            if not entries:
                self._count_lbl.setText('No cached assets')
            else:
                self._count_lbl.setText(f'{len(matches)} shown')

            for entry in matches:
                item = QListWidgetItem(
                    self._thumb_icon(entry),
                    f'{entry.name}\n{_entry_subtitle(entry)}',
                )
                item.setSizeHint(QSize(0, 44))
                item.setData(_ROLE_ENTRY, entry)
                self._list.addItem(item)

            if self._list.count() > 0:
                self._list.setCurrentRow(0)

        def _selected_entry(self):
            item = self._list.currentItem()
            if item is None:
                return None
            return item.data(_ROLE_ENTRY)

        def _activate_item(self, item) -> None:
            if item is None:
                return
            entry = item.data(_ROLE_ENTRY)
            self._place_entry(entry)

        def _place_entry(self, entry) -> None:
            if entry is None or self._committed:
                return
            self._committed = True
            self.close()
            QTimer.singleShot(
                0,
                lambda e=entry, pc=panel_content: import_entry_interactive(e, panel_content=pc),
            )

        def _open_in_browser(self) -> None:
            if self._committed:
                return
            self._committed = True
            query = self._input.text().strip()
            self.close()
            from .pane_toggle import focus_asset_browser
            QTimer.singleShot(0, lambda q=(query or None): focus_asset_browser(search_text=q))

        def _move_selection(self, delta: int) -> None:
            count = self._list.count()
            if count <= 0:
                return
            row = self._list.currentRow()
            if row < 0:
                new_row = 0
            else:
                new_row = max(0, min(count - 1, row + delta))
            self._list.setCurrentRow(new_row)

        def eventFilter(self, obj, ev):
            if obj is self._input:
                etype = ev.type()
                if etype == _SC_OVR and ev.key() in (_RET, _ENT, _ESC, _UP, _DOWN, _PGUP, _PGDOWN):
                    ev.accept()
                    return True
                if etype == _KEY_PRESS:
                    key = ev.key()
                    if key == _ESC:
                        self.close()
                        return True
                    if key == _UP:
                        self._move_selection(-1)
                        return True
                    if key == _DOWN:
                        self._move_selection(1)
                        return True
                    if key == _PGUP:
                        self._move_selection(-6)
                        return True
                    if key == _PGDOWN:
                        self._move_selection(6)
                        return True
                    if key in (_RET, _ENT):
                        if ev.isAutoRepeat():
                            return True
                        if ev.modifiers() & _CTRL:
                            self._open_in_browser()
                        else:
                            self._place_entry(self._selected_entry())
                        return True
            return super().eventFilter(obj, ev)

        def place_near_cursor(self) -> None:
            pos = QCursor.pos()
            screen = QApplication.screenAt(pos) or QApplication.primaryScreen()
            if screen is not None:
                avail = screen.availableGeometry()
                w, h = self.width(), self.height()
                x = max(avail.left() + 8, min(pos.x() - w // 2, avail.right() - w - 8))
                y = max(avail.top() + 8, min(pos.y() - 28, avail.bottom() - h - 8))
                self.move(x, y)

    dlg = QuickSearchDialog(_hou_parent())
    _ACTIVE_DIALOG = dlg
    dlg.place_near_cursor()
    dlg.show()
    dlg.raise_()
    dlg.activateWindow()
    dlg._input.setFocus()

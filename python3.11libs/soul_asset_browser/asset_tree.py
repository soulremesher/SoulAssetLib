import json
import fnmatch
import glob
import os
import re
import sys
import time
from collections import defaultdict
from typing import Dict, List, Optional, Set, Tuple

try:
    from PySide6.QtWidgets import (QTreeWidget, QTreeWidgetItem, QAbstractItemView, QMenu,
                                   QApplication, QStyledItemDelegate, QHeaderView,
                                   QStyleOptionViewItem, QStyle)
    from PySide6.QtCore import Qt, Signal, QByteArray, QMimeData, QEvent, QTimer, QPersistentModelIndex, QRect, QRectF
    from PySide6.QtGui import QDrag, QFont, QBrush, QPen, QPolygonF, QPainter, QPalette
    from PySide6.QtCore import QPointF
    _PYSIDE6 = True
except ImportError:
    from PySide2.QtWidgets import (QTreeWidget, QTreeWidgetItem, QAbstractItemView, QMenu,
                                   QApplication, QStyledItemDelegate, QHeaderView,
                                   QStyleOptionViewItem, QStyle)
    from PySide2.QtCore import Qt, Signal, QByteArray, QMimeData, QEvent, QTimer, QPersistentModelIndex, QRect, QRectF
    from PySide2.QtGui import QDrag, QFont, QBrush, QPen, QPolygonF, QPainter, QPalette
    from PySide2.QtCore import QPointF

from .libraries.base import AssetEntry, LibraryProvider, is_writable_library, rel_dir as _rel_dir
from .theme import theme, _native_chrome, active_theme_qss
from soul_ui_theme import theme_qcolor
from soul_path_utils import path_under

_SINGLE          = QAbstractItemView.SelectionMode.SingleSelection if _PYSIDE6 else QAbstractItemView.SingleSelection
_USER_ROLE       = Qt.ItemDataRole.UserRole                        if _PYSIDE6 else Qt.UserRole
_FOLDER_PATH_ROLE = (Qt.ItemDataRole.UserRole + 1)                 if _PYSIDE6 else (Qt.UserRole + 1)
_ASSET_TYPE_ROLE  = (Qt.ItemDataRole.UserRole + 2)                 if _PYSIDE6 else (Qt.UserRole + 2)
_NAME_ROLE        = (Qt.ItemDataRole.UserRole + 3)                 if _PYSIDE6 else (Qt.UserRole + 3)
_COUNT_ROLE       = (Qt.ItemDataRole.UserRole + 4)                 if _PYSIDE6 else (Qt.UserRole + 4)
_SKIPPED_ROLE     = (Qt.ItemDataRole.UserRole + 5)                 if _PYSIDE6 else (Qt.UserRole + 5)
_NODE_KEY_ROLE    = (Qt.ItemDataRole.UserRole + 6)                 if _PYSIDE6 else (Qt.UserRole + 6)
_SKIPPED_TIP = 'Not scanned on this machine ({}).\nRight-click \u2192 Scan on This Machine to include it.'
_CUSTOM_CM       = Qt.ContextMenuPolicy.CustomContextMenu          if _PYSIDE6 else Qt.CustomContextMenu
_ALIGN_R         = (Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter) if _PYSIDE6 else (Qt.AlignRight | Qt.AlignVCenter)
_ALIGN_L         = (Qt.AlignmentFlag.AlignLeft  | Qt.AlignmentFlag.AlignVCenter) if _PYSIDE6 else (Qt.AlignLeft  | Qt.AlignVCenter)
_EVT_SHORTCUT_OVERRIDE = QEvent.Type.ShortcutOverride              if _PYSIDE6 else QEvent.ShortcutOverride
_COL_NAME, _COL_COUNT = 0, 1

_TYPE_ORDER  = ('material', 'pbr', 'sbsar', 'hdri', 'ies', 'model', 'plant', 'atlas', 'texture', 'vector', 'font', 'audio', 'opencl', 'node_tree')
_TYPE_LABELS = {
    'material':  'Materials',
    'pbr':       'PBR',
    'sbsar':     'SBSAR',
    'hdri':      'HDRIs',
    'ies':       'IES Lights',
    'model':     'Models',
    'plant':     'Plants',
    'atlas':     'Atlases',
    'texture':   'Textures',
    'vector':    'Vectors',
    'font':      'Fonts',
    'audio':     'Audio',
    'opencl':    'OpenCL',
    'node_tree': 'Node Trees',
}

# Separator used in collection_label to denote a sub-group: 'Group — Sub'
_GROUP_SEP = ' \u2014 '


def _is_usd_cache_entry(entry) -> bool:
    """True if the entry lives inside a ``usd/`` sidecar cache folder."""
    pc = entry.metadata.get('productCode', '').replace('\\', '/')
    parts = pc.strip('/').split('/')
    return 'usd' in parts


def is_countable_entry(entry) -> bool:
    """One countable group entry = one grid card. The single shared predicate
    behind every asset count (tree nodes, toolbar counter, free-tier cap) —
    folders and usd/ sidecar caches are not group entries."""
    return entry.asset_type != 'folder' and not _is_usd_cache_entry(entry)


def _is_inside(child: str, parent: str) -> bool:
    """True if *child* is *parent* or any descendant of *parent*."""
    c = os.path.normcase(os.path.normpath(child))
    p = os.path.normcase(os.path.normpath(parent))
    return path_under(c, p)


class _NavRowDelegate(QStyledItemDelegate):
    """Row sizing and adaptive foreground contrast for SoulStory-styled nav rows.
    Selection and hover pills are painted once across the whole row by
    AssetNavTree.drawRow(); this delegate strips native selection/hover fills
    so Qt never splits a row into 3 boxes and enforces readable text contrast."""

    def sizeHint(self, option, index):
        s = super().sizeHint(option, index)
        row_h = theme.nav_lib_row_h if not index.parent().isValid() else theme.nav_row_h
        s.setHeight(max(s.height(), row_h))
        return s

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        _st_sel = QStyle.StateFlag.State_Selected if _PYSIDE6 else QStyle.State_Selected
        _st_hov = QStyle.StateFlag.State_MouseOver if _PYSIDE6 else QStyle.State_MouseOver
        tree = self.parent()
        is_sel = bool(option.state & _st_sel)
        is_hov = False
        if isinstance(tree, QTreeWidget):
            sm = tree.selectionModel()
            if sm is not None and not is_sel:
                is_sel = sm.isRowSelected(index.row(), index.parent())
            hover_idx = getattr(tree, '_hover_row_index', None)
            if hover_idx is not None and hover_idx.isValid():
                is_hov = (hover_idx == index.siblingAtColumn(0))

        _bg_role = Qt.ItemDataRole.BackgroundRole if _PYSIDE6 else Qt.BackgroundRole
        _fg_role = Qt.ItemDataRole.ForegroundRole if _PYSIDE6 else Qt.ForegroundRole
        _elide_r = Qt.TextElideMode.ElideRight if _PYSIDE6 else Qt.ElideRight
        bg_data = index.data(_bg_role)
        has_drop_bg = (isinstance(bg_data, QBrush) and bg_data.style() != (Qt.BrushStyle.NoBrush if _PYSIDE6 else Qt.NoBrush))
        if has_drop_bg:
            tc = getattr(theme, 'text_on_accent', '#ffffff')
        elif is_sel:
            tc = getattr(theme, 'text_on_accent_soft', theme.text_primary)
        elif is_hov:
            tc = theme.text_primary
        elif index.column() == _COL_COUNT or index.data(_fg_role) is not None:
            tc = theme.text_muted
        else:
            tc = theme.text_primary

        painter.save()
        r = QRect(opt.rect).adjusted(4, 0, -6, 0)
        if opt.icon is not None and not opt.icon.isNull() and index.column() == _COL_NAME:
            ico_sz = 16
            iy = r.center().y() - ico_sz // 2
            opt.icon.paint(painter, r.left(), iy, ico_sz, ico_sz)
            r.setLeft(r.left() + ico_sz + 5)

        if opt.text:
            painter.setFont(opt.font)
            painter.setPen(theme_qcolor(tc))
            align = _ALIGN_R if index.column() == _COL_COUNT else _ALIGN_L
            elided = painter.fontMetrics().elidedText(opt.text, _elide_r, max(0, r.width()))
            painter.drawText(r, align, elided)
        painter.restore()


class AssetNavTree(QTreeWidget):
    """
    Navigation tree: Library > Asset Type > Product Code collection.
    Emits filter_changed with the list of entries for the selected node.
    """

    polyhaven_requested = Signal()
    substance_requested = Signal()
    filter_changed           = Signal(list)       # emits List[AssetEntry]
    folder_dropped           = Signal(str)        # emits absolute folder path dropped from OS
    remove_library_requested = Signal(str)        # emits library name for removal
    disable_library_requested = Signal(str)       # emits library name to disable on this machine
    reload_library_requested = Signal(str)        # emits library name to force-rescan just that library
    library_cache_hydrate_requested = Signal(str) # emits library name to pull local (make whole library available offline)
    trust_cache_reload_toggled = Signal(str, bool) # emits (library name, new trust-cache-on-reload state)
    folder_scan_toggled      = Signal(str, bool, str)  # emits (absolute folder path or glob, True = scan it again, label for the stub)
    ne_nodes_dropped         = Signal(list, str)  # emits (list[hou.Node], absolute folder path)
    asset_move_requested     = Signal(list, str)  # emits (list[dict] payloads, target_folder)
    new_directory_requested  = Signal(list, int)  # emits (assets_to_move, mode) where mode = 0 (sub-directory) or 1 (sibling/same-level)
    delete_directory_requested = Signal(str)      # emits absolute folder path to delete
    rename_directory_requested = Signal(str)      # emits absolute folder path to rename
    numbered_files_mode_changed = Signal(str, str)  # emits (absolute folder path, 'auto'|'files'|'frames')
    folder_move_requested      = Signal(str, str) # emits (src_folder, target_parent_folder)
    expansion_state_changed    = Signal(dict)     # emits copy of {node_key: bool} on user toggle

    _ASSET_MIME = 'application/x-soul-asset-json'

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setHeaderHidden(True)
        self.setSelectionMode(_SINGLE)
        self.setAcceptDrops(True)
        self.setDragEnabled(True)
        self.setContextMenuPolicy(_CUSTOM_CM)
        # Quiet-hierarchy density: a right-aligned count column, indent that also
        # insets the top-level chevron, custom chevrons (drawBranches) and a
        # divider (drawRow) replacing Qt's dotted lines + circular toggles.
        self.setColumnCount(2)
        self.setIndentation(theme.nav_indent)
        self.setItemDelegate(_NavRowDelegate(self))
        self._muted_brush = QBrush(theme_qcolor(theme.text_muted))   # rebaked per rebuild in _rebuild
        self._skipped_dirs: dict = {}
        self._widest_count_text = ''   # tracked in _make_node to size the count column
        hdr = self.header()
        _stretch = QHeaderView.ResizeMode.Stretch if _PYSIDE6 else QHeaderView.Stretch
        _fixed = QHeaderView.ResizeMode.Fixed if _PYSIDE6 else QHeaderView.Fixed
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(_COL_NAME, _stretch)
        # Fixed (not ResizeToContents): ResizeToContents re-measures every item on
        # each expand/collapse — a visible stall on a 13k-node tree. Width is set
        # once per rebuild from the widest count (_size_count_column).
        hdr.setSectionResizeMode(_COL_COUNT, _fixed)
        self.setColumnWidth(_COL_COUNT, 56)
        self._expand_map: dict = {}
        self._tree_expanded_state: Dict[str, bool] = {}
        self._saved_selected_key: str = ''
        self._saved_scroll_value: int = 0
        self._expand_save_timer = QTimer(self)
        self._expand_save_timer.setSingleShot(True)
        self._expand_save_timer.setInterval(300)
        self._expand_save_timer.timeout.connect(
            lambda: self.expansion_state_changed.emit(dict(self._tree_expanded_state)))
        self._drop_highlight_item = None  # QTreeWidgetItem currently highlighted for NE drop
        self._readonly_roots: List[str] = []   # normcase'd GSG/Quixel lib roots
        self._drop_interceptor = None          # set by main_panel for outbound drag routing
        self._favorites_keys: set = set()      # (lib_name, normcase'd folder, name) triples
        self._show_counts = True               # append ' (N)' asset counts to node labels
        self._prev_selected_item: Optional[QTreeWidgetItem] = None
        self._substance_watching = False
        self._substance_item: Optional[QTreeWidgetItem] = None
        self._last_online_trigger: dict[str, float] = {}
        self._hover_row_index = QPersistentModelIndex()
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.itemSelectionChanged.connect(self._on_selection_changed)
        self.itemClicked.connect(self._on_item_clicked)
        self.itemExpanded.connect(self._on_item_expansion_changed)
        self.itemCollapsed.connect(self._on_item_expansion_changed)
        self.customContextMenuRequested.connect(self._on_context_menu)
        self._set_drop_highlight(False)   # apply the surface-bg slot (§20); no-op in the default theme

    def event(self, event):
        key_del = Qt.Key.Key_Delete if _PYSIDE6 else Qt.Key_Delete
        key_back = Qt.Key.Key_Backspace if _PYSIDE6 else Qt.Key_Backspace
        if event.type() == _EVT_SHORTCUT_OVERRIDE and event.key() in (key_del, key_back):
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event):
        key_del = Qt.Key.Key_Delete if _PYSIDE6 else Qt.Key_Delete
        key_back = Qt.Key.Key_Backspace if _PYSIDE6 else Qt.Key_Backspace
        del_keys = (key_del, key_back) if sys.platform == 'darwin' else (key_del,)
        if event.key() in del_keys:
            item = self.currentItem()
            if item is not None:
                folder_role = item.data(0, _FOLDER_PATH_ROLE)
                entries = item.data(0, _USER_ROLE) or []
                folder = folder_role or (entries[0].folder_path if entries else None)
                if folder and os.path.isdir(folder):
                    is_root = (item.parent() is None)
                    root_ancestor = item
                    while root_ancestor.parent() is not None:
                        root_ancestor = root_ancestor.parent()
                    root_entries = root_ancestor.data(0, _USER_ROLE) or []
                    lib = root_entries[0].library if root_entries else None
                    is_user_lib_tree = (root_entries and is_writable_library(lib))
                    is_local_anchor = (is_user_lib_tree
                                       and lib is not None
                                       and getattr(lib, 'synthetic_local', False)
                                       and folder_role
                                       and os.path.normcase(os.path.normpath(os.path.dirname(folder_role)))
                                       == os.path.normcase(os.path.normpath(lib.root)))
                    if is_user_lib_tree and not is_root and not is_local_anchor:
                        self.delete_directory_requested.emit(folder)
                        event.accept()
                        return
        super().keyPressEvent(event)

    def set_drop_interceptor(self, interceptor):
        """Plumb the same DropInterceptor used by the asset grid so outbound
        folder-move drags get routed/cancelled correctly when the cursor is
        over the panel canvas or Houdini's network editor."""
        self._drop_interceptor = interceptor

    def set_readonly_root_paths(self, paths: List[str]):
        """Register the expanded roots of GSG/Quixel libraries — folders at
        or under these paths cannot be reorganized via drag (even if the lib
        configured there is type='user')."""
        self._readonly_roots = [os.path.normcase(os.path.normpath(p))
                                for p in paths if p]

    def _is_under_readonly_lib(self, folder_abs: str) -> bool:
        if not folder_abs:
            return False
        norm = os.path.normcase(os.path.normpath(folder_abs))
        for root in self._readonly_roots:
            if path_under(norm, root):
                return True
        return False

    def _make_node(self, parent, name: str, count: int) -> QTreeWidgetItem:
        """Create a tree node. The raw *name* lives in _NAME_ROLE so selection/
        path identity never depends on parsing the label. Level (library / type /
        folder, by depth) drives weight + colour; the count rides a right-aligned
        column (not a ' (N)' suffix) so a long name is never truncated by it."""
        item = QTreeWidgetItem(parent, [name])
        item.setData(_COL_NAME, _NAME_ROLE, name)
        item.setData(_COL_NAME, _COUNT_ROLE, count)
        if self._show_counts and count:
            text = '{:,}'.format(count)
            item.setText(_COL_COUNT, text)
            item.setTextAlignment(_COL_COUNT, _ALIGN_R)
            item.setForeground(_COL_COUNT, self._muted_brush)
            cfont = QFont(item.font(_COL_COUNT))
            cfont.setFamily(theme.code_font_family)
            item.setFont(_COL_COUNT, cfont)
            if len(text) > len(self._widest_count_text):
                self._widest_count_text = text
        depth = 0
        p = item.parent()
        while p is not None:
            depth += 1
            p = p.parent()
        font = item.font(_COL_NAME)
        if depth == 0:            # library: uppercase, demibold, gently tracked
            item.setText(_COL_NAME, name.upper())
            font.setBold(True)
            _pct = QFont.SpacingType.PercentageSpacing if _PYSIDE6 else QFont.PercentageSpacing
            font.setLetterSpacing(_pct, 103)
        elif depth >= 2:          # folder / collection: muted
            item.setForeground(_COL_NAME, self._muted_brush)
        item.setFont(_COL_NAME, font)
        return item

    def _size_count_column(self):
        """Fix the count column to the widest count seen this rebuild (tracked in
        _make_node) — avoids ResizeToContents re-measuring every item on each
        expand/collapse, with no second full-tree walk here."""
        if self._show_counts and self._widest_count_text:
            w = self.fontMetrics().horizontalAdvance(self._widest_count_text) + theme.gap_md
            self.setColumnWidth(_COL_COUNT, w)
        else:
            self.setColumnWidth(_COL_COUNT, 0)

    def drawRow(self, painter, option, index):
        """Paint each nav-tree row directly as a single unified pill spanning
        arrow, label, and count column. Avoids Qt/Pluto native row overpaint."""
        _st_sel = QStyle.StateFlag.State_Selected if _PYSIDE6 else QStyle.State_Selected
        is_root = not index.parent().isValid()
        gutter = theme.nav_group_gap if is_root else 0
        row_rect = option.rect.adjusted(0, gutter, 0, 0) if gutter else option.rect

        painter.fillRect(option.rect, theme_qcolor(theme.nav_panel_bg or theme.surface_canvas))

        sm = self.selectionModel()
        is_sel = bool(option.state & _st_sel) or (
            sm is not None and sm.isRowSelected(index.row(), index.parent())
        )
        hover_idx = getattr(self, '_hover_row_index', None)
        is_hov = bool(hover_idx is not None and hover_idx.isValid() and hover_idx == index.siblingAtColumn(0))
        _bg_role = Qt.ItemDataRole.BackgroundRole if _PYSIDE6 else Qt.BackgroundRole
        bg_data = index.data(_bg_role)
        _no_brush = Qt.BrushStyle.NoBrush if _PYSIDE6 else Qt.NoBrush
        has_drop_bg = (isinstance(bg_data, QBrush) and bg_data.style() != _no_brush)

        if has_drop_bg or is_sel or is_hov:
            painter.save()
            _aa = QPainter.RenderHint.Antialiasing if _PYSIDE6 else QPainter.Antialiasing
            painter.setRenderHint(_aa, True)
            pill = QRectF(row_rect).adjusted(4.0, 1.5, -4.0, -1.5)
            if has_drop_bg:
                painter.setBrush(bg_data)
                painter.setPen(Qt.PenStyle.NoPen if _PYSIDE6 else Qt.NoPen)
            elif is_sel:
                painter.setBrush(QBrush(theme_qcolor(theme.accent_soft)))
                painter.setPen(QPen(theme_qcolor(theme.accent_border_soft), 1.0))
            else:
                painter.setBrush(QBrush(theme_qcolor(theme.surface_elevated)))
                painter.setPen(Qt.PenStyle.NoPen if _PYSIDE6 else Qt.NoPen)
            pill_r = min(9.0, pill.height() / 2.0)
            painter.drawRoundedRect(pill, pill_r, pill_r)
            painter.restore()

        col0_rect = self.visualRect(index.siblingAtColumn(0))
        branch_w = max(0, col0_rect.left() - row_rect.left())
        if branch_w > 0:
            self.drawBranches(painter, QRect(row_rect.left(), row_rect.top(), branch_w, row_rect.height()), index)

        delegate = self.itemDelegate()
        for c in range(self.columnCount()):
            col_idx = index.siblingAtColumn(c)
            col_rect = self.visualRect(col_idx)
            if col_rect.isValid() and col_rect.width() > 0:
                cell_opt = QStyleOptionViewItem(option)
                cell_opt.rect = QRect(col_rect.left(), row_rect.top(), col_rect.width(), row_rect.height())
                delegate.paint(painter, cell_opt, col_idx)

        if is_root and index.row() > 0:
            painter.save()
            painter.setPen(QPen(theme_qcolor(theme.nav_group_divider), 1))
            y = option.rect.top() + gutter // 2
            x0 = option.rect.left() + theme.nav_indent - theme.nav_chevron_gap - 3
            painter.drawLine(x0, y, option.rect.right(), y)
            painter.restore()

    def drawBranches(self, painter, rect, index):
        """One clean chevron for expandable rows; no dotted connector lines or
        circular toggles (Qt's defaults). Leaf rows draw nothing. The rect is
        already gutter-adjusted for library rows (see drawRow), so the chevron
        lines up with the label. Reads live theme tokens so a theme switch repaints."""
        item = self.itemFromIndex(index)
        if item is None or item.childCount() == 0:
            return
        painter.save()
        _aa = QPainter.RenderHint.Antialiasing if _PYSIDE6 else QPainter.Antialiasing
        _nopen = Qt.PenStyle.NoPen if _PYSIDE6 else Qt.NoPen
        painter.setRenderHint(_aa, True)
        painter.setPen(_nopen)
        painter.setBrush(QBrush(theme_qcolor(theme.text_muted)))
        cx = rect.right() - theme.nav_chevron_gap
        cy = rect.center().y()
        if item.isExpanded():   # ▾ filled
            tri = [QPointF(cx - 3.5, cy - 2), QPointF(cx + 3.5, cy - 2), QPointF(cx, cy + 3)]
        else:                   # ▸ filled
            tri = [QPointF(cx - 2, cy - 3.5), QPointF(cx - 2, cy + 3.5), QPointF(cx + 3, cy)]
        painter.drawPolygon(QPolygonF(tri))
        painter.restore()

    @staticmethod
    def _node_name(item) -> str:
        """Raw node name for path/selection identity. Prefers _NAME_ROLE; falls
        back to stripping a ' (N)' count suffix off the label for any item not
        built via _make_node."""
        name = item.data(0, _NAME_ROLE)
        if name is None:
            name = re.sub(r'\s*\(\d+\)$', '', item.text(0))
        return name

    def set_show_counts(self, show: bool):
        """Toggle the ' (N)' count suffix on node labels. Caller rebuilds the
        tree afterwards so existing labels pick up the new format."""
        self._show_counts = bool(show)

    def set_entries(self, entries: List[AssetEntry], expand_map: dict = None,
                    favorites_keys: Optional[set] = None, skipped_dirs: dict = None):
        """Rebuild the tree. expand_map maps library name → bool (default True).
        favorites_keys is a set of (library_name, normalised_folder, name)
        triples — when non-empty, a synthetic 'Favorites' node is prepended at
        the top of the tree containing matching entries from any library.
        skipped_dirs maps library name → [(root-relative folder or glob, label)]
        this machine does not scan; each becomes a dimmed leaf stub."""
        self._expand_map = expand_map or {}
        self._favorites_keys = favorites_keys or set()
        self._skipped_dirs = skipped_dirs or {}
        self._rebuild(entries)

    def selected_path(self) -> List[str]:
        """Return the text labels of the selected item and its ancestors, root-first.

        Count suffixes like ' (12)' are stripped so the path survives a rebuild.
        """
        items = self.selectedItems()
        if not items:
            return []
        if items[0].data(0, _ASSET_TYPE_ROLE) in ('polyhaven_online', 'substance_online'):
            return []
        node, path = items[0], []
        while node:
            path.insert(0, self._node_name(node))
            node = node.parent()
        return path

    def selected_folder_path(self) -> str:
        """Absolute filesystem path of the selected node, or '' if none/no path."""
        items = self.selectedItems()
        if not items:
            return ''
        return self._drop_folder(items[0]) or ''   # a stub is not a folder to create/rename/delete in

    def selected_entries(self) -> list:
        items = self.selectedItems()
        return (items[0].data(0, _USER_ROLE) or []) if items else []

    def all_path_records(self) -> List[dict]:
        records: List[dict] = []

        def recurse(parent, prefix):
            for i in range(parent.childCount()):
                child = parent.child(i)
                label = self._node_name(child)
                path = prefix + [label]
                records.append({
                    'path': path,
                    'folder_path': child.data(0, _FOLDER_PATH_ROLE) or '',
                    'asset_type': child.data(0, _ASSET_TYPE_ROLE) or '',
                })
                recurse(child, path)

        recurse(self.invisibleRootItem(), [])
        return records

    def select_folder_path(self, abs_path: str) -> bool:
        """Select the tree item whose _FOLDER_PATH_ROLE matches *abs_path*.
        Walks all items, expands ancestors. Returns True on success."""
        if not abs_path:
            return False
        target = os.path.normcase(os.path.normpath(abs_path))

        def find(parent):
            for i in range(parent.childCount()):
                child = parent.child(i)
                fp = child.data(0, _FOLDER_PATH_ROLE)
                if fp and os.path.normcase(os.path.normpath(fp)) == target:
                    return child
                hit = find(child)
                if hit is not None:
                    return hit
            return None

        match = find(self.invisibleRootItem())
        if match is None:
            return False
        node = match.parent()
        while node is not None:
            node.setExpanded(True)
            node = node.parent()
        self.setCurrentItem(match)
        self.scrollToItem(match)
        return True

    def select_aggregator(self, library_root: str, asset_type: str) -> bool:
        """Select the asset-type aggregator child under the library whose
        _FOLDER_PATH_ROLE matches *library_root*. Used to sync the nav-tree
        highlight when the grid drills into a non-user lib (Quixel/GSG) where
        nav nodes are aggregators, not folder paths. Caller blocks signals."""
        if not library_root or not asset_type:
            return False
        norm_root = os.path.normcase(os.path.normpath(library_root))
        for i in range(self.topLevelItemCount()):
            lib_item = self.topLevelItem(i)
            lib_root = lib_item.data(0, _FOLDER_PATH_ROLE) or ''
            if not lib_root or os.path.normcase(os.path.normpath(lib_root)) != norm_root:
                continue
            for j in range(lib_item.childCount()):
                child = lib_item.child(j)
                if child.data(0, _ASSET_TYPE_ROLE) == asset_type:
                    lib_item.setExpanded(True)
                    self.setCurrentItem(child)
                    self.scrollToItem(child)
                    return True
            return False
        return False

    def has_libraries(self) -> bool:
        """True if the tree contains at least one library or collection (excludes online downloaders)."""
        for i in range(self.topLevelItemCount()):
            it = self.topLevelItem(i)
            if it.data(0, _ASSET_TYPE_ROLE) not in ('polyhaven_online', 'substance_online'):
                return True
        return False

    def select_first_library(self) -> bool:
        """Select the first user library or collection in the tree if nothing is selected."""
        for i in range(self.topLevelItemCount()):
            it = self.topLevelItem(i)
            if it.data(0, _ASSET_TYPE_ROLE) not in ('polyhaven_online', 'substance_online'):
                self.setCurrentItem(it)
                return True
        return False

    def scroll_position(self) -> int:
        return self.verticalScrollBar().value()

    def restore_scroll_position(self, value: int) -> None:
        # Raw scrollbar value, restored AFTER restore_selection — setCurrentItem's
        # autoScroll otherwise jumps the viewport on every rebuild (grid pattern).
        if not value:
            return
        self.doItemsLayout()
        sb = self.verticalScrollBar()
        sb.setValue(min(value, sb.maximum()))

    def restore_selection(self, path: List[str]):
        """Re-select the item matching path (root-first label list) after a rebuild."""
        if not path or path in (['@polyhaven-online'], ['Poly Haven'], ['@substance-online'], ['Substance 3D Assets']):
            return
        node = self.invisibleRootItem()
        for label in path:
            match = None
            for i in range(node.childCount()):
                child = node.child(i)
                if child.data(0, _ASSET_TYPE_ROLE) == 'polyhaven_online':
                    continue
                if self._node_name(child) == label:
                    match = child
                    break
            if match is None:
                return
            node = match
        self.setCurrentItem(node)
        self._on_selection_changed()

    def _favorite_entries(self, entries: List[AssetEntry]) -> List[AssetEntry]:
        favs = self._favorites_keys
        if not favs:
            return []
        out = []
        for e in entries:
            if e.asset_type == 'folder' or e.library is None:
                continue
            key = (e.library.name,
                   os.path.normcase(os.path.normpath(e.folder_path or '')),
                   e.name)
            if key in favs:
                out.append(e)
        return out

    def favorites_item(self) -> Optional[QTreeWidgetItem]:
        if self.topLevelItemCount():
            item = self.topLevelItem(0)
            if (item.data(_COL_NAME, _NAME_ROLE) == 'Favorites'
                    and not item.data(0, _FOLDER_PATH_ROLE)):
                return item
        return None

    def update_favorites(self, entries: List[AssetEntry],
                         favorites_keys: Optional[set]) -> Optional[List[AssetEntry]]:
        """Refresh only the synthetic Favorites node. The rest of the tree is
        favorites-independent, so a toggle never pays a full rebuild. Returns
        the node's entry list, or None when the node was removed/absent."""
        self._favorites_keys = favorites_keys or set()
        fav_entries = self._favorite_entries(entries)
        item = self.favorites_item()
        if not fav_entries:
            if item is not None:
                self.takeTopLevelItem(self.indexOfTopLevelItem(item))
            return None
        if item is None:
            item = self._make_node(self, 'Favorites', len(fav_entries))
            self.takeTopLevelItem(self.indexOfTopLevelItem(item))
            self.insertTopLevelItem(0, item)
        else:
            item.setData(_COL_NAME, _COUNT_ROLE, len(fav_entries))
            if self._show_counts:
                item.setText(_COL_COUNT, '{:,}'.format(len(fav_entries)))
        item.setData(0, _USER_ROLE, fav_entries)
        return fav_entries

    def update_moved_entries(self, moved_entries: list, old_folders: dict, target_folder: str):
        """Update folder node entry lists and counts in-place after an internal asset move.

        Avoids clearing/rebuilding the tree so expansion state, selection, and
        scroll position remain untouched.
        """
        if not moved_entries or not target_folder:
            return
        moved_ids = {id(e) for e in moved_entries}
        norm_tgt = os.path.normcase(os.path.normpath(target_folder))
        norm_olds = {os.path.normcase(os.path.normpath(p)) for p in old_folders.values() if p}

        def _under(path: str, ancestor: str) -> bool:
            return path == ancestor or path.startswith(ancestor + os.sep)

        def _walk(parent):
            for i in range(parent.childCount()):
                child = parent.child(i)
                fp = child.data(0, _FOLDER_PATH_ROLE)
                if fp:
                    nfp = os.path.normcase(os.path.normpath(fp))
                    entries = list(child.data(0, _USER_ROLE) or [])
                    changed = False
                    # Remove entries whose old folder was under this node and new folder is not
                    if any(_under(old_n, nfp) for old_n in norm_olds) and not _under(norm_tgt, nfp):
                        new_entries = [e for e in entries if id(e) not in moved_ids]
                        if len(new_entries) != len(entries):
                            entries = new_entries
                            changed = True
                    # Add entries whose new folder is under this node and not already present
                    if _under(norm_tgt, nfp):
                        existing = {id(e) for e in entries}
                        for e in moved_entries:
                            if is_countable_entry(e) and id(e) not in existing:
                                entries.append(e)
                                existing.add(id(e))
                                changed = True
                    if changed:
                        child.setData(0, _USER_ROLE, entries)
                        child.setData(_COL_NAME, _COUNT_ROLE, len(entries))
                        if self._show_counts:
                            child.setText(_COL_COUNT, '{:,}'.format(len(entries)) if entries else '')
                _walk(child)

        _walk(self.invisibleRootItem())

    # ------------------------------------------------------------------

    def load_expansion_state(self, state_map: Optional[dict]):
        """Seed persisted expansion state (called on startup from machine_config)."""
        if isinstance(state_map, dict):
            self._tree_expanded_state = {str(k): bool(v) for k, v in state_map.items()}

    def set_library_expanded(self, lib_name: str, expanded: bool):
        """Explicitly update a library root's saved expansion state."""
        if not lib_name:
            return
        self._tree_expanded_state[f'lib:{lib_name}'] = bool(expanded)
        self._expand_save_timer.start()

    def _on_item_expansion_changed(self, item: QTreeWidgetItem):
        key = item.data(0, _NODE_KEY_ROLE) if item is not None else ''
        if key:
            self._tree_expanded_state[key] = bool(item.isExpanded())
            self._expand_save_timer.start()

    def _save_tree_expansion_state(self):
        """Snapshot expanded/collapsed state, selected canonical key, and scroll position."""
        def _walk(parent):
            for i in range(parent.childCount()):
                child = parent.child(i)
                key = child.data(0, _NODE_KEY_ROLE)
                if key and (child.childCount() > 0 or key in self._tree_expanded_state):
                    self._tree_expanded_state[key] = bool(child.isExpanded())
                _walk(child)

        _walk(self.invisibleRootItem())
        sel = self.selectedItems()
        self._saved_selected_key = (sel[0].data(0, _NODE_KEY_ROLE) or '') if sel else ''
        self._saved_scroll_value = self.verticalScrollBar().value()

    def _restore_tree_expansion_state(self):
        """Apply saved expansion state, selection (if any), and scroll position."""
        def _walk(parent):
            for i in range(parent.childCount()):
                child = parent.child(i)
                key = child.data(0, _NODE_KEY_ROLE)
                if key and key in self._tree_expanded_state:
                    child.setExpanded(self._tree_expanded_state[key])
                if self._saved_selected_key and key == self._saved_selected_key:
                    self.setCurrentItem(child)
                _walk(child)

        _walk(self.invisibleRootItem())
        self.verticalScrollBar().setValue(self._saved_scroll_value)

    def _rebuild(self, entries: List[AssetEntry]):
        self.setUpdatesEnabled(False)
        was_blocked = self.blockSignals(True)
        try:
            self._rebuild_impl(entries)
        finally:
            self.blockSignals(was_blocked)
            self.setUpdatesEnabled(True)

    def _rebuild_impl(self, entries: List[AssetEntry]):
        # Rebake the muted brush from live theme tokens so a rebuild after a theme
        # switch picks up the new colour (per-item brushes are otherwise frozen).
        self._muted_brush = QBrush(theme_qcolor(theme.text_muted))
        self._widest_count_text = ''
        self._save_tree_expansion_state()

        self.clear()
        self._prev_selected_item = None

        # Virtual Favorites node, hidden when empty.
        fav_entries = self._favorite_entries(entries)
        if fav_entries:
            fav_item = self._make_node(self, 'Favorites', len(fav_entries))
            fav_item.setData(0, _USER_ROLE, fav_entries)
            fav_item.setData(0, _NODE_KEY_ROLE, 'favorites')

        # Group: lib_name -> asset_type -> product_code -> [entries]
        tree: Dict = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
        for entry in entries:
            lib_name = entry.library.name if entry.library else 'Unknown'
            product_code = entry.metadata.get('productCode', 'Other')
            # _filter_type groups material-flagged node_trees under Material, matching the filter
            tree[lib_name][getattr(entry, '_filter_type', entry.asset_type)][product_code].append(entry)

        for lib_name, types in tree.items():
            # Root node excludes usd cache entries — those only appear
            # when the user clicks into the usd subfolder.
            visible_lib_entries = [e for t in types.values() for pc in t.values() for e in pc
                                   if is_countable_entry(e)]
            lib_item = self._make_node(self, lib_name, len(visible_lib_entries))
            lib_item.setData(0, _USER_ROLE, visible_lib_entries)
            lib_key = f'lib:{lib_name}'
            lib_item.setData(0, _NODE_KEY_ROLE, lib_key)
            _lib_provider = next(
                (e.library for t in types.values() for pc in t.values() for e in pc
                 if e.library is not None),
                None,
            )
            _root_path = getattr(_lib_provider, 'root', '') if _lib_provider else ''
            if _root_path:
                lib_item.setData(0, _FOLDER_PATH_ROLE, _root_path)

            # User libraries use a folder-hierarchy tree (mirrors the filesystem).
            all_type_entries = [e for t in types.values() for pc in t.values() for e in pc]
            is_user = is_writable_library(_lib_provider)
            skipped = self._skipped_dirs.get(lib_name, []) if _root_path else []
            if is_user:
                self._build_folder_tree(lib_item, all_type_entries, _root_path, skipped, lib_name=lib_name)
                lib_item.setExpanded(self._tree_expanded_state.get(lib_key, self._expand_map.get(lib_name, True)))
                continue

            for asset_type in _TYPE_ORDER:
                if asset_type not in types:
                    continue
                type_entries = [e for pc in types[asset_type].values() for e in pc]
                label = _TYPE_LABELS.get(asset_type, asset_type.capitalize())
                type_item = self._make_node(lib_item, label, len(type_entries))
                type_item.setData(0, _USER_ROLE, type_entries)
                type_item.setData(0, _ASSET_TYPE_ROLE, asset_type)
                type_key = f'type:{lib_name}:{asset_type}'
                type_item.setData(0, _NODE_KEY_ROLE, type_key)

                # Separate into standalone collections and sub-grouped ones.
                # Groups sort by the min product_code among their members.
                standalone: List[Tuple] = []   # (product_code, display_label, entries)
                groups: Dict[str, list] = {}   # group_name -> [min_pc, {pc: (sub_label, entries)}]

                for product_code, pc_entries in sorted(types[asset_type].items()):
                    label = pc_entries[0].metadata.get('collection_label', product_code) if pc_entries else product_code
                    if _GROUP_SEP in label:
                        group_name, sub_label = label.split(_GROUP_SEP, 1)
                        if group_name not in groups:
                            groups[group_name] = [product_code, {}]
                        groups[group_name][1][product_code] = (sub_label, pc_entries)
                    else:
                        standalone.append((product_code, label, pc_entries))

                # Merge into a single sorted list keyed by product_code
                all_items: List[Tuple] = [(pc, 'col', label, entries)
                                          for pc, label, entries in standalone]
                for group_name, (min_pc, sub_dict) in groups.items():
                    all_items.append((min_pc, 'group', group_name, sub_dict))

                for _, kind, label_or_name, data in sorted(all_items, key=lambda x: x[0]):
                    if kind == 'col':
                        pc_item = self._make_node(type_item, label_or_name, len(data))
                        pc_item.setData(0, _USER_ROLE, data)
                        pc_item.setData(0, _NODE_KEY_ROLE, f'col:{lib_name}:{asset_type}:{label_or_name}')
                    else:
                        all_group_entries = [e for _, (_, es) in data.items() for e in es]
                        group_item = self._make_node(type_item, label_or_name, len(all_group_entries))
                        group_item.setData(0, _USER_ROLE, all_group_entries)
                        grp_key = f'group:{lib_name}:{asset_type}:{label_or_name}'
                        group_item.setData(0, _NODE_KEY_ROLE, grp_key)
                        for pc, (sub_label, pc_entries) in sorted(data.items()):
                            sub_item = self._make_node(group_item, sub_label, len(pc_entries))
                            sub_item.setData(0, _USER_ROLE, pc_entries)
                            sub_item.setData(0, _NODE_KEY_ROLE, f'col:{lib_name}:{asset_type}:{pc}')
                        if grp_key in self._tree_expanded_state:
                            group_item.setExpanded(self._tree_expanded_state[grp_key])
                if type_key in self._tree_expanded_state:
                    type_item.setExpanded(self._tree_expanded_state[type_key])

            # type-grouped trees have no folder nodes to hang a stub under: stubs sit under the root, named by their label
            for rel, label in sorted(skipped, key=lambda it: it[1].lower()):
                node = self._make_skipped_node(lib_item, label, os.path.normpath(os.path.join(_root_path, rel)), rel)
                node.setData(0, _NODE_KEY_ROLE, f'skipped:{lib_name}:{rel or label}')
            lib_item.setExpanded(self._tree_expanded_state.get(lib_key, self._expand_map.get(lib_name, True)))

        self._restore_tree_expansion_state()

        # Online downloader integration rows placed at the bottom of the tree
        online = self._make_node(self, 'Poly Haven', 0)
        online.setData(0, _ASSET_TYPE_ROLE, 'polyhaven_online')
        online.setData(0, _NAME_ROLE, '@polyhaven-online')
        online.setData(0, _NODE_KEY_ROLE, 'polyhaven_online')
        online.setText(1, '')
        online.setForeground(0, QBrush(theme_qcolor('#a8b9b0')))
        online.setToolTip(0, 'Browse and download Poly Haven assets into an existing library.')

        substance_node = self._make_node(self, 'Substance 3D Assets', 0)
        substance_node.setData(0, _ASSET_TYPE_ROLE, 'substance_online')
        substance_node.setData(0, _NAME_ROLE, '@substance-online')
        substance_node.setData(0, _NODE_KEY_ROLE, 'substance_online')
        substance_node.setText(1, '')
        self._substance_item = substance_node
        self._apply_substance_item_style(substance_node)

        self._size_count_column()

    def _apply_substance_item_style(self, item: Optional[QTreeWidgetItem] = None) -> None:
        node = item or getattr(self, '_substance_item', None)
        if node is None:
            return
        try:
            if node.treeWidget() is not self:
                return
        except RuntimeError:
            return

        if self._substance_watching:
            node.setText(0, 'Substance 3D Assets (Watching)')
            node.setForeground(0, QBrush(theme_qcolor(theme.accent)))
            node.setToolTip(0, 'Watching Downloads folder for Substance assets. Use Stop Watching in the top bar to stop.')
        else:
            node.setText(0, 'Substance 3D Assets')
            node.setForeground(0, QBrush(theme_qcolor('#a8b9b0')))
            node.setToolTip(0, 'Open Adobe Substance 3D Assets and watch Downloads for new assets.')

    def set_substance_watching(self, watching: bool) -> None:
        self._substance_watching = bool(watching)
        self._apply_substance_item_style()

    def _make_skipped_node(self, parent: QTreeWidgetItem, label: str, folder: str, rel: str = '') -> QTreeWidgetItem:
        node = self._make_node(parent, label + ' (not scanned)', 0)
        node.setForeground(_COL_NAME, self._muted_brush)
        node.setToolTip(_COL_NAME, _SKIPPED_TIP.format(rel) if rel else _SKIPPED_TIP.format('').replace(' ()', ''))
        node.setData(0, _NAME_ROLE, label)
        node.setData(0, _USER_ROLE, [])
        node.setData(0, _FOLDER_PATH_ROLE, folder)
        node.setData(0, _SKIPPED_ROLE, True)
        return node

    def _build_folder_tree(self, lib_item: QTreeWidgetItem, entries: List[AssetEntry],
                           lib_root: str, skipped=(), lib_name: str = ''):
        """Build a filesystem-style folder hierarchy for user library entries.

        Each directory level becomes a tree node.  Selecting a node emits all
        non-folder entries at that level and in every descendant.
        """
        # Map each library-relative dir to its direct (non-folder) entries
        dir_entries: Dict[str, List[AssetEntry]] = defaultdict(list)
        all_dirs: Set[str] = set()
        folder_paths: Dict[str, str] = {}  # relative dir → absolute folder_path
        skipped_lower: Set[str] = set()
        for rel, _label in skipped:
            skipped_lower.add(rel.lower())
            parts = rel.split('/')
            for i in range(len(parts) + 1):
                all_dirs.add('/'.join(parts[:i]))

        for entry in entries:
            pc = _rel_dir(entry.folder_path, lib_root)
            if entry.asset_type == 'folder':
                all_dirs.add(pc)
                folder_paths[pc] = entry.folder_path
            else:
                dir_entries[pc].append(entry)
                folder_paths.setdefault(pc, entry.folder_path)
                # Register every ancestor path
                parts = pc.split('/') if pc else []
                for i in range(len(parts) + 1):
                    all_dirs.add('/'.join(parts[:i]))

        # Backfill folder_paths for intermediate ancestor dirs (no direct entry).
        if lib_root:
            for d in all_dirs:
                if d in folder_paths:
                    continue
                folder_paths[d] = os.path.normpath(os.path.join(lib_root, d)) if d else lib_root

        # Build parent → children mapping
        children: Dict[str, Set[str]] = defaultdict(set)
        for d in all_dirs:
            if d == '':
                continue
            parts = d.split('/')
            parent = '/'.join(parts[:-1])
            children[parent].add(d)

        subtree_memo: Dict[str, List[AssetEntry]] = {}

        def all_entries_under(path: str) -> List[AssetEntry]:
            cached = subtree_memo.get(path)
            if cached is not None:
                return cached
            result = list(dir_entries.get(path, []))
            for child in children.get(path, []):
                # Don't recurse into 'usd' cache folders — those entries
                # only appear when the user clicks the usd subfolder itself.
                if child.split('/')[-1] == 'usd':
                    continue
                result.extend(all_entries_under(child))
            subtree_memo[path] = result
            return result

        def build_node(parent_item: QTreeWidgetItem, path: str):
            name = path.split('/')[-1] if path else '(root)'
            folder_key = f'folder:{lib_name}:{path}'
            if path.lower() in skipped_lower:
                snode = self._make_skipped_node(parent_item, name, folder_paths[path])
                snode.setData(0, _NODE_KEY_ROLE, folder_key)
                return
            node_entries = all_entries_under(path)
            node = self._make_node(parent_item, name, len(node_entries))
            node.setData(0, _USER_ROLE, node_entries)
            node.setData(0, _NODE_KEY_ROLE, folder_key)
            if path in folder_paths:
                node.setData(0, _FOLDER_PATH_ROLE, folder_paths[path])
            for child_path in sorted(children.get(path, [])):
                build_node(node, child_path)
            if folder_key in self._tree_expanded_state:
                node.setExpanded(self._tree_expanded_state[folder_key])

        for top in sorted(children.get('', [])):
            build_node(lib_item, top)

    def _has_movable_assets(self, mime) -> bool:
        """True if the MIME has at least one movable user-library asset.
        Folder entries excluded (recursive moves not implemented)."""
        if not mime.hasFormat(self._ASSET_MIME):
            return False
        try:
            payloads = json.loads(bytes(mime.data(self._ASSET_MIME)).decode('utf-8'))
            return any(p.get('library_type') == 'user'
                       and p.get('type') != 'folder'
                       for p in payloads)
        except Exception:
            return False

    def _folder_move_src(self, mime) -> Optional[str]:
        """Return the src_folder for a folder-move drag, else None."""
        if not mime.hasFormat(self._ASSET_MIME):
            return None
        try:
            payloads = json.loads(bytes(mime.data(self._ASSET_MIME)).decode('utf-8'))
        except Exception:
            return None
        if len(payloads) == 1 and payloads[0].get('type') == 'folder_move':
            return payloads[0].get('src_folder') or None
        return None

    @staticmethod
    def _drop_folder(item) -> Optional[str]:
        """Folder an item takes part in a move as — None for a skipped stub: a move into or out of it lands in a subtree nobody scans here."""
        if item is None or item.data(0, _SKIPPED_ROLE):
            return None
        if item.parent() is None:
            entries = item.data(0, _USER_ROLE) or []
            if entries and getattr(entries[0].library, 'synthetic_local', False):
                return None
        return item.data(0, _FOLDER_PATH_ROLE)

    def _valid_folder_move_target(self, src: str, target_item) -> Optional[str]:
        """Return target_folder if dropping *src* onto *target_item* is allowed,
        else None. Enforces user-lib check, readonly-nested guard, and cycle
        prevention."""
        if target_item is None:
            return None
        target_folder = self._drop_folder(target_item)
        if not target_folder:
            return None
        if _is_inside(target_folder, src):
            return None
        if self._is_under_readonly_lib(target_folder):
            return None
        # Target must live in a writable (user) library tree (mirrors the
        # context-menu logic at line 524-525).
        root_ancestor = target_item
        while root_ancestor.parent() is not None:
            root_ancestor = root_ancestor.parent()
        root_entries = root_ancestor.data(0, _USER_ROLE) or []
        if not root_entries or not is_writable_library(root_entries[0].library):
            return None
        return target_folder

    def startDrag(self, supported_actions):
        """Initiate a folder-move drag for the currently selected folder item.
        Bails (no drag) for lib-roots, asset-type aggregators, non-user-lib
        items, and folders living inside any GSG/Quixel tree."""
        item = self.currentItem()
        if item is None or item.parent() is None:
            return  # lib-root or no item — not draggable
        folder_role = self._drop_folder(item)
        if not folder_role:
            return  # asset-type aggregator (Materials/HDRIs/…)
        if self._is_under_readonly_lib(folder_role):
            return
        root_ancestor = item
        while root_ancestor.parent() is not None:
            root_ancestor = root_ancestor.parent()
        root_entries = root_ancestor.data(0, _USER_ROLE) or []
        if not root_entries or not is_writable_library(root_entries[0].library):
            return
        if (getattr(root_entries[0].library, 'synthetic_local', False)
                and os.path.normcase(os.path.normpath(os.path.dirname(folder_role)))
                == os.path.normcase(os.path.normpath(root_entries[0].library.root))):
            return

        payload = [{'type':         'folder_move',
                    'library_type': 'user',
                    'src_folder':   folder_role,
                    'name':         os.path.basename(folder_role)}]
        mime = QMimeData()
        mime.setData(self._ASSET_MIME,
                     QByteArray(json.dumps(payload).encode('utf-8')))

        drag = QDrag(self)
        drag.setMimeData(mime)

        # DropInterceptor handles cancel-over-panel and Houdini-network-editor
        # routing. Pass an empty entries list — _on_ne_drop early-returns on
        # empty, and folder-move drops on internal targets (the tree itself)
        # fire folder_move_requested via dropEvent below.
        if self._drop_interceptor is not None:
            self._drop_interceptor.begin([])
        try:
            move_action = Qt.DropAction.MoveAction if _PYSIDE6 else Qt.MoveAction
            if _PYSIDE6:
                drag.exec(move_action)
            else:
                drag.exec_(move_action)
        finally:
            if self._drop_interceptor is not None:
                self._drop_interceptor.end()

    def dragEnterEvent(self, event):
        mime = event.mimeData()
        # External folder drops only — never via an internal Soul drag, even
        # though _execute_drag also packs a uri-list (which can resolve to a
        # folder path for assets whose _resolve_drag_path falls back to
        # entry.folder_path). Without this guard, GSG/Quixel materials
        # dragged onto the nav tree get added as new libraries.
        if mime.hasUrls() and not mime.hasFormat(self._ASSET_MIME):
            if any(os.path.isdir(u.toLocalFile()) for u in mime.urls()):
                self._set_drop_highlight(True)
                event.acceptProposedAction()
                return
        src = self._folder_move_src(mime)
        if src:
            target = self._valid_folder_move_target(src, self.itemAt(event.pos()))
            if target:
                self._set_item_highlight(self.itemAt(event.pos()))
                event.acceptProposedAction()
                return
            event.ignore()
            return
        if self._has_movable_assets(mime):
            item = self.itemAt(event.pos())
            if item is not None and self._drop_folder(item):
                self._set_item_highlight(item)
                event.acceptProposedAction()
                return
        try:
            import hou
            if mime.hasFormat(hou.qt.mimeType.nodePath):
                item = self.itemAt(event.pos())
                if item is not None and self._drop_folder(item):
                    self._set_item_highlight(item)
                    event.acceptProposedAction()
                    return
        except Exception:
            pass
        event.ignore()

    def dragMoveEvent(self, event):
        mime = event.mimeData()
        if mime.hasUrls() and not mime.hasFormat(self._ASSET_MIME):
            if any(os.path.isdir(u.toLocalFile()) for u in mime.urls()):
                event.acceptProposedAction()
                return
        src = self._folder_move_src(mime)
        if src:
            target = self._valid_folder_move_target(src, self.itemAt(event.pos()))
            if target:
                self._set_item_highlight(self.itemAt(event.pos()))
                event.acceptProposedAction()
                return
            self._clear_item_highlight()
            event.ignore()
            return
        if self._has_movable_assets(mime):
            item = self.itemAt(event.pos())
            if item is not None and self._drop_folder(item):
                self._set_item_highlight(item)
                event.acceptProposedAction()
                return
            else:
                self._clear_item_highlight()
                event.ignore()
                return
        try:
            import hou
            if mime.hasFormat(hou.qt.mimeType.nodePath):
                item = self.itemAt(event.pos())
                if item is not None and self._drop_folder(item):
                    self._set_item_highlight(item)
                    event.acceptProposedAction()
                    return
                else:
                    self._clear_item_highlight()
        except Exception:
            pass
        event.ignore()

    def dropEvent(self, event):
        self._set_drop_highlight(False)
        self._clear_item_highlight()
        mime = event.mimeData()
        if mime.hasUrls() and not mime.hasFormat(self._ASSET_MIME):
            paths = [u.toLocalFile() for u in mime.urls()
                     if os.path.isdir(u.toLocalFile())]
            if paths:
                self.folder_dropped.emit(paths[0])
                event.acceptProposedAction()
                return
        src = self._folder_move_src(mime)
        if src:
            target = self._valid_folder_move_target(src, self.itemAt(event.pos()))
            if target:
                # Defer until after dropEvent & QDrag.exec() unwind so library
                # reloads, widget rebuilds, and modal dialogs can't deadlock DoDragDrop.
                QTimer.singleShot(0, lambda s=src, t=target: self.folder_move_requested.emit(s, t))
                event.acceptProposedAction()
                return
            event.ignore()
            return
        if mime.hasFormat(self._ASSET_MIME):
            pos = event.position().toPoint() if hasattr(event, 'position') else event.pos()
            item = self.itemAt(pos)
            target_folder = self._drop_folder(item) if item else None
            if target_folder and os.path.isdir(target_folder):
                try:
                    payloads = json.loads(
                        bytes(mime.data(self._ASSET_MIME)).decode('utf-8'))
                    movable = [p for p in payloads
                               if p.get('library_type') == 'user'
                               and p.get('type') != 'folder']
                    if movable:
                        # Emit full payload list so handler can report skipped read-only items.
                        # Defer until after dropEvent & QDrag.exec() unwind (see folder_move_requested above).
                        QTimer.singleShot(0, lambda p=payloads, tf=target_folder: self.asset_move_requested.emit(p, tf))
                        event.acceptProposedAction()
                        return
                except Exception:
                    pass
        try:
            import hou
            if mime.hasFormat(hou.qt.mimeType.nodePath):
                item = self.itemAt(event.pos())
                target_folder = self._drop_folder(item) if item else None
                if target_folder and os.path.isdir(target_folder):
                    raw = bytes(mime.data(hou.qt.mimeType.nodePath)).decode('utf-8')
                    nodes = [n for p in raw.split('\t')
                             if (n := hou.node(p.strip())) is not None]
                    if nodes:
                        self.ne_nodes_dropped.emit(nodes, target_folder)
                        event.acceptProposedAction()
                        return
        except Exception:
            pass
        event.ignore()

    def dragLeaveEvent(self, event):
        self._clear_item_highlight()
        self._set_drop_highlight(False)
        super().dragLeaveEvent(event)

    def _set_hover_index(self, idx):
        new_p = QPersistentModelIndex(idx) if idx is not None and idx.isValid() else QPersistentModelIndex()
        old_p = getattr(self, '_hover_row_index', QPersistentModelIndex())
        if new_p == old_p:
            return
        self._hover_row_index = new_p
        vp = self.viewport()
        for p in (old_p, new_p):
            if p.isValid():
                r = self.visualRect(p)
                if r.isValid():
                    vp.update(0, r.top(), vp.width(), r.height())

    def mouseMoveEvent(self, event):
        pos = event.position().toPoint() if hasattr(event, 'position') else event.pos()
        self._set_hover_index(self.indexAt(pos).siblingAtColumn(0))
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self._set_hover_index(None)
        self._clear_item_highlight()
        self._set_drop_highlight(False)
        super().leaveEvent(event)

    def clear(self):
        self._drop_highlight_item = None
        self._hover_row_index = QPersistentModelIndex()
        super().clear()

    def _selection_style(self) -> str:
        """Keep item & branch backgrounds transparent so drawRow paints one unified pill."""
        return (
            f'QTreeWidget {{ color: {theme.text_primary}; border: 1px solid {theme.border_subtle}; border-radius: {theme.radius_md}; outline: none; }}'
            'QTreeView::branch, QTreeView::item { background: transparent; border: none; }'
            'QTreeView::branch:hover, QTreeView::item:hover { background: transparent; }'
            'QTreeView::branch:selected, QTreeView::item:selected, '
            'QTreeView::branch:selected:hover, QTreeView::item:selected:hover '
            '{ background: transparent; }'
        )

    def _set_drop_highlight(self, active: bool):
        _CR = QPalette.ColorRole if _PYSIDE6 else QPalette
        self.viewport().setBackgroundRole(_CR.Base)
        well = theme.nav_panel_bg or theme.surface_canvas
        style = self._selection_style() + theme.panel_bg_style('QTreeWidget', well)
        if active:
            style += theme.drag_target_border_style('QTreeWidget')
        if style == getattr(self, '_last_applied_drop_style', None):
            return
        self._last_applied_drop_style = style
        self.setStyleSheet(style)

    def _set_item_highlight(self, item):
        if item is getattr(self, '_drop_highlight_item', None):
            return
        self._clear_item_highlight()
        self._drop_highlight_item = item
        if item is not None:
            try:
                try:
                    from PySide6.QtGui import QBrush, QColor
                except ImportError:
                    from PySide2.QtGui import QBrush, QColor
                brush = QBrush(QColor(theme.accent))
                for c in range(self.columnCount()):   # span both columns, not just the name
                    item.setBackground(c, brush)
            except (RuntimeError, ReferenceError):
                self._drop_highlight_item = None

    def _clear_item_highlight(self):
        item = getattr(self, '_drop_highlight_item', None)
        self._drop_highlight_item = None
        if item is not None:
            try:
                try:
                    from PySide6.QtGui import QBrush
                except ImportError:
                    from PySide2.QtGui import QBrush
                for c in range(self.columnCount()):
                    item.setBackground(c, QBrush())
            except (RuntimeError, ReferenceError):
                pass

    def _on_context_menu(self, pos):
        item = self.itemAt(pos)
        if item is not None and item.data(0, _ASSET_TYPE_ROLE) in ('polyhaven_online', 'substance_online'):
            return
        if item is None:
            return

        entries = item.data(0, _USER_ROLE) or []
        is_root = item.parent() is None  # top-level = library root item

        # Suppress menu on the synthetic Favorites node (top-level + entries
        # + no folder role; real lib roots always set the folder role).
        if (is_root and entries
                and not item.data(0, _FOLDER_PATH_ROLE)):
            return

        # Folder mapping for this node. _FOLDER_PATH_ROLE is set on every node
        # that maps to a real filesystem folder (lib root + every dir in the
        # _build_folder_tree result). Asset-type aggregators (Materials,
        # Textures, …) have no role — entries[0].folder_path is a descendant's
        # folder there, not the node's, so we don't fall back to it for folder
        # operations like New Sub-Directory / Delete Directory. Open Folder
        # still prefers the role; the entries fallback is left only as a last
        # resort for legacy compatibility.
        folder_role = item.data(0, _FOLDER_PATH_ROLE)
        folder = folder_role or (entries[0].folder_path if entries else None)

        menu = QMenu(self)

        if item.data(0, _SKIPPED_ROLE):
            return

        if folder and os.path.isdir(folder):
            act_open = menu.addAction('Open Folder')
            act_copy_path = menu.addAction('Copy Path')
            act_copy_abs_path = menu.addAction('Copy Absolute Path')
        else:
            act_open = None
            act_copy_path = None
            act_copy_abs_path = None

        # New Sub-Directory… / Delete Directory… require a real filesystem
        # folder mapping (folder_role), not just any descendant folder. Library
        # type is determined from the lib-root ancestor's entries — works even
        # for empty subdirs which have no entries of their own.
        root_ancestor = item
        while root_ancestor.parent() is not None:
            root_ancestor = root_ancestor.parent()
        root_entries = root_ancestor.data(0, _USER_ROLE) or []
        is_user_lib_tree = (root_entries
                            and is_writable_library(root_entries[0].library))
        is_user_lib_folder = (folder_role
                              and os.path.isdir(folder_role)
                              and is_user_lib_tree
                              and not (is_root and getattr(root_entries[0].library,
                                                           'synthetic_local', False)))
        is_local_anchor = (is_user_lib_folder
                           and getattr(root_entries[0].library, 'synthetic_local', False)
                           and os.path.normcase(os.path.normpath(os.path.dirname(folder_role)))
                           == os.path.normcase(os.path.normpath(root_entries[0].library.root)))
        if is_user_lib_folder:
            # Sibling option hidden at lib root (parent would be outside lib).
            if item.parent() is not None and not is_local_anchor:
                act_new_dir_sibling = menu.addAction('New Directory…')
            else:
                act_new_dir_sibling = None
            act_new_subdir = menu.addAction('New Sub-Directory…')
        else:
            act_new_subdir = None
            act_new_dir_sibling = None

        # Rename Directory… — for any user-library folder including the root
        # (handler updates the lib config when the root is renamed).
        if is_user_lib_folder and not is_local_anchor:
            act_rename_dir = menu.addAction('Rename Directory…')
        else:
            act_rename_dir = None

        # Delete Directory… — only for user-library folders that are NOT a
        # library root (use "Remove from Browser" for roots).
        if is_user_lib_folder and not is_root and not is_local_anchor:
            menu.addSeparator()
            act_delete_dir = menu.addAction('Delete Directory…')
        else:
            act_delete_dir = None

        # Pure config, never touches the folder — so it is offered on read-only vendor libraries too.
        num_acts = {}
        num_provider = root_entries[0].library if root_entries else None
        if (folder_role and getattr(num_provider, 'supports_numbered_override', False)
                and (is_root or not getattr(num_provider, 'numbered_override_root_only', False))):
            current = num_provider.numbered_override_mode(folder_role)
            if not menu.isEmpty():
                menu.addSeparator()
            sub = menu.addMenu('Sequence Detection')
            _skin = active_theme_qss()
            if _skin:
                sub.setStyleSheet(_skin)   # the panel-root skin cascades into the context menu but not into its nested popup
            for mode, label in (('auto',   'Use Browser Default'),
                                ('frames', 'Group as Sequences'),
                                ('files',  'Keep Files Separate')):
                act = sub.addAction(label)
                act.setCheckable(True)
                act.setChecked(mode == current)
                num_acts[act] = mode

        act_make_offline = None
        if is_root:
            if not menu.isEmpty():
                menu.addSeparator()
            lib_name = self._node_name(item)
            root_lib = root_entries[0].library if root_entries else None
            rb = getattr(root_lib, '_remote_backed', None) if root_lib is not None else None
            cache_enabled = getattr(root_lib, '_cache_enabled', None) if root_lib is not None else None
            act_reload = menu.addAction('Reload This Library')
            act_trust_cache = None
            if rb and rb():
                act_make_offline = menu.addAction('Make Available Offline')
            # NAS/on-demand only — cloud-sync libraries use the separate global Trust Cloud Library Cache preference instead.
            if cache_enabled and cache_enabled():
                act_trust_cache = menu.addAction('Trust Cache on Reload')
                act_trust_cache.setCheckable(True)
                act_trust_cache.setChecked(bool(getattr(root_lib, 'trust_cache_on_reload', False)))
            act_disable = menu.addAction('Disable on This Machine')
            act_remove = menu.addAction('Remove from Browser')
        else:
            act_reload = None
            act_trust_cache = None
            act_disable = None
            act_remove = None

        if menu.isEmpty():
            return

        exec_fn = getattr(menu, 'exec', None) or menu.exec_
        action = exec_fn(self.viewport().mapToGlobal(pos))

        if act_open and action is act_open:
            from .fs_utils import open_in_file_manager
            open_in_file_manager(folder)

        if act_copy_path and action is act_copy_path:
            from .library_folder_dialog import relativize_path_to_library_var
            var_path = relativize_path_to_library_var(folder)
            QApplication.clipboard().setText(var_path.replace('\\', '/'))
            try:
                import hou
                if hasattr(hou, 'ui') and hasattr(hou.ui, 'setStatusMessage'):
                    hou.ui.setStatusMessage(f'Copied: {var_path}', hou.severityType.Message)
            except Exception:
                pass

        if act_copy_abs_path and action is act_copy_abs_path:
            abs_p = os.path.normpath(folder).replace('\\', '/')
            QApplication.clipboard().setText(abs_p)
            try:
                import hou
                if hasattr(hou, 'ui') and hasattr(hou.ui, 'setStatusMessage'):
                    hou.ui.setStatusMessage(f'Copied: {abs_p}', hou.severityType.Message)
            except Exception:
                pass

        # setCurrentItem before emit so the handler's selected_folder_path()
        # picks up the right-clicked item, not whatever was selected before.
        if act_new_subdir and action is act_new_subdir:
            self.setCurrentItem(item)
            self.new_directory_requested.emit([], 0)

        if act_new_dir_sibling and action is act_new_dir_sibling:
            self.setCurrentItem(item)
            self.new_directory_requested.emit([], 1)

        if act_delete_dir and action is act_delete_dir:
            self.setCurrentItem(item)
            self.delete_directory_requested.emit(folder)

        if act_rename_dir and action is act_rename_dir:
            self.setCurrentItem(item)
            self.rename_directory_requested.emit(folder)

        if action in num_acts:
            self.numbered_files_mode_changed.emit(folder_role, num_acts[action])

        if act_reload and action is act_reload:
            self.reload_library_requested.emit(lib_name)

        if act_make_offline and action is act_make_offline:
            self.library_cache_hydrate_requested.emit(lib_name)

        if act_trust_cache and action is act_trust_cache:
            self.trust_cache_reload_toggled.emit(lib_name, act_trust_cache.isChecked())

        if act_disable and action is act_disable:
            self.disable_library_requested.emit(lib_name)

        if act_remove and action is act_remove:
            self.remove_library_requested.emit(lib_name)

    @staticmethod
    def _scan_target(entries, root_item) -> Optional[str]:
        """What a type/collection aggregator node stands for on disk: the deepest
        folder shared by all its entries, or — when other entries share that folder
        and the node's own folders share a name prefix (GSG: materials/GSG_MC001_*) —
        that folder plus a glob. None when nothing strictly inside the library root
        holds only this node's entries: a Quixel "Asphalt" collection resolves to
        all of Downloaded/surface, shared with every other surface."""
        root = root_item.data(0, _FOLDER_PATH_ROLE) if root_item is not None else None
        paths = {os.path.normpath(e.folder_path) for e in (entries or []) if getattr(e, 'folder_path', '')}
        if not root or not paths:
            return None
        try:
            common = os.path.commonpath(list(paths))
        except ValueError:
            return None
        nroot = os.path.normcase(os.path.normpath(root))
        ncommon = os.path.normcase(common)
        if not path_under(ncommon, nroot):
            return None
        own = {os.path.normcase(p) for p in paths}
        others = [os.path.normcase(os.path.normpath(e.folder_path))
                  for e in (root_item.data(0, _USER_ROLE) or []) if getattr(e, 'folder_path', '')]
        others = [o for o in others if o not in own]

        if ncommon != nroot and not any(path_under(o, ncommon) for o in others):
            return common
        heads = {os.path.relpath(p, common).split(os.sep)[0] for p in paths}
        heads.discard(os.curdir)
        prefix = os.path.commonprefix(sorted(heads)) if len(heads) > 1 else ''
        prefix = prefix[:max((i + 1 for i, ch in enumerate(prefix) if not ch.isalnum()), default=0)]
        if not prefix:
            return None
        pattern = os.path.join(common, glob.escape(prefix) + '*')
        npat = os.path.normcase(pattern)
        if any(fnmatch.fnmatchcase(o, npat) for o in others):
            return None
        return pattern

    def _on_selection_changed(self):
        items = self.selectedItems()
        if not items:
            return
        asset_type = items[0].data(0, _ASSET_TYPE_ROLE)
        if asset_type in ('polyhaven_online', 'substance_online'):
            return
        self._prev_selected_item = items[0]
        entries = items[0].data(0, _USER_ROLE)
        if entries is not None:
            self.filter_changed.emit(entries)

    def _on_item_clicked(self, item: QTreeWidgetItem, column: int = 0):
        asset_type = item.data(0, _ASSET_TYPE_ROLE) if item is not None else None
        if asset_type in ('polyhaven_online', 'substance_online'):
            # Online integrations are action triggers, not library folder filters.
            # Restore previous selection so user's current directory view is preserved.
            prev = getattr(self, '_prev_selected_item', None)
            was_blocked = self.blockSignals(True)
            try:
                try:
                    if prev is not None and prev.treeWidget() is self and prev is not item:
                        self.setCurrentItem(prev)
                    else:
                        self.clearSelection()
                except RuntimeError:
                    self._prev_selected_item = None
                    self.clearSelection()
            finally:
                self.blockSignals(was_blocked)
            now = time.monotonic()
            prev_ts = self._last_online_trigger.get(asset_type, 0.0)
            if (now - prev_ts) < 0.65:
                return
            self._last_online_trigger[asset_type] = now
            if asset_type == 'polyhaven_online':
                self.polyhaven_requested.emit()
            else:
                self.substance_requested.emit()

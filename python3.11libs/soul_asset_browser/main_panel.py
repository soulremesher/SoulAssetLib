import contextlib
from copy import copy, deepcopy
import json
import math
import os
import re
import shutil
import stat
import sys
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set

try:
    from PySide6.QtWidgets import (
        QWidget, QVBoxLayout, QHBoxLayout, QSplitter, QSplitterHandle, QTabWidget,
        QComboBox, QLabel, QLineEdit, QPushButton, QToolButton, QFormLayout, QSizePolicy,
        QSlider, QTableWidget, QTableWidgetItem, QAbstractItemView, QHeaderView,
        QFileDialog, QGroupBox, QDoubleSpinBox, QCheckBox, QTextEdit, QScrollArea,
        QMenu, QMessageBox, QFrame, QCompleter, QStyle, QStyleOptionComboBox,
        QTabBar, QStyleOptionTab,
        QInputDialog, QWidgetAction, QGridLayout, QBoxLayout,
        QStyledItemDelegate, QStyleOptionViewItem, QApplication,
        QSpinBox, QPlainTextEdit,
    )
    from PySide6.QtCore import Qt, QSize, QThread, QTimer, Signal, QObject, QEvent, QModelIndex
    from PySide6.QtGui import (
        QSyntaxHighlighter, QTextCharFormat, QColor, QFont, QIcon, QPixmap, QImage,
        QStandardItem, QStandardItemModel, QPainter, QPolygon, QPolygonF, QFontMetrics,
        QUndoStack, QPalette, QTextCursor, QPen, QCursor, QShortcut, QKeySequence,
    )
    from PySide6.QtCore import QRect, QRectF, QPoint, QPointF
    _PYSIDE6 = True
except ImportError:
    from PySide2.QtWidgets import (
        QWidget, QVBoxLayout, QHBoxLayout, QSplitter, QSplitterHandle, QTabWidget,
        QComboBox, QLabel, QLineEdit, QPushButton, QToolButton, QFormLayout, QSizePolicy,
        QSlider, QTableWidget, QTableWidgetItem, QAbstractItemView, QHeaderView,
        QFileDialog, QGroupBox, QDoubleSpinBox, QCheckBox, QTextEdit, QScrollArea,
        QMenu, QMessageBox, QFrame, QCompleter, QStyle, QStyleOptionComboBox,
        QTabBar, QStyleOptionTab,
        QInputDialog, QWidgetAction, QGridLayout, QUndoStack, QBoxLayout,
        QStyledItemDelegate, QStyleOptionViewItem, QApplication, QShortcut,
        QSpinBox, QPlainTextEdit,
    )
    from PySide2.QtCore import Qt, QSize, QThread, QTimer, Signal, QObject, QEvent, QModelIndex
    from PySide2.QtGui import (
        QSyntaxHighlighter, QTextCharFormat, QColor, QFont, QIcon, QPixmap, QImage,
        QStandardItem, QStandardItemModel, QPainter, QPolygon, QPolygonF, QFontMetrics, QPalette,
        QTextCursor, QPen, QCursor, QKeySequence,
    )
    from PySide2.QtCore import QRect, QRectF, QPoint, QPointF
    _PYSIDE6 = False

_MATCH_CONTAINS = Qt.MatchFlag.MatchContains if _PYSIDE6 else Qt.MatchContains
_CASE_INSENSITIVE = Qt.CaseSensitivity.CaseInsensitive if _PYSIDE6 else Qt.CaseInsensitive

from .asset_tree import AssetNavTree, is_countable_entry
from .asset_grid import (AssetGridWidget, _THUMB_SIZE, _SLIDER_DEFAULT, _ALIGN_L, _ALIGN_HC, _ALIGN_R,
                         scan_estimate_suffix, _geo_label)
from .instance_methods import DEFAULT as DEFAULT_INSTANCE_METHOD
from .instance_methods import SCATTER_INSTANCES
from .instance_methods import ITEMS as INSTANCE_METHOD_ITEMS
from .instance_methods import VALUES as INSTANCE_METHOD_VALUES
from .sop_modes import DEFAULT as DEFAULT_SOP_MODE
from .sop_modes import ITEMS as SOP_MODE_ITEMS
from .sop_modes import VALUES as SOP_MODE_VALUES
from .preview_panel import PreviewPanel
from .asset_loader import AssetLoader, _DEFAULT_IMPORT_SETTINGS, _safe_node_name
from .libraries.base import AssetEntry, _ondemand_cache_allowed, _cloud_cache_trusted, is_writable_library, asset_delete_kind, _isdir_no_hang, _ScanAborted, _run_abortable, effective_remote_root, cache_roots_conflict, normalize_tags
from .libraries.generic import GenericLibraryProvider
from .renderers.karma import KarmaBuilder
from .renderers.base import RendererUnavailableError
from .thumbnail_cache import ThumbnailCacheWorker, is_cached
from . import fs_utils
from . import session_snapshot
from . import hdri_preview
from . import debug_log
from . import machine_config
from . import usd_catalog
try:
    from . import monetization
except ImportError:
    monetization = None  # beta zips strip the module — every consumer must tolerate None
from .scan_cache import (begin_scan_cache_generation,
                         invalidate_scan_cache_generation,
                         load_scan_cache, save_scan_cache)
from . import profiling
from .theme import theme, _new_ui_active, _native_chrome, active_theme_qss
from soul_path_utils import (
    env_relative_candidates as _env_relative_candidates,
    path_slash_marker as _path_slash_marker,
    path_under as _path_under,
    paths_overlap as _paths_overlap,
    to_env_relative as _to_env_relative,
    toggle_path_slashes as _toggle_path_slashes,
)
from soul_ui_theme import table_header_style as _table_header_style, status_text_style, status_color
from soul_ui_theme import section_card_style as _section_card_style
from soul_ui_theme import apply_table_style as _apply_table_style
from soul_ui_theme import paint_row_background as _paint_row_background
from soul_ui_theme import theme_qcolor as _theme_qcolor

_PREFERENCE_BINDINGS = (
    ('_user_libs', 'libraries', []),
    ('_import_settings', 'import_settings', _DEFAULT_IMPORT_SETTINGS),
    ('_matnet_placement', 'matnet_placement', 'current'),
    ('_import_into_active_geo', 'import_into_active_geo', True),
    ('_bump_mode', 'bump_mode', 'normal_substitute'),
    ('_mat_path_relative', 'mat_path_relative', True),
    ('_startup_collection_path', 'startup_collection_path', []),
    ('_uv_mode', 'uv_mode', 'uv'),
    ('_simple_import', 'simple_import', False),
    ('_default_renderer', 'default_renderer', 'Karma'),
    ('_auto_thumbnails', 'auto_generate_thumbnails', True),
    ('_usd_import_mode', 'usd_import_mode', 'auto'),
    ('_usd_compose_mode', 'usd_compose_mode', 'reference'),
    ('_combine_crowd_references', 'combine_crowd_references', True),
    ('_proxy_reduce_pct', 'proxy_reduce_pct', 20),
    ('_prefer_cached_usd', 'prefer_cached_usd', True),
    ('_usd_cache_to_hip', 'usd_cache_to_hip', False),
    ('_usd_renderer_suffix', 'usd_renderer_suffix', True),
    ('_cleanup_after_bake', 'cleanup_after_bake', True),
    ('_default_create_instances', 'default_create_instances', False),
    ('_preview_use_hdri', 'preview_use_hdri', False),
    ('_preview_hdri_path', 'preview_hdri_path', ''),
    ('_preview_simple_sphere', 'preview_simple_sphere', False),
    ('_theme_name', 'theme', 'default'),
    ('_default_material_type', 'default_material_type', 'openpbr'),
    ('_prefer_mtlx_builder', 'prefer_mtlx_builder', False),
    ('_use_absolute_paths', 'use_absolute_paths', False),
    ('_material_assign_attr', 'material_assign_attr', 'shop_materialpath'),
    ('_show_nav_counts', 'show_nav_counts', True),
    ('_thumbnail_cache_path', 'thumbnail_cache_path', ''),
    ('_prefer_16bit', 'prefer_16bit_textures', False),
    ('_default_lod', 'default_lod', 'lod0'),
    ('_show_hip_tex_library', 'show_hip_tex_library', False),
    ('_debug_logging', 'debug_logging', False),
    ('_tex_name_from_file', 'tex_name_from_file', False),
    ('_viewport_drop_component', 'viewport_drop_component', True),
    ('_ask_scatter_pieces', 'ask_scatter_pieces', False),
    ('_default_instance_method', 'default_instance_method', DEFAULT_INSTANCE_METHOD),
    ('_instancing_sop_mode', 'instancing_sop_mode', DEFAULT_SOP_MODE),
    ('_split_pieces', 'split_pieces', 'sop'),
    ('_show_asset_counter', 'show_asset_counter', True),
    ('_numbered_files_default', 'numbered_files_default', 'auto'),
    ('_hip_numbered_mode', 'hip_numbered_mode', 'auto'),
    ('_materials_save_dir', 'materials_save_dir', ''),
    ('_material_presets_save_dir', 'material_presets_save_dir', ''),
    ('_shader_networks_save_dir', 'shader_networks_save_dir', ''),
    ('_obj_networks_save_dir', 'obj_networks_save_dir', ''),
    ('_general_networks_save_dir', 'general_networks_save_dir', ''),
    ('_polyhaven_preferred_model_format', 'polyhaven_preferred_model_format', 'USD'),
    ('_polyhaven_preferred_tex_res', 'polyhaven_preferred_tex_res', '4K'),
    ('_polyhaven_preferred_maps', 'polyhaven_preferred_maps', [
        'basecolor', 'normal', 'roughness', 'metalness',
        'displacement', 'ao', 'arm', 'opacity', 'emissive',
    ]),
    ('_substance_watch_dir', 'substance_watch_dir', ''),
    ('_substance_models_dir', 'substance_models_dir', ''),
    ('_substance_textures_dir', 'substance_textures_dir', ''),
    ('_substance_hdris_dir', 'substance_hdris_dir', ''),
    ('_substance_preferred_maps', 'substance_preferred_maps', [
        'basecolor', 'normal', 'roughness', 'metalness',
        'displacement', 'ao', 'arm', 'opacity', 'emissive',
    ]),
    ('_substance_delete_archive', 'substance_delete_archive', False),
)

_ELIDE_M = Qt.TextElideMode.ElideMiddle if _PYSIDE6 else Qt.ElideMiddle
_ELIDE_R = Qt.TextElideMode.ElideRight if _PYSIDE6 else Qt.ElideRight
_ALIGN_VC_L = ((Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft) if _PYSIDE6
               else (Qt.AlignVCenter | Qt.AlignLeft))
_ALIGN_VC_R = ((Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight) if _PYSIDE6
               else (Qt.AlignVCenter | Qt.AlignRight))
_ALIGN_VC_C = ((Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignHCenter) if _PYSIDE6
               else (Qt.AlignVCenter | Qt.AlignHCenter))
_KEY_ESC = Qt.Key.Key_Escape if _PYSIDE6 else Qt.Key_Escape
_BTN_BACK = Qt.MouseButton.BackButton if _PYSIDE6 else Qt.BackButton
_BTN_FWD = Qt.MouseButton.ForwardButton if _PYSIDE6 else Qt.ForwardButton
_K = Qt.Key if _PYSIDE6 else Qt
_GRID_NAV_KEYS = frozenset((
    _K.Key_Up, _K.Key_Down, _K.Key_Left, _K.Key_Right, _K.Key_Home, _K.Key_End,
    _K.Key_PageUp, _K.Key_PageDown, _K.Key_Return, _K.Key_Enter, _K.Key_Backspace,
    _K.Key_Delete,
))
_SP_IGNORED = QSizePolicy.Policy.Ignored if _PYSIDE6 else QSizePolicy.Ignored
_SP_PREFERRED = QSizePolicy.Policy.Preferred if _PYSIDE6 else QSizePolicy.Preferred


def _safe_disconnect(signal):
    """Disconnect all slots from a signal, ignoring the 'was not connected'
    error so callers can disconnect defensively without guarding each one."""
    try:
        signal.disconnect()
    except (RuntimeError, TypeError):
        pass





_HORIZONTAL        = Qt.Orientation.Horizontal if _PYSIDE6 else Qt.Horizontal
_SELECT_ROWS       = QAbstractItemView.SelectionBehavior.SelectRows if _PYSIDE6 else QAbstractItemView.SelectRows
_SELECT_EXTENDED   = QAbstractItemView.SelectionMode.ExtendedSelection if _PYSIDE6 else QAbstractItemView.ExtendedSelection

_THUMBS_DIR  = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'resources', 'thumbs')
_RIG_ICON = {
    'camera': os.path.join(_THUMBS_DIR, 'CameraThumb.png'),
}
_NETWORK_ICON = os.path.join(_THUMBS_DIR, 'NetworkThumb.png')
_SBSAR_ICON = os.path.join(_THUMBS_DIR, 'SbsarThumb.png')


def _reveal_in_file_manager(path: str) -> None:
    """Open *path* in the OS file manager (Explorer / Finder / xdg-open)."""
    import platform
    import subprocess
    if not path or not os.path.isdir(path):
        return
    norm = os.path.normpath(path)
    sysname = platform.system()
    if sysname == 'Windows':
        os.startfile(norm)
    elif sysname == 'Darwin':
        subprocess.Popen(['open', norm])
    else:
        subprocess.Popen(['xdg-open', norm])


def _panel_on_top_default() -> bool:
    # Each platform's native behavior for a Houdini floating panel: macOS gives
    # it NSFloatingWindowLevel (above ALL apps), Windows only keeps it above
    # Houdini's own main window.
    return sys.platform == 'darwin'


def _set_window_on_top(win, on_top: bool) -> bool:
    """Raise/lower a top-level window relative to OTHER APPS' windows.
    macOS: NSWindow level 3 (Houdini's own floating default) vs 0.
    Windows: HWND_TOPMOST vs HWND_NOTOPMOST."""
    try:
        if sys.platform == 'darwin':
            import ctypes, ctypes.util
            objc = ctypes.CDLL(ctypes.util.find_library('objc'))
            objc.sel_registerName.restype = ctypes.c_void_p
            objc.sel_registerName.argtypes = [ctypes.c_char_p]
            send = objc.objc_msgSend
            send.restype = ctypes.c_void_p
            send.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            nswin = send(ctypes.c_void_p(int(win.winId())),
                         objc.sel_registerName(b'window'))
            set_level = ctypes.CDLL(ctypes.util.find_library('objc')).objc_msgSend
            set_level.restype = None
            set_level.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_long]
            set_level(nswin, objc.sel_registerName(b'setLevel:'), 3 if on_top else 0)
            return True
        if sys.platform == 'win32':
            import ctypes
            # argtypes load-bearing: default c_int truncates HWND_TOPMOST (-1) to 0xFFFFFFFF on 64-bit (error 1400)
            u32 = ctypes.WinDLL('user32')
            u32.SetWindowPos.restype = ctypes.c_bool
            u32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                         ctypes.c_int, ctypes.c_int,
                                         ctypes.c_int, ctypes.c_int, ctypes.c_uint]
            SWP_FLAGS = 0x0001 | 0x0002 | 0x0010  # NOSIZE | NOMOVE | NOACTIVATE
            return bool(u32.SetWindowPos(
                int(win.winId()), -1 if on_top else -2, 0, 0, 0, 0, SWP_FLAGS))
    except Exception:
        pass
    return False


class _DropLineOverlay(QWidget):
    """Thin coloured bar drawn across the full viewport width during row reorder."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents if _PYSIDE6
            else Qt.WA_TransparentForMouseEvents)
        self.setAutoFillBackground(False)
        self._color = QColor(theme.drop_indicator)
        self.hide()

    def paintEvent(self, event):
        p = QPainter(self)
        p.fillRect(self.rect(), self._color)
        p.end()


class _DroppableLibTable(QTableWidget):
    """QTableWidget that accepts OS folder drops and internal row reorder."""

    folder_dropped = Signal(str)
    row_moved = Signal(int, int)
    drag_finished = Signal()

    def __init__(self, rows, cols, parent=None):
        super().__init__(rows, cols, parent)
        self.setAcceptDrops(True)
        self.setDragEnabled(True)
        self.setDragDropMode(
            QAbstractItemView.DragDropMode.DragDrop if _PYSIDE6
            else QAbstractItemView.DragDrop)
        self.setDefaultDropAction(
            Qt.DropAction.MoveAction if _PYSIDE6 else Qt.MoveAction)
        self.setDropIndicatorShown(False)
        self.setDragDropOverwriteMode(False)
        self._drag_source_row = -1
        self._drag_target_row = -1
        self._press_row = -1
        self._dimmed_row = -1
        self._drop_line = _DropLineOverlay(self.viewport())

    def _has_folder_urls(self, mime):
        if not mime.hasUrls():
            return False
        return any(os.path.isdir(u.toLocalFile()) for u in mime.urls())

    # Fraction of row height the cursor must enter past the boundary before the line snaps. Middle (1 - 2*EDGE) of each row is a dead zone where the line doesn't move.
    _EDGE_THRESHOLD = 0.33

    def _update_drop_line(self, y_in_viewport):
        """Position the overlay line at the row boundary nearest the cursor.

        Returns the resolved insertion index (post-pop, ready for _user_libs.insert).
        """
        rc = self.rowCount()
        if rc == 0:
            self._drop_line.hide()
            return 0
        # Use the vertical header for row geometry — column 0 is a cell widget (combo), so visualItemRect(self.item(r, 0)) returns a zero rect.
        vh = self.verticalHeader()
        row_at = self.rowAt(y_in_viewport)
        if row_at < 0:
            last = rc - 1
            line_y = vh.sectionViewportPosition(last) + vh.sectionSize(last)
            insert_at = rc
        else:
            top = vh.sectionViewportPosition(row_at)
            height = vh.sectionSize(row_at)
            edge = int(height * self._EDGE_THRESHOLD)
            if y_in_viewport < top + edge:
                line_y = top
                insert_at = row_at
            elif y_in_viewport > top + height - edge:
                line_y = top + height
                insert_at = row_at + 1
            elif self._drag_target_row >= 0:
                # Cursor in the dead zone: keep the last committed position.
                return self._drag_target_row
            else:
                # First update with cursor in dead zone — fall back to midpoint.
                if y_in_viewport < top + height // 2:
                    line_y = top
                    insert_at = row_at
                else:
                    line_y = top + height
                    insert_at = row_at + 1
        thickness = 2
        self._drop_line.setGeometry(0, line_y - thickness // 2,
                                    self.viewport().width(), thickness)
        self._drop_line.show()
        self._drop_line.raise_()
        if insert_at > self._drag_source_row:
            insert_at -= 1
        return insert_at

    def startDrag(self, supportedActions):
        # Under ExtendedSelection, pressing an already-selected row does NOT
        # move "current" (Qt defers it so a multi-selection can be dragged) —
        # currentRow() would name the wrong row. The pressed row is the source.
        self._drag_source_row = (self._press_row if self._press_row >= 0
                                 else self.currentRow())
        self._drag_target_row = -1
        # Dim the dragged row so the solid drop-indicator line stays visible
        # against it. The delegate (paint_row_background) honours _dimmed_row;
        # qss row backgrounds no longer apply since install_row_hover owns them.
        self._dimmed_row = self._drag_source_row
        self.viewport().update()
        self.blockSignals(True)
        super().startDrag(supportedActions)
        self.blockSignals(False)
        self._dimmed_row = -1
        self.viewport().update()
        self._drop_line.hide()
        if (self._drag_target_row >= 0
                and self._drag_target_row != self._drag_source_row):
            self.row_moved.emit(self._drag_source_row, self._drag_target_row)
        else:
            # Qt's default MoveAction handling clears source-row cells in the widget's internal model even when the drop is ignored. drag_finished triggers a rebuild from the parent's _user_libs list to undo it.
            self.drag_finished.emit()
        self._drag_source_row = -1
        self._drag_target_row = -1

    def mousePressEvent(self, event):
        self._press_row = self.indexAt(event.pos()).row()
        if self.itemAt(event.pos()) is None:
            self.clearSelection()
            self.setCurrentIndex(QModelIndex())
        super().mousePressEvent(event)

    def dragEnterEvent(self, event):
        if self._has_folder_urls(event.mimeData()):
            event.acceptProposedAction()
        elif event.source() is self:
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if self._has_folder_urls(event.mimeData()):
            self._drop_line.hide()
            event.acceptProposedAction()
            return
        if event.source() is self and self._drag_source_row >= 0:
            pos = event.position() if hasattr(event, 'position') else event.posF()
            self._drag_target_row = self._update_drop_line(int(pos.y()))
            event.acceptProposedAction()
            return
        event.ignore()

    def dragLeaveEvent(self, event):
        self._drop_line.hide()
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self._drop_line.hide()
        if self._has_folder_urls(event.mimeData()):
            paths = [u.toLocalFile() for u in event.mimeData().urls()
                     if os.path.isdir(u.toLocalFile())]
            if paths:
                for p in paths:
                    self.folder_dropped.emit(p)
                event.acceptProposedAction()
            else:
                event.ignore()
            return
        if event.source() is self and self._drag_source_row >= 0:
            # _drag_target_row was already set in dragMoveEvent.
            event.acceptProposedAction()
            return
        event.ignore()


def _hou_styled(qss: str) -> str:
    """Prepend Houdini's window stylesheet — top-level popups don't inherit it,
    so without this their scrollbars/surfaces render as bare Qt instead of
    matching the in-window widgets. Our rules come after and override."""
    try:
        import hou
        return hou.qt.styleSheet() + qss
    except Exception:
        return qss


class _ComboArrowButton(QToolButton):
    """Blits the arrow section cropped from an offscreen native QComboBox.

    Houdini draws combo chrome (body, arrow strip, triangle) in its QStyle —
    its stylesheet has no drop-down rules — and that style only engages for
    real QComboBox widgets, so no styling of a plain button can match it.
    Rendering a real combo and cropping keeps this pixel-identical to the
    other toolbar combos in every theme, hover state included.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pm_normal = None
        self._pm_hover = None

    def set_section_pixmaps(self, normal, hover):
        self._pm_normal, self._pm_hover = normal, hover
        self.update()

    def paintEvent(self, event):
        pm = self._pm_hover if (self.underMouse() and self._pm_hover) else self._pm_normal
        if pm is None or pm.isNull():
            super().paintEvent(event)
            return
        QPainter(self).drawPixmap(0, 0, pm)

    def enterEvent(self, event):
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.update()


class _ClearGlyphButton(QPushButton):
    """Clear-search ✕ painted with QPainter — a text-glyph button renders
    blank under H22's style, and painting reads live theme tokens so a theme
    switch recolors it without a restyle step."""

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing if _PYSIDE6
                              else QPainter.Antialiasing)
        color = _theme_qcolor(theme.text_primary if self.underMouse()
                              else theme.text_disabled)
        pen = QPen(color, 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap if _PYSIDE6 else Qt.RoundCap)
        painter.setPen(pen)
        r = self.rect()
        inset = round(min(r.width(), r.height()) * 0.3)
        painter.drawLine(r.left() + inset, r.top() + inset,
                         r.right() - inset, r.bottom() - inset)
        painter.drawLine(r.right() - inset, r.top() + inset,
                         r.left() + inset, r.bottom() - inset)

    def enterEvent(self, event):
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.update()


class _FieldFocusFrame(QObject):
    """Mirrors an input's focus onto the QFrame that wraps it, so a chrome-less
    field still answers a click the way every native Houdini field does."""

    _IN = QEvent.Type.FocusIn if _PYSIDE6 else QEvent.FocusIn
    _OUT = QEvent.Type.FocusOut if _PYSIDE6 else QEvent.FocusOut

    def __init__(self, frame, child):
        # No parent on purpose: a QObject-parented Python wrapper is destroyed in
        # the exit cascade and segfaults shiboken (KNOWN_ISSUES → Houdini
        # Limitations). The owner holds it in a list instead.
        super().__init__()
        self._frame = frame
        self._focused = False
        child.installEventFilter(self)

    def refresh(self):
        self._frame.setStyleSheet(theme.field_frame_style(focused=self._focused))

    def eventFilter(self, obj, event):
        etype = event.type()
        if etype in (self._IN, self._OUT):
            self._focused = etype == self._IN
            self.refresh()
        return False


class _UniformTabBar(QTabBar):
    """Every tab reports the Middle segment position. H22's style rounds the
    Beginning/End tabs' bottom corners and squares the rest, so in a 3-tab bar
    only Libraries read as having a stroke under it."""

    _MIDDLE = (QStyleOptionTab.TabPosition.Middle if _PYSIDE6
               else QStyleOptionTab.Middle)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._uniform = _new_ui_active()   # resolved once: this is a paint path

    def initStyleOption(self, option, tabIndex):
        super().initStyleOption(option, tabIndex)
        if self._uniform:
            option.position = self._MIDDLE


class _SingleLineSearchEdit(QTextEdit):
    """Shared single-line QTextEdit base with no-wrap, hidden scrollbars,
    margin reset, and completer navigation routing."""

    submit = Signal()
    browse = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        _no_wrap = QTextEdit.LineWrapMode.NoWrap if _PYSIDE6 else QTextEdit.NoWrap
        _no_bar = Qt.ScrollBarPolicy.ScrollBarAlwaysOff if _PYSIDE6 else Qt.ScrollBarAlwaysOff
        self.setLineWrapMode(_no_wrap)
        self.setVerticalScrollBarPolicy(_no_bar)
        self.setHorizontalScrollBarPolicy(_no_bar)
        self.setTabChangesFocus(True)
        self.document().setDocumentMargin(0)
        if _new_ui_active():
            # H22 paints fields in the bright Base color; fill the whole
            # control with it — the centering viewport margins otherwise
            # expose the window bg as a dark ring around the field.
            self.setBackgroundRole(QPalette.ColorRole.Base if _PYSIDE6 else QPalette.Base)
            self.setAutoFillBackground(True)
        self._placeholder = ''
        self.completer = None
        self._refresh_theme()

    def _refresh_theme(self):
        self.setStyleSheet(theme.search_field_style())

    def setPlaceholderText(self, text):
        # QTextEdit's built-in placeholder word-wraps to the viewport regardless
        # of NoWrap, so a long hint stacks onto a clipped second line in a narrow
        # field. Keep Qt's empty and paint our own single-line, elided.
        self._placeholder = text or ''
        super().setPlaceholderText('')

    def placeholderText(self):
        return self._placeholder

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.toPlainText() or not self._placeholder:
            return
        _vcenter = (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
                    if _PYSIDE6 else Qt.AlignLeft | Qt.AlignVCenter)
        _elide = Qt.TextElideMode.ElideRight if _PYSIDE6 else Qt.ElideRight
        _role = QPalette.ColorRole.PlaceholderText if _PYSIDE6 else QPalette.PlaceholderText
        painter = QPainter(self.viewport())
        painter.setPen(self.palette().color(_role))
        rect = self.viewport().rect()
        text = self.fontMetrics().elidedText(self._placeholder, _elide, rect.width())
        painter.drawText(rect, _vcenter, text)
        painter.end()

    def keyPressEvent(self, event):
        ret   = Qt.Key.Key_Return if _PYSIDE6 else Qt.Key_Return
        enter = Qt.Key.Key_Enter  if _PYSIDE6 else Qt.Key_Enter
        esc   = Qt.Key.Key_Escape if _PYSIDE6 else Qt.Key_Escape
        popup_open = self.completer is not None and self.completer.popup().isVisible()
        if popup_open:
            tab     = Qt.Key.Key_Tab     if _PYSIDE6 else Qt.Key_Tab
            backtab = Qt.Key.Key_Backtab if _PYSIDE6 else Qt.Key_Backtab
            if event.key() in (esc, tab, backtab):
                event.ignore()
                return
        if event.key() in (ret, enter):
            if popup_open:
                if self.completer.popup().currentIndex().isValid():
                    event.ignore()
                    return
                self.completer.popup().hide()
            self.submit.emit()
            return
        if event.key() == esc and self.toPlainText():
            self.clear()
            return
        down = Qt.Key.Key_Down if _PYSIDE6 else Qt.Key_Down
        if event.key() == down and not popup_open:
            self.browse.emit()
            return
        super().keyPressEvent(event)


class _CollectionSearchEdit(_SingleLineSearchEdit):
    """Single-line collection search field driving a manual QCompleter."""

    def __init__(self, parent=None):
        super().__init__(parent)
        _ph = 'Search collections…' if sys.platform == 'darwin' else '🔍  Search collections'
        self.setPlaceholderText(_ph)
        _apply_placeholder_color(self)
        fm = self.fontMetrics()
        self.setFixedHeight(fm.height() + theme.gap_xs * 2)
        self.completer = None
        self._popup_hidden_at = 0.0
        self._arrow_pm_key = None
        self._arrow_refreshing = False
        self._style_reserve = 0
        self._browse_btn = _ComboArrowButton(self)
        self._browse_btn.setObjectName('collection_browse')
        self._browse_btn.setToolTip('Browse all collections')
        self._browse_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus if _PYSIDE6 else Qt.NoFocus)
        self._browse_btn.clicked.connect(self._on_browse_clicked)

    def _arrow_reserve(self) -> int:
        # Style-derived: the full native arrow section width (cropping less
        # clips the triangle). Fallback before the first offscreen render.
        return self._style_reserve or max(18, int(self.fontMetrics().height() * 0.8))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._refresh_arrow_pixmaps()
        fm = self.fontMetrics()
        frame = self.contentsRect()
        inner = frame.height()
        pad = max(0, (inner - fm.height()) // 2)
        # Right margin reserves the embedded ▾ zone so text can never run
        # underneath it (the old combo's arrow-reserve clip, margin-based). The
        # left margin yields first as the field is squeezed toward the ▾, so the
        # text never overlaps the arrow zone.
        reserve = self._arrow_reserve()
        inner_w = max(0, frame.width())
        left = min(theme.gap_sm, max(0, inner_w - reserve))
        self.setViewportMargins(left, pad, reserve, pad)
        self._browse_btn.setGeometry(frame.right() - reserve + 1, frame.top(),
                                     reserve, frame.height())

    def _refresh_arrow_pixmaps(self):
        dpr = self.devicePixelRatioF() if hasattr(self, 'devicePixelRatioF') else 1.0
        key = (self.height(), dpr)
        if self._arrow_pm_key == key or self._arrow_refreshing:
            return
        self._arrow_refreshing = True
        try:
            combo = QComboBox()
            combo.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen if _PYSIDE6
                               else Qt.WA_DontShowOnScreen, True)
            combo.setEditable(True)
            # The offscreen combo is unparented, so the panel-root skin qss
            # never cascades into it — apply it directly or the crop shows
            # native chrome inside a skinned field.
            _skin = active_theme_qss()
            if _skin:
                combo.setStyleSheet(_skin)
            combo_w = max(40, self.fontMetrics().height() * 2)
            combo.setFixedSize(combo_w, self.height())
            opt = QStyleOptionComboBox()
            combo.initStyleOption(opt)
            arrow = combo.style().subControlRect(
                QStyle.CC_ComboBox, opt, QStyle.SC_ComboBoxArrow, combo)
            mirror = False
            if _native_chrome():
                # The H22 new UI draws the arrow section at the combo's LEFT
                # edge, its chevron box extending past the SC_ComboBoxArrow
                # rect (inset + rounding) — crop everything left of the edit
                # field so the box isn't sliced, then mirror so the rounding
                # faces the field's right edge (the chevrons are symmetric).
                # Skinned combos style ::drop-down on the right, so they keep
                # the pre-22 right-section math below.
                field = combo.style().subControlRect(
                    QStyle.CC_ComboBox, opt, QStyle.SC_ComboBoxEditField, combo)
                reserve = max(1, field.x())
                crop_x = 0
                mirror = True
            else:
                reserve = max(1, combo.width() - arrow.x())
                crop_x = combo.width() - reserve
            _under = Qt.WidgetAttribute.WA_UnderMouse if _PYSIDE6 else Qt.WA_UnderMouse
            crops = []
            for hover in (False, True):
                combo.setAttribute(_under, hover)
                pm = combo.grab()
                crop = pm.copy(int(crop_x * dpr), 0,
                               int(reserve * dpr), int(self.height() * dpr))
                if mirror:
                    crop = QPixmap.fromImage(crop.toImage().mirrored(True, False))
                crop.setDevicePixelRatio(dpr)
                crops.append(crop)
            combo.deleteLater()
            self._style_reserve = reserve
            self._browse_btn.set_section_pixmaps(*crops)
            self._arrow_pm_key = key
        finally:
            self._arrow_refreshing = False

    def _on_browse_clicked(self):
        # The completer popup auto-closes on any outside press BEFORE the
        # click lands — a click right after a hide is the close half of the
        # toggle, not a reopen request (same trap as the old combo arrow).
        if time.monotonic() - self._popup_hidden_at < 0.20:
            return
        self.browse.emit()

    def eventFilter(self, obj, ev):
        t = ev.type()
        if t == QEvent.Hide:
            self._popup_hidden_at = time.monotonic()
        if t in (QEvent.Show, QEvent.Hide):
            # The popup's mouse grab eats the button's Leave event — clear the
            # stale hover highlight.
            self._browse_btn.setAttribute(
                Qt.WidgetAttribute.WA_UnderMouse if _PYSIDE6 else Qt.WA_UnderMouse, False)
            self._browse_btn.update()
        return False


class _ElidePathDelegate(QStyledItemDelegate):
    """Deterministic, slash-independent path elision for the libraries table's
    Path column. Qt's default item rendering breaks at '/' (dropping whole
    segments) but never at '\\' (and collapses some backslash paths to 'C:...');
    fm.elidedText is character-based and stable, and ElideMiddle keeps both the
    drive/$VAR root and the leaf visible."""

    def paint(self, painter, option, index):
        _paint_row_background(theme, painter, option, index)
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        if opt.widget is None:
            super().paint(painter, opt, index)
            return
        style = opt.widget.style()
        full = opt.text
        _SE = (QStyle.SubElement.SE_ItemViewItemText if _PYSIDE6
               else QStyle.SE_ItemViewItemText)
        text_rect = style.subElementRect(_SE, opt, opt.widget)
        # Draw background/selection only — blank the text so the style can't
        # re-elide it; we paint the text ourselves below for full control.
        opt.text = ''
        _CE = (QStyle.ControlElement.CE_ItemViewItem if _PYSIDE6
               else QStyle.CE_ItemViewItem)
        style.drawControl(_CE, opt, painter, opt.widget)
        if full:
            elided = opt.fontMetrics.elidedText(full, _ELIDE_R, text_rect.width())
            _SEL = (QStyle.StateFlag.State_Selected if _PYSIDE6
                    else QStyle.State_Selected)
            painter.save()
            if index.row() == getattr(opt.widget, '_dimmed_row', -1):
                painter.setPen(_theme_qcolor(theme.drop_indicator_drag_text))
            elif opt.state & _SEL:
                # NOT palette.HighlightedText — pre-22 Houdini resolves it to
                # black, unreadable on the translucent selection wash; the
                # token derives from that role on H22+.
                painter.setPen(_theme_qcolor(theme.text_on_accent))
            else:
                painter.setPen(opt.palette.color(
                    QPalette.ColorRole.Text if _PYSIDE6 else QPalette.Text))
            painter.drawText(text_rect, _ALIGN_VC_L, elided)
            painter.restore()


class _InspectorPathEdit(QLineEdit):
    """Path line edit that reports Escape so the inspector can cancel an inline
    edit and revert to the read-only display instead of committing."""

    escaped = Signal()

    def keyPressEvent(self, event):
        if event.key() == _KEY_ESC:
            self.escaped.emit()
            return
        super().keyPressEvent(event)


class _PrefResetFilter(QObject):
    """Ctrl+MMB resets a preference widget to its default (Houdini convention)."""

    def __init__(self, reset_fn, parent=None):
        super().__init__(parent)
        self._reset_fn = reset_fn

    def eventFilter(self, obj, event):
        if (event.type() == QEvent.MouseButtonPress
                and event.button() == Qt.MiddleButton
                and event.modifiers() & Qt.ControlModifier):
            self._reset_fn()
            return True
        return False


class _ResetSlider(QSlider):
    """QSlider that resets to its default value on double-click."""

    def __init__(self, default: int, orientation, parent=None):
        super().__init__(orientation, parent)
        self._default = default

    def mouseDoubleClickEvent(self, event):
        self.setValue(self._default)
        super().mouseDoubleClickEvent(event)


def _smaller_font(base):
    """base font one notch down — pixel-aware (Houdini's UI font is pixel-sized,
    so pointSize() is -1 and pointSize-1 would collapse to a 1px smudge)."""
    f = QFont(base)
    ps = f.pointSize()
    if ps > 0:
        f.setPointSize(max(1, ps - 1))
    else:
        px = f.pixelSize()
        if px > 0:
            f.setPixelSize(max(9, int(px * 0.85)))
    return f


class _CollectionSearchDelegate(QStyledItemDelegate):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._fm_cache = {}

    def _get_fm(self, font):
        k = font.key()
        try:
            return self._fm_cache[k]
        except KeyError:
            fm = QFontMetrics(font)
            self._fm_cache[k] = fm
            return fm
    @staticmethod
    def _library(index):
        path = index.data(_COLLECTION_PATH_ROLE) or []
        return path[0] if path else None

    def _is_group_start(self, index):
        if index.row() == 0:
            return True
        prev = index.model().index(index.row() - 1, 0)
        return self._library(prev) != self._library(index)

    @staticmethod
    def _header_font(base):
        f = _smaller_font(base)
        f.setBold(True)
        return f

    def _group_extra(self, option, index):
        """Header band above the first row of each library group — its darker
        background is what separates groups (no divider line)."""
        if not self._is_group_start(index):
            return 0
        header_fm = self._get_fm(self._header_font(option.font))
        header_h = header_fm.height()
        return header_h + theme.gap_xl * 2

    def paint(self, painter, option, index):
        painter.save()
        selected = bool(option.state & (QStyle.StateFlag.State_Selected if _PYSIDE6 else QStyle.State_Selected))
        hovered = bool(option.state & (QStyle.StateFlag.State_MouseOver if _PYSIDE6 else QStyle.State_MouseOver))
        extra = self._group_extra(option, index)
        row_rect = option.rect.adjusted(0, extra, 0, 0)
        if hovered or selected:
            fill = theme.menu_hover_bg if hovered else theme.menu_selected_bg
            painter.fillRect(row_rect, _theme_qcolor(fill))
            # text_on_accent, NOT palette.highlightedText — a top-level popup's
            # palette can resolve that role to black on pre-22.
            primary_color = QColor(theme.text_on_accent)
            secondary_color = primary_color
        else:
            primary_color = option.palette.text().color()
            secondary_color = QColor(theme.text_muted)

        if extra:
            band = QRect(option.rect.left(), option.rect.top(), option.rect.width(), extra)
            painter.fillRect(band, _theme_qcolor(theme.menu_header_bg))
            header_font = self._header_font(option.font)
            header_fm = self._get_fm(header_font)
            painter.setFont(header_font)
            painter.setPen(QColor(theme.text_muted))
            header_rect = band.adjusted(theme.gap_xl, 0, -theme.gap_xl, 0)
            painter.drawText(header_rect, _ALIGN_VC_L,
                             header_fm.elidedText(str(self._library(index) or ''), _ELIDE_R,
                                                  header_rect.width()))

        indent = int(index.data(_COLLECTION_DEPTH_ROLE) or 0) * theme.popup_indent_step
        primary = str(index.data() or '')
        secondary = str(index.data(_COLLECTION_SUBTITLE_ROLE) or '')
        pad_x = theme.gap_xl
        pad_y = theme.gap_sm
        rect = row_rect.adjusted(pad_x + indent, pad_y, -pad_x, -pad_y)
        primary_font = QFont(option.font)
        secondary_font = _smaller_font(option.font)

        painter.setFont(primary_font)
        painter.setPen(primary_color)
        fm_primary = self._get_fm(primary_font)
        align = (Qt.AlignmentFlag.AlignVCenter if _PYSIDE6 else Qt.AlignVCenter)
        primary_rect = QRect(rect.left(), rect.top(), rect.width(), fm_primary.height())
        painter.drawText(primary_rect, align, fm_primary.elidedText(primary, _ELIDE_R, primary_rect.width()))

        if secondary:
            painter.setFont(secondary_font)
            painter.setPen(secondary_color)
            fm_secondary = self._get_fm(secondary_font)
            secondary_rect = QRect(
                rect.left(), primary_rect.bottom() + theme.gap_xs,
                rect.width(), fm_secondary.height()
            )
            elided = fm_secondary.elidedText(secondary, _ELIDE_M, secondary_rect.width())
            painter.drawText(secondary_rect, align, elided)
        painter.restore()

    def sizeHint(self, option, index):
        primary = str(index.data() or '')
        secondary = str(index.data(_COLLECTION_SUBTITLE_ROLE) or '')
        indent = int(index.data(_COLLECTION_DEPTH_ROLE) or 0) * theme.popup_indent_step
        primary_fm = self._get_fm(option.font)
        secondary_fm = self._get_fm(_smaller_font(option.font))
        width = indent + max(primary_fm.horizontalAdvance(primary), secondary_fm.horizontalAdvance(secondary))
        height = primary_fm.height() + secondary_fm.height() + theme.gap_xs + theme.gap_sm * 2
        return QSize(width + theme.gap_xl * 2, height + self._group_extra(option, index))


_RENDERERS      = ['Karma']
_MATERIAL_TYPES = [('Standard Material', 'standard'), ('Open PBR Material', 'openpbr')]
_LABEL_ALIGNS   = {'Center': _ALIGN_HC, 'Left': _ALIGN_L, 'Right': _ALIGN_R}
_MATCHSIZE_OPTS = ['None', 'Match Size', 'Match Size (Auto Scale)']
_MATCHSIZE_VAL  = {'None': 'none', 'Match Size': 'matchsize', 'Match Size (Auto Scale)': 'matchsize_autoscale'}
_MATCHSIZE_LBL  = {v: k for k, v in _MATCHSIZE_VAL.items()}
_GEO_FORMATS    = ['fbx', 'obj', 'abc']   # 'vdb' has fixed defaults (_DEFAULT_IMPORT_SETTINGS) and no card yet — add it here when volumes get real prefs


def _default_virtual_preview(entry) -> str:
    """Icon an entry shows when no thumbnail exists on disk. Resolved lazily and never at scan time — a virtual path must not reach the scan cache."""
    from .libraries.user import is_vdb
    if getattr(entry, 'asset_type', None) == 'node_tree':
        from .geo_preview import renderer_logo_for
        ntm = (entry.metadata or {}).get('node_tree_meta') or {}
        rig_type = ntm.get('rig_type', '')
        if rig_type == 'light':
            from .renderer_icons import virtual_path
            return virtual_path('karma_light')
        if rig_type == 'camera':
            return _RIG_ICON.get('camera', '')
        renderer_key = ntm.get('renderer', '')
        return renderer_logo_for(renderer_key) or _NETWORK_ICON
    if getattr(entry, 'asset_type', None) == 'model':
        file_path = (entry.metadata or {}).get('file', '')
        from .geo_preview import renderer_logo_for
        if is_vdb(file_path):
            return renderer_logo_for('vdb')
    if getattr(entry, 'asset_type', None) == 'material':
        from .geo_preview import renderer_logo_for
        return renderer_logo_for('karma')
    if getattr(entry, 'asset_type', None) == 'sbsar':
        return _SBSAR_ICON
    return ''
_CACHE_ENV      = 'SOUL_ASSET_BROWSER_CACHE'
_PACKAGE_ROOT   = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_USER_LIBS_FILE = os.path.join(_PACKAGE_ROOT, 'user_libraries.json')
_USER_LIBS_TEMPLATE = os.path.join(_PACKAGE_ROOT, 'user_libraries.template.json')
_LOAD_FAILED = 'load failed'
_FAVORITES_FILE = os.path.join(_PACKAGE_ROOT, 'favorites.json')
_HIP_TEX_LIB_NAME = 'Local Library'
_THEMES_DIR     = os.path.join(_PACKAGE_ROOT, 'themes')
_ROLE_BASE = Qt.ItemDataRole.UserRole.value if _PYSIDE6 else Qt.UserRole
_COLLECTION_PATH_ROLE = (Qt.ItemDataRole(_ROLE_BASE) if _PYSIDE6 else _ROLE_BASE)


def _folder_in_library_view(provider, parent, name):
    return (not getattr(provider, 'synthetic_local', False)
            or os.path.normcase(os.path.normpath(parent))
            != os.path.normcase(os.path.normpath(provider.root))
            or name.lower() in ('tex', 'geo'))


class _HipLocalProvider(GenericLibraryProvider):
    synthetic_local = True

    def _scan_walk(self, top, listing_cache, abort=None):
        for path, dirs, files in super()._scan_walk(top, listing_cache, abort=abort):
            if os.path.normcase(os.path.normpath(path)) == os.path.normcase(os.path.normpath(self.root)):
                dirs[:] = [name for name in dirs if _folder_in_library_view(self, path, name)]
                files = []
            yield path, dirs, files
_COLLECTION_SUBTITLE_ROLE = (Qt.ItemDataRole(_ROLE_BASE + 1) if _PYSIDE6 else _ROLE_BASE + 1)
_COLLECTION_SEARCH_ROLE = (Qt.ItemDataRole(_ROLE_BASE + 2) if _PYSIDE6 else _ROLE_BASE + 2)
_COLLECTION_DEPTH_ROLE = (Qt.ItemDataRole(_ROLE_BASE + 3) if _PYSIDE6 else _ROLE_BASE + 3)
_LIB_STATUS_ROLE = _ROLE_BASE + 10  # caches the status state on the cell so a theme recolor needs no filesystem re-probe

# Search-bar filter popup. Keys are the raw entry values; labels are what
# the user sees. Order here drives the menu and chip ordering.
_FILTER_TYPES = (
    ('material',  'Material'),
    ('pbr',       'PBR'),
    ('hdri',      'HDRI'),
    ('model',     'Model'),
    ('plant',     'Plant'),
    ('atlas',     'Atlas'),
    ('texture',   'Texture'),
    ('node_tree', 'Node Tree'),
)
_FILTER_RENDERERS = ()
_FILTER_FORMATS = ('FBX', 'OBJ', 'ABC', 'USD', 'BGEO', 'GLTF')
_TYPE_LABEL = dict(_FILTER_TYPES)
_RENDERER_LABEL = dict(_FILTER_RENDERERS)

_TYPE_TOKENS = frozenset(k for k, _ in _FILTER_TYPES) | {'folder'}
_MAX_POPUP_TAGS = 50


def _numbered_key_at_or_under(key: str, low_prefix: str) -> bool:
    """True when a numbered-files override key IS *low_prefix* or sits under it.
    Stored keys carry the on-disk case, so the comparison is case-insensitive."""
    kl = key.replace(os.sep, '/').strip('/').lower()
    return kl == low_prefix or kl.startswith(low_prefix + '/')


def _normalize_tags(raw) -> frozenset:
    return normalize_tags(raw, _TYPE_TOKENS)


def _verify_remote_plan(plan, state, exists=os.path.exists):
    """Make-Online-only verification body, run off the main thread (a remote stat
    can block in the kernel past any interrupt dialog). *plan* is
    [(entry, local_root, remote_root, swap_fn, local_files)]; *state* is a dict
    the UI polls: 'done' (file count), 'cancelled' (set by the UI), 'result'
    (set here on completion) — (jobs, kept_no_remote, kept_unmapped, bytes_total)."""
    jobs, kept_no_remote, kept_unmapped, bytes_total = [], 0, 0, 0
    try:
        for e, local_root, remote_root, swap, local_files in plan:
            entry_files = []
            for lp in local_files:
                if state.get('cancelled'):
                    return
                rp = swap(lp, local_root, remote_root)
                if rp == lp:
                    kept_unmapped += 1
                elif exists(rp):
                    entry_files.append(lp)
                    try:
                        bytes_total += os.path.getsize(lp)
                    except OSError:
                        pass
                else:
                    kept_no_remote += 1
                state['done'] = state.get('done', 0) + 1
            if entry_files:
                jobs.append((e, entry_files))
        if not state.get('cancelled'):
            state['result'] = (jobs, kept_no_remote, kept_unmapped, bytes_total)
    except Exception as exc:
        state['error'] = exc


@dataclass
class FilterState:
    types:     Set[str] = field(default_factory=set)
    renderers: Set[str] = field(default_factory=set)
    formats:   Set[str] = field(default_factory=set)
    tags:      Set[str] = field(default_factory=set)
    usd_only:  bool = False
    fav_only:  bool = False

    @property
    def is_active(self) -> bool:
        return bool(self.types or self.renderers or self.formats or self.tags
                    or self.usd_only or self.fav_only)

    def clear(self):
        self.types.clear()
        self.renderers.clear()
        self.formats.clear()
        self.tags.clear()
        self.usd_only = False
        self.fav_only = False


_HOUDINI_ORANGE = QColor(theme.houdini_orange)


def _refresh_theme():
    """Re-derive module-level cached colours after a theme switch."""
    global _HOUDINI_ORANGE
    _HOUDINI_ORANGE = QColor(theme.houdini_orange)


class _ScaleSpinBox(QDoubleSpinBox):
    """QDoubleSpinBox that strips trailing zeros (0.0100 → 0.01)."""

    def textFromValue(self, value: float) -> str:
        return '{:g}'.format(value)

    def keyPressEvent(self, event):
        ret = Qt.Key.Key_Return if _PYSIDE6 else Qt.Key_Return
        enter = Qt.Key.Key_Enter if _PYSIDE6 else Qt.Key_Enter
        if event.key() in (ret, enter):
            # Commit and close out, rather than Qt's default commit + select-all.
            self.interpretText()
            self.clearFocus()
            event.accept()
            return
        super().keyPressEvent(event)


from .ui_widgets import FitComboBox as _FitComboBox  # noqa: E402
from .ui_widgets import FlexRow as _FlexRow  # noqa: E402
from .ui_widgets import IgnoreChipsCell as _IgnoreChipsCell  # noqa: E402
from .ui_helpers import (  # noqa: E402
    apply_placeholder_color as _apply_placeholder_color,
    card as _card, check_row as _check_row, ctrl as _ctrl, form as _form,
    form_col as _form_col, hdr as _hdr, lbl as _lbl,
    path_row_layout as _path_row_layout, pref_check as _pref_check,
    pref_combo as _pref_combo, section as _section,
    section_pair as _section_pair, sep as _sep,
)


class _TagHighlighter(QSyntaxHighlighter):
    """Colours the 'tag:' keyword in Houdini orange."""

    def __init__(self, document):
        super().__init__(document)
        self._fmt = QTextCharFormat()
        self._fmt.setForeground(_HOUDINI_ORANGE)
        weight = QFont.Weight.Bold if _PYSIDE6 else QFont.Bold
        self._fmt.setFontWeight(weight)
        self._pattern = re.compile(r'tag:', re.IGNORECASE)

    def highlightBlock(self, text):
        for m in self._pattern.finditer(text):
            self.setFormat(m.start(), len(m.group()), self._fmt)


def _make_view_icon(mode: str, px: int = 14) -> QIcon:
    _transp = Qt.GlobalColor.transparent if _PYSIDE6 else Qt.transparent
    _nopen  = Qt.PenStyle.NoPen         if _PYSIDE6 else Qt.NoPen
    _nobr   = Qt.BrushStyle.NoBrush     if _PYSIDE6 else Qt.NoBrush
    buf = QPixmap(px, px)
    buf.fill(_transp)
    p = QPainter(buf)
    if mode == 'grid':
        inset = max(1, px // 12)
        gap  = max(2, px // 7)
        cell = max(1, (px - inset * 2 - gap) // 2)
        p.setBrush(_nobr)
        p.setPen(QColor(theme.icon_fallback_fg))
        for r in range(2):
            for c in range(2):
                p.drawRect(inset + c * (cell + gap), inset + r * (cell + gap), cell, cell)
    else:
        bar_h = max(1, px // 9)
        gap   = max(1, (px - bar_h * 3) // 4)
        p.setPen(_nopen)
        p.setBrush(QColor(theme.icon_fallback_fg))
        inset = max(1, px // 10)
        for i in range(3):
            p.drawRect(inset, gap + i * (bar_h + gap), px - 2 * inset, bar_h)
    p.end()
    return QIcon(buf)


def _make_star_icon(px: int = 14) -> QIcon:
    _transp = Qt.GlobalColor.transparent if _PYSIDE6 else Qt.transparent
    _nobrush = Qt.BrushStyle.NoBrush if _PYSIDE6 else Qt.NoBrush

    def _points() -> QPolygonF:
        center = px / 2.0
        radius = px * 0.43
        inner = radius * 0.4
        points = []
        for i in range(10):
            angle = math.pi / 2 - i * math.pi / 5
            r = radius if i % 2 == 0 else inner
            points.append(QPointF(center + r * math.cos(angle),
                                  center - r * math.sin(angle)))
        return QPolygonF(points)

    def _pix(colour: str, filled: bool) -> QPixmap:
        buf = QPixmap(px, px)
        buf.fill(_transp)
        p = QPainter(buf)
        p.setRenderHint(QPainter.RenderHint.Antialiasing if _PYSIDE6 else QPainter.Antialiasing, True)
        p.setPen(QColor(theme.badge_outline if filled else colour))
        p.setBrush(QColor(colour) if filled else _nobrush)
        p.drawPolygon(_points())
        p.end()
        return buf

    icon = QIcon()
    _normal = QIcon.Mode.Normal if _PYSIDE6 else QIcon.Normal
    _off = QIcon.State.Off if _PYSIDE6 else QIcon.Off
    _on = QIcon.State.On if _PYSIDE6 else QIcon.On
    icon.addPixmap(_pix(theme.star_empty, False), _normal, _off)
    icon.addPixmap(_pix(theme.star_fill, True), _normal, _on)
    return icon


class _SearchEdit(_SingleLineSearchEdit):
    """Single-line QTextEdit with tag: syntax highlighting.

    Emits search_changed(str) on every keystroke.
    Prevents Enter from inserting newlines.
    """

    search_changed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setPlaceholderText("Search assets… (or type 'tag:')")
        _apply_placeholder_color(self)
        fm = self.fontMetrics()
        self.setFixedHeight(fm.height() + theme.gap_xs * 2)
        self._highlighter = _TagHighlighter(self.document())
        self.textChanged.connect(lambda: self.search_changed.emit(self.toPlainText()))

        self._search_icon = QLabel(self)
        self._search_icon.setObjectName('search_icon')
        self._search_icon.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents if _PYSIDE6 else Qt.WA_TransparentForMouseEvents)
        self._update_search_icon()

        self._clear_btn = _ClearGlyphButton(self)
        self._clear_btn.setObjectName('search_clear')
        self._clear_btn.setToolTip('Clear search (Esc)')
        self._clear_btn.setCursor(Qt.CursorShape.PointingHandCursor if _PYSIDE6 else Qt.PointingHandCursor)
        self._clear_btn.setFixedSize(16, 16)
        self._clear_btn.hide()
        self._clear_btn.clicked.connect(self.clear)
        self.textChanged.connect(self._update_clear_btn)

    def _update_search_icon(self):
        icon = _BrowserContent._houdini_icon('BUTTONS_search')
        px = 14
        if icon is not None and not icon.isNull():
            pm = icon.pixmap(px, px)
        else:
            pm = QPixmap(px, px)
            pm.fill(Qt.GlobalColor.transparent if _PYSIDE6 else Qt.transparent)
            p = QPainter(pm)
            p.setRenderHint(QPainter.RenderHint.Antialiasing if _PYSIDE6 else QPainter.Antialiasing)
            pen = QPen(QColor(theme.text_muted))
            pen.setWidthF(1.5)
            p.setPen(pen)
            p.drawEllipse(QRectF(1.5, 1.5, 7.0, 7.0))
            p.drawLine(QPointF(7.0, 7.0), QPointF(11.5, 11.5))
            p.end()
        self._search_icon.setPixmap(pm)
        self._search_icon.setFixedSize(px, px)

    def _refresh_theme(self):
        super()._refresh_theme()
        if hasattr(self, '_search_icon'):
            self._update_search_icon()

    def _update_clear_btn(self):
        self._clear_btn.setVisible(bool(self.toPlainText()))
        active = bool(self.toPlainText().strip())
        if self.property('searchActive') != active:
            self.setProperty('searchActive', active)
            self.style().unpolish(self)
            self.style().polish(self)
            self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        fm = self.fontMetrics()
        inner = self.contentsRect().height()
        pad = max(0, (inner - fm.height()) // 2)

        icon_w = self._search_icon.width() if hasattr(self, '_search_icon') else 14
        left_pad = theme.gap_md
        icon_y = (self.height() - (self._search_icon.height() if hasattr(self, '_search_icon') else 14)) // 2
        if hasattr(self, '_search_icon'):
            self._search_icon.move(left_pad, icon_y)

        reserve = (self._clear_btn.width() + theme.gap_xs) if hasattr(self, '_clear_btn') else 0
        total_left = left_pad + icon_w + theme.gap_sm
        self.setViewportMargins(total_left, pad, theme.gap_sm + reserve, pad)

        if hasattr(self, '_clear_btn'):
            btn_y = (self.height() - self._clear_btn.height()) // 2
            self._clear_btn.move(self.width() - self.frameWidth() - reserve, btn_y)


def _model_bake_thumbnail(entry):
    from .asset_loader import model_bake_plan
    source, lods, _ = model_bake_plan(entry)
    if not source:
        return ''
    if source.lower().endswith(('.usd', '.usda', '.usdc', '.usdz')):
        candidate = os.path.join(os.path.dirname(source), 'thumbnail.png')
        return candidate if os.path.isfile(candidate) else ''
    if entry.metadata.get('vars'):
        stem = re.sub(r'[^A-Za-z0-9_]', '_', entry.name) or 'asset'
    else:
        stem = (fs_utils.safe_stem(lods[0]['fbx'], strip_lod=True) if len(lods) > 1
                else fs_utils.safe_stem(source))
    roots = getattr(entry, '_usd_preview_roots', None) or [os.path.dirname(source)]
    for root in roots:
        candidate = os.path.join(root, 'usd', stem, 'thumbnail.png')
        if os.path.isfile(candidate):
            return candidate
    return ''


def _resolve_entry_preview(e, cache_root, renderer_name):
    """Lazily backfill preview_path for a single entry from generated cache
    thumbnails / renderer icons. Ran once per entry (gated on
    preview_resolved). Mirrors the former four-pass backfill, applied only
    to entries the grid is about to display. No-op for assets whose preview
    was already found on disk by the provider scan."""
    if getattr(e, 'preview_resolved', False):
        return
    e.preview_resolved = True
    from .hdri_preview import generated_if_valid
    from .libraries.user import is_component_builder_thumb
    at = getattr(e, 'asset_type', None)
    lib = e.library
    _jpg = None

    def _get_jpg():
        nonlocal _jpg
        if _jpg is None:
            _jpg = hdri_preview.mirrored_thumb_path(e, cache_root) or ''
        return _jpg

    # before the on-disk check: a generated HDRI or texture thumb beats whatever fallback the scan found
    if at in ('hdri', 'texture', 'atlas', 'pbr'):
        jpg = _get_jpg()
        if jpg and generated_if_valid(jpg):
            e.preview_path = jpg
            return

    preview_parent = getattr(e, '_session_preview_parent', None)
    if preview_parent is not None:
        _resolve_entry_preview(preview_parent, cache_root, renderer_name)
        e.preview_path = preview_parent.preview_path
        e.preview_is_remote = preview_parent.preview_is_remote
    pp = getattr(e, 'preview_path', None)
    # before the on-disk check: a thumbnail the user made (generated or custom)
    # beats the bake's own thumbnail sidecar the scan adopted as the preview —
    # that file still shows for an asset with none
    if at in ('model', 'node_tree') and is_component_builder_thumb(pp):
        jpg = _get_jpg()
        if jpg and generated_if_valid(jpg):
            e.preview_path = jpg
            return
    if pp:
        try:
            st = os.stat(pp)
            if stat.S_ISREG(st.st_mode) and st.st_size > 128:
                return
            if stat.S_ISREG(st.st_mode):
                pp = None
                e.preview_path = None
        except OSError:
            pass
    from .renderer_icons import is_virtual
    # Synced-cache: local preview absent → point at the remote copy WITHOUT statting it (a per-entry NAS stat froze the UI on large folders); the background thumb worker discovers missing files harmlessly.
    if (pp and not is_virtual(pp) and lib is not None and getattr(lib, '_cache_enabled', None)
            and lib._cache_enabled() and lib.remote_reachable(cached=True)):
        rp = lib.to_remote_path(pp)
        if rp:
            e.preview_path = rp
            e.preview_is_remote = True
            return
    jpg = _get_jpg()
    if jpg and generated_if_valid(jpg):
        e.preview_path = jpg
        return

    if at == 'model':
        baked = _model_bake_thumbnail(e)
        if baked:
            e.preview_path = baked
            return

    if not cache_root:
        e.preview_path = pp or _default_virtual_preview(e)
        return

    if at in ('node_tree', 'material'):
        from .mat_preview import _cache_path as _mat_cache_path, cache_key_for_entry
        ntm = (e.metadata or {}).get('node_tree_meta', {})
        renderer = ntm.get('renderer', '')
        if at == 'material':
            renderer = renderer_name
        if renderer:
            mat_jpg = _mat_cache_path(renderer, cache_key_for_entry(e), cache_root)
            try:
                if generated_if_valid(mat_jpg) and os.path.getsize(mat_jpg) > 128:
                    e.preview_path = mat_jpg
                    return
            except OSError:
                pass

    from . import geo_preview as _geo_shared
    shared_jpg = _geo_shared.existing_shared_thumb_for_entry(e, cache_root)
    if shared_jpg:
        e.preview_path = shared_jpg
        return

    if at in ('node_tree', 'model', 'material', 'sbsar'):
        e.preview_path = _default_virtual_preview(e) or pp


class _SessionFolderWorker(QThread):
    ready = Signal(object)

    def __init__(self, path, provider, serial, selection, parent=None):
        super().__init__(parent)
        self.path = path
        self.provider = provider
        self.serial = serial
        self.selection = selection
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        def children():
            paths = []
            with os.scandir(self.path) as listing:
                for entry in listing:
                    if self._cancelled:
                        raise _ScanAborted()
                    if (not entry.name.startswith('.')
                            and _folder_in_library_view(self.provider, self.path, entry.name)
                            and entry.is_dir()):
                        paths.append(entry.path)
            return paths

        try:
            paths = _run_abortable(children, lambda: self._cancelled)
        except (FileNotFoundError, NotADirectoryError):
            paths = False
        except (OSError, _ScanAborted):
            paths = None
        if not self._cancelled:
            self.ready.emit(paths)


class _SessionDisplayWorker(QThread):
    ready = Signal(object)

    def __init__(self, jobs, cache_root, renderer, stamp_sync, parent=None):
        super().__init__(parent)
        self._jobs = jobs
        self._cache_root = cache_root
        self._renderer = renderer
        self._stamp_sync = stamp_sync
        self._cancelled = False
        from .worker_environment import capture
        self._environment = capture(entry.library for _, entry in jobs)

    def cancel(self):
        self._cancelled = True

    def run(self):
        self._environment.run(self._run)

    def _run(self):
        def prepare():
            results = []
            for token, entry in self._jobs:
                if self._cancelled:
                    break
                try:
                    _resolve_entry_preview(entry, self._cache_root, self._renderer)
                    from .renderer_icons import is_virtual
                    if (self._cache_root and entry.preview_path and not is_virtual(entry.preview_path)
                            and not entry.preview_is_remote):
                        entry._session_thumbnail_stale = (entry.preview_path
                            if not is_cached(entry.preview_path, self._cache_root) else None)
                    if not self._cache_root and entry.preview_path and not is_virtual(entry.preview_path):
                        image = QImage(entry.preview_path)
                        keep = Qt.AspectRatioMode.KeepAspectRatio if _PYSIDE6 else Qt.KeepAspectRatio
                        entry._session_preview_image = (entry.preview_path, image.scaled(512, 512, keep))
                    lib = entry.library
                    if (self._stamp_sync and lib is not None
                            and lib._remote_backed()):
                        entry._cache_synced = _compute_entry_synced(entry)
                        if not entry._cache_synced:
                            entry._library_reachable = (lib.remote_reachable(cached=True)
                                if lib._cache_enabled() else _isdir_no_hang(lib.root))
                        entry._sync_checked = True
                    results.append((token, entry))
                except Exception:
                    results.append((token, None))
                    debug_log.exc('session_display')
            return results

        try:
            results = _run_abortable(prepare, lambda: self._cancelled)
        except _ScanAborted:
            results = []
        if not self._cancelled:
            self.ready.emit(results)


class _ScanWorker(QThread):
    """Background thread that runs library scans without blocking the UI.

    Accepts a list of (provider, scan_dir, force) jobs and processes them
    sequentially.  Each job tries the disk cache first (unless force=True),
    falls back to a live scan, and writes the result back to the cache.

    All work is pure Python / OS file I/O — no Qt widgets or hou.* calls
    are made inside run(), so it is safe to execute off the main thread.

    Signals:
        finished(all_entries, path_roots) — emitted when all jobs complete
            or the worker is cancelled.  path_roots is the list of
            (raw_root, expanded_root) tuples already resolved on the
            main thread before the worker was started.
    """

    finished = Signal(object, object, object)
    progress = Signal(int, int, str)
    sub_progress = Signal(int, int, int, str)   # dirs visited, entries found so far, estimated total (-1 = unknown, from last scan's cache), library name — a heartbeat WITHIN one library's scan

    def __init__(self, jobs: list, path_roots: list, parent=None, scan_delay: float = 0.0):
        super().__init__(parent)
        self._jobs       = jobs        # [(provider, scan_dir, force), ...]
        self._path_roots = path_roots  # [(raw, expanded), ...]
        self._cancelled  = False
        self._scan_delay = scan_delay  # one-time pause before the FIRST live scan
        self._delayed    = False
        self._timings    = []  # (name, ms, entries, cache_hit) when SOULASSETLIB_PROFILE on
        self._cache_generations = []
        self._session_tickets = {}
        self._session_payloads = {}
        self._complete_names = set()
        self._local_fallback_names = set()
        self._offline_served_names = set()
        from .worker_environment import capture
        self._environment = capture(provider for provider, _, _ in jobs)
        for provider, scan_dir, _force in self._jobs:
            generation = begin_scan_cache_generation(provider, scan_dir)
            self._cache_generations.append((provider, scan_dir, generation))
            key = getattr(provider, '_session_identity', None)
            if key is not None:
                self._session_tickets[provider.name] = session_snapshot.begin(
                    _USER_LIBS_FILE, provider.name, key)

    def cancel(self):
        self._cancelled = True
        self._session_payloads.clear()
        for provider, scan_dir, generation in self._cache_generations:
            invalidate_scan_cache_generation(
                provider, generation=generation, cache_dir=scan_dir)

    def _cancellable_sleep(self, seconds: float) -> bool:
        """Sleep in small slices so cancel() takes effect promptly. Returns
        False if cancelled mid-sleep."""
        slices = max(1, int(seconds / 0.05))
        for _ in range(slices):
            if self._cancelled:
                return False
            time.sleep(seconds / slices)
        return not self._cancelled

    def run(self):
        self._environment.run(self._run)

    def _run(self):
        all_entries = []
        skipped_names = []
        scanned_names = set()
        _abort = lambda: self._cancelled
        _installed = []   # (provider, cb) this worker hooked — see the finally below
        try:
            total = len(self._jobs)
            for job_idx, (provider, scan_dir, force) in enumerate(self._jobs, 1):
                if self._cancelled:
                    break
                self.progress.emit(job_idx, total, provider.name)
                # Set once, covers BOTH the cache-freshness check (_dir_fingerprint,
                # which can be just as slow as the live walk against a remote/cloud
                # root — found 2026-07-24) and the live scan below. e defaults to -1
                # (no "entries found" concept during the cache check) so one callback
                # shape covers both callers; sub_progress/show_scanning render the
                # two phases differently based on that sentinel. The estimated
                # folder total is read from provider._est_dir_count (stashed by
                # load_scan_cache from the PREVIOUS successful scan's cache, before
                # this callback ever fires) rather than passed in — keeps this a
                # no-op for the (unlikely) first-ever scan where no estimate exists.
                def _emit_sub_progress(d, e=-1, _p=provider, _n=provider.name):
                    if self._cancelled:   # an abandoned walk must not emit onto a possibly-deleted worker
                        return
                    est = getattr(_p, '_est_dir_count', None)
                    self.sub_progress.emit(d, e, -1 if est is None else est, _n)
                provider._progress_cb = _emit_sub_progress
                provider._abort_scan = _abort   # before the freshness check, not just scan() — the fingerprint walk is equally slow remote and was uncancellable
                _installed.append((provider, _emit_sub_progress))
                # Existence check lives in the worker (a slow mount must not block the UI); wrapped so cancel can interrupt a hung isdir too.
                _cache_on = bool(getattr(provider, '_cache_enabled', lambda: False)())
                if not _cache_on and not _run_abortable(
                        lambda: os.path.isdir(getattr(provider, 'root', '')), _abort):
                    skipped_names.append(provider.name)
                    continue
                prof = profiling.enabled()
                cache_hit = False
                lib_ms = 0.0
                complete = True
                t_lib = profiling.now_ms() if prof else 0.0
                entries = None if force else _run_abortable(
                    lambda: load_scan_cache(provider, scan_dir), _abort)
                if entries is not None:
                    cache_hit = True
                    lib_ms = (profiling.now_ms() - t_lib) if prof else 0.0
                if entries is None:
                    # Synced cache + remote offline: serve the last-good cache rather
                    # than scanning the partial local tree and clobbering it.
                    if (getattr(provider, '_cache_enabled', None) and provider._cache_enabled()
                            and not provider.remote_reachable()):
                        complete = False
                        _var = provider.remote_misconfigured()
                        if _var:
                            # Remote var unset → run as LOCAL, live-scanned, never saved
                            # (a partial cache-machine tree would poison the shared cache);
                            # skipped spares favorites, filtered quiet in _on_scan_finished.
                            from .scan_cache import _record_miss
                            _record_miss(provider.name,
                                         "remote_root '{}' — ${} is not set on this machine; "
                                         'serving a live local scan (not cached)'.format(
                                             getattr(provider, 'remote_root', ''), _var))
                            skipped_names.append(provider.name)
                            if self._scan_delay and not self._delayed:
                                self._delayed = True
                                if not self._cancellable_sleep(self._scan_delay):
                                    break
                            t_lib = profiling.now_ms() if prof else 0.0
                            entries = _run_abortable(provider.scan, _abort)
                            lib_ms = (profiling.now_ms() - t_lib) if prof else 0.0
                            if not getattr(provider, '_scan_errors', 0):
                                self._local_fallback_names.add(provider.name)
                        else:
                            t_lib = profiling.now_ms() if prof else 0.0
                            from .scan_cache import load_offline_scan_cache
                            entries = _run_abortable(
                                lambda: load_offline_scan_cache(provider, scan_dir), _abort)
                            cache_hit = entries is not None
                            lib_ms = (profiling.now_ms() - t_lib) if prof else 0.0
                            if entries is not None:
                                self._offline_served_names.add(provider.name)
                            if entries is None:
                                # offline AND no cached scan: the library would vanish
                                # silently — surface it instead (skipped warning + miss log)
                                from .scan_cache import _record_miss
                                _record_miss(provider.name,
                                             'remote unreachable ({}) and no cached scan — '
                                             'library hidden until the remote is reachable'.format(
                                                 provider._remote_root_expanded() or getattr(provider, 'remote_root', '')))
                                skipped_names.append(provider.name)
                                entries = []
                    else:
                        # Cache miss → a heavy recursive scan. Defer the FIRST one on initial load so Houdini can finish its own startup disk I/O.
                        if (self._scan_delay and not self._delayed
                                and not getattr(provider, 'cache_disabled', False)):
                            self._delayed = True
                            if not self._cancellable_sleep(self._scan_delay):
                                break
                        t_lib = profiling.now_ms() if prof else 0.0
                        entries = _run_abortable(provider.scan, _abort)
                        lib_ms = (profiling.now_ms() - t_lib) if prof else 0.0
                        if getattr(provider, '_scan_errors', 0):
                            skipped_names.append(provider.name)  # degraded walk — spare favorites, don't cache the partial tree
                        elif not self._cancelled:                # a superseded worker must not clobber the new worker's cache
                            try:
                                _run_abortable(
                                    lambda: save_scan_cache(provider, scan_dir, entries), _abort)
                            except _ScanAborted:
                                # Another panel can own the cache write without invalidating this panel's scan.
                                if self._cancelled:
                                    raise
                if prof:
                    self._timings.append((provider.name, lib_ms, len(entries or []), cache_hit))
                if complete and provider.name not in skipped_names and not self._cancelled:
                    self._complete_names.add(provider.name)
                    if provider.name in self._session_tickets:
                        try:
                            payload = session_snapshot.encode(entries)
                            if not self._cancelled:
                                self._session_payloads[provider.name] = payload
                        except Exception:
                            debug_log.exc('session_snapshot')
                all_entries.extend(entries)
                scanned_names.add(provider.name)
        except _ScanAborted:
            pass   # cancelled mid-blocking-call — finish as a cancelled scan (unscanned libs count as skipped below)
        except Exception:
            debug_log.exc('scan_worker', always=True)
        finally:
            # EVERY exit path, not just the job that completed: a leaked _progress_cb emits onto a
            # QThread Qt may already have destroyed, and a leaked _abort_scan makes the main-thread
            # _reload_library read this dead worker's cancel flag. Identity-checked because a
            # superseded worker unwinds AFTER its replacement has hooked the same provider —
            # clearing blindly would leave the new scan uncancellable and silent.
            for _p, _cb in _installed:
                if getattr(_p, '_abort_scan', None) is _abort and not self._cancelled:
                    # Only on a CLEAN unwind. After a cancel the flag must stay installed: threads
                    # _run_abortable abandoned are still inside save_scan_cache/_dir_fingerprint,
                    # which re-read it off the provider (scan_cache.py:490, 393, 471) — nulling it
                    # would let a cancelled save clobber a newer worker's cache and would start an
                    # unpollable fingerprint walk, recreating the ghost this fix removes.
                    _p._abort_scan = None
                if getattr(_p, '_progress_cb', None) is _cb:
                    _p._progress_cb = None
        # unscanned (exception/cancel) counts as skipped — pruning must not mistake it for deleted
        skipped_names += [p.name for p, _, _ in self._jobs
                          if p.name not in scanned_names and p.name not in skipped_names]
        self.finished.emit(all_entries, self._path_roots, skipped_names)


class _HDRIPreviewWorker(QThread):
    progress = Signal(int, int)
    finished = Signal(object)

    def __init__(self, jobs: list, cache_root: str, parent=None,
                 backend=None, force: bool = False):
        super().__init__(parent)
        self._jobs = jobs
        self._cache_root = cache_root
        self._cancelled = False
        self._backend = backend
        self._force = force

    def cancel(self):
        self._cancelled = True

    def run(self):
        import threading
        from .background_jobs import run_ordered
        backend = self._backend
        if backend is None:
            from . import hdri_preview as backend
        results = {}
        lock = threading.Lock()
        total = len(self._jobs)
        if total == 0:
            self.finished.emit(results)
            return

        cache_worker = ThumbnailCacheWorker([], self._cache_root, _THUMB_SIZE)
        abort = lambda: self._cancelled

        def _run_one(item):
            source, lib_name, lib_root = item
            if self._cancelled:
                return
            if self._force:
                jpg = backend.ensure_preview(
                    source, self._cache_root, lib_name, lib_root, force=True, abort=abort)
            else:
                jpg = backend.ensure_preview(
                    source, self._cache_root, lib_name, lib_root, abort=abort)
            if jpg and os.path.isfile(jpg) and not self._cancelled:
                try:
                    cache_worker._process_one(jpg, force=True)
                except Exception:
                    pass
            with lock:
                results[source] = jpg

        workers = min(8, os.cpu_count() or 4) if total > 1 else 1
        for current, _err in run_ordered(self._jobs, _run_one, abort, workers=workers):
            self.progress.emit(current, total)
        self.finished.emit(results)


class _CacheSizeWorker(QThread):
    # not named 'finished' — QThread has a built-in signal of that name
    measured = Signal(str, object, int)

    def __init__(self, lib_name, root, parent=None):
        super().__init__(parent)
        self._lib_name = lib_name
        self._root = root
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        total = 0
        count = 0
        for dirpath, _dirnames, filenames in os.walk(self._root):
            if self._cancelled:
                return   # never emit a stale size into another library's label
            for fn in filenames:
                try:
                    total += os.path.getsize(os.path.join(dirpath, fn))
                    count += 1
                except OSError:
                    pass
        if not self._cancelled:
            self.measured.emit(self._lib_name, total, count)


class _GeoPreviewWorker(QThread):
    progress = Signal(int, int)
    finished = Signal(object)

    def __init__(self, jobs: list, cache_root: str, parent=None, sequence_sources=None, force: bool = False):
        super().__init__(parent)
        self._jobs = jobs
        self._cache_root = cache_root
        self._sequence_sources = sequence_sources or {}
        self._force = force
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        from . import geo_preview
        results = {}
        if not self._cancelled:
            results = geo_preview.ensure_previews_batch(
                self._jobs, self._cache_root,
                abort=lambda: self._cancelled,   # cancel() now kills a running batch
                progress=self.progress.emit,
                sequence_sources=self._sequence_sources,
                force=self._force)
        if results and not self._cancelled:
            cache_worker = ThumbnailCacheWorker([], self._cache_root, _THUMB_SIZE)
            seen_jpgs = set()
            for jpg in results.values():
                if self._cancelled:
                    break
                if jpg and jpg not in seen_jpgs and os.path.isfile(jpg):
                    seen_jpgs.add(jpg)
                    try:
                        cache_worker._process_one(jpg, force=True)
                    except Exception:
                        pass
        self.finished.emit({
            'cancelled': self._cancelled,
            'results': results,
        })


def _remote_thumb_source(lib, source: str, lib_root: str):
    """Un-pulled synced-cache source → its remote twin plus the remote root, so
    thumbnail generators can read straight off the mount. Swapping BOTH keeps
    cache_path_for keying identical (same relative tail vs either root), so the
    generated JPG lands where the local-keyed display lookup already searches."""
    if source and not os.path.isfile(source):
        ce = getattr(lib, '_cache_enabled', None)
        if ce and ce() and lib.remote_reachable(cached=True):
            remote = lib.to_remote_path(source)
            if remote:
                return remote, lib._remote_root_expanded()
    return source, lib_root


def _has_frame_token(path: str) -> bool:
    """True only for a real $F frame token — a bare '$F' test also matches $FAB_LIBRARY_ROOT."""
    import re as _re
    return bool(_re.search(r'\$F(?![A-Za-z_])', path or ''))


def _frame_glob_matches(path: str) -> list:
    """Existing files for a path containing a $F frame token — literal segments are glob-escaped (brackets in folder names are glob char-classes)."""
    import glob as _glob
    from soul_tools.scene_deps import seq_glob
    return _glob.glob(seq_glob(path))


def _sync_path_exists(path: str) -> bool:
    """os.path.exists that understands $F frame tokens (image sequences) — any matching frame counts as present."""
    if _has_frame_token(path):
        return bool(_frame_glob_matches(path))
    return os.path.exists(path)


def _reload_job_force(lib: dict, force: bool, smart: bool, cache_on: bool) -> bool:
    """Whether a 'smart' Reload should force-walk this library over the network.
    A synced NAS/cloud library has no local fingerprint, so 'smart' would
    otherwise always force it (see _load_libraries) — trust_cache_on_reload
    is the per-library opt-out: skip the walk, serve the last-saved cache,
    same as a Shift-click/force reload remains the deliberate escape hatch."""
    return force or (smart and cache_on and not lib.get('trust_cache_on_reload', False))


def _compute_entry_synced(e) -> bool:
    """Shared by the lazy per-display stamp and the footer aggregate worker — LOCAL stats only."""
    lib = e.library
    try:
        files = lib.get_asset_files(e)
        if files:
            return all((not pth) or (_sync_path_exists(pth) and not fs_utils.is_online_only(pth))
                       for pth in files.values())
        # textureless assets (e.g. params-only glass) enumerate no files — present folder means nothing left to pull
        return os.path.isdir(e.folder_path)
    except Exception:
        return False


class AssetBrowserPanel(QWidget):
    """
    Thin outer shell kept alive by Houdini's Python Panel system.
    All real content lives in _BrowserContent, swapped on hot-reload.
    """

    def minimumSizeHint(self):
        return QSize(0, 0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Houdini's GL pane host (RE_WindowDrawable) sizes this shell manually,
        # not via a layout, and after a hot-reload content swap can park it at
        # 0 height (black panel). Correct it whenever it happens — deferred a
        # tick so we never fight inside the host's own resize pass. A hidden
        # tab legitimately sits at 0 (_unstarve gates on isVisible).
        if self.height() == 0:
            QTimer.singleShot(0, self._unstarve)

    def _unstarve(self):
        try:
            host = self.parentWidget()
            if (host is not None and self.height() == 0 and host.height() > 0
                    and self.isVisible()):
                self.resize(host.width(), host.height())
        except Exception:
            pass

    def keyPressEvent(self, event):
        # Houdini parks keyboard focus on this shell (pane-root focus), and Qt
        # propagates unhandled keys to parents, never down into children — so
        # the content's panel-scoped shortcuts (Ctrl+A/Z/Y, Esc) need this relay.
        if self._content is not None:
            self._content.keyPressEvent(event)
            if event.isAccepted():
                return
        super().keyPressEvent(event)

    def focusInEvent(self, event):
        # Houdini steals a just-clicked input's focus onto this shell; on a non-Browse
        # tab hand it back to the input under the cursor (mouse-reason only, so an
        # Enter close-out settles; Browse keeps shell focus for the grid relay).
        super().focusInEvent(event)
        mouse_reason = Qt.FocusReason.MouseFocusReason if _PYSIDE6 else Qt.MouseFocusReason
        if event.reason() != mouse_reason:
            return
        content = self._content
        if content is None or getattr(content, '_tabs', None) is None \
                or content._tabs.currentIndex() == 0:
            return
        w = QApplication.widgetAt(QCursor.pos())
        nofocus = Qt.FocusPolicy.NoFocus if _PYSIDE6 else Qt.NoFocus
        if (w is not None and w is not self and self.isAncestorOf(w)
                and w.focusPolicy() != nofocus):
            QTimer.singleShot(0, w.setFocus)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('SoulAssetBrowserPanel')
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground if _PYSIDE6 else Qt.WA_StyledBackground, True)
        # Houdini pins this shell's own QPalette at embed time, which can go stale vs QApplication's (e.g. Color Theme switched after embed) — unstyled native children inherit from THIS widget, not the app, so re-sync it.
        app = QApplication.instance()
        if app is not None:
            self.setPalette(app.palette())
        self.setWindowTitle('SoulAssetLib')
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self._content = None
        try:
            import hou
            hou.session.soul_asset_browser_panel = self
        except ImportError:
            pass
        self._do_reload()

    def save_asset(self, node=None):
        """Public entry point for the Houdini OPmenu 'Save Asset [Soul]' item."""
        if self._content is not None:
            self._content._on_save_asset(node=node)

    def update_asset(self, node=None):
        """Public entry point for the Houdini OPmenu 'Update Asset [Soul]' item."""
        if self._content is not None:
            self._content._on_update_asset(node=node)

    def save_network(self, node=None):
        """Backwards compatibility alias for save_asset."""
        self.save_asset(node=node)

    def save_preset(self, node=None):
        """Public entry point for the Houdini OPmenu 'Save Preset [Soul]' item."""
        if self._content is not None:
            self._content.save_preset(node=node)

    def save_material(self, node=None):
        """Backwards compatibility alias for save_network."""
        self.save_network(node=node)

    def save_material_preset(self, node=None):
        """Backwards compatibility alias for save_preset."""
        self.save_preset(node=node)

    def purge_asset_cache(self, entry, cache_root=None, delete_bakes=True):
        """Purge all cached thumbnail and preview files for *entry*."""
        cr = cache_root or (self._content._cache_root() if self._content is not None else None)
        _BrowserContent._purge_asset_cache(entry, cr, delete_bakes=delete_bakes)

    def _do_reload(self):
        """Swap in a fresh _BrowserContent. Called by the dev reload shelf tool."""
        import importlib, sys

        # Reload all soul_asset_browser submodules in dependency order so code
        # changes to any file take effect without restarting Houdini.
        _reload_order = [
            # theme first — it's a leaf dependency and modules read NEW tokens at import time
            'soul_asset_browser.theme',
            'soul_asset_browser.machine_config',
            # form/label helpers next: every panel module from-imports them
            'soul_asset_browser.ui_widgets',
            'soul_asset_browser.ui_helpers',
            'soul_asset_browser.ase_parser',
            'soul_asset_browser.libraries.base',
            'soul_asset_browser.libraries.obj_mtl',
            'soul_asset_browser.libraries.user',
            'soul_asset_browser.libraries.gsg',
            'soul_asset_browser.libraries.quixel',
            'soul_asset_browser.libraries.fab',
            # readers before the package __init__ (REGISTRY) and generic — else a
            # dev reload runs stale scan code
            'soul_asset_browser.libraries.readers.gsg',
            'soul_asset_browser.libraries.readers.quixel',
            'soul_asset_browser.libraries.readers.fab',
            'soul_asset_browser.libraries.readers.kb3d',
            'soul_asset_browser.libraries.readers.kb3d_cargo',
            'soul_asset_browser.libraries.readers.kb3d_cargo_houdini',
            'soul_asset_browser.libraries.readers.kb3d_cargo_bridge',
            'soul_asset_browser.libraries.readers',
            'soul_asset_browser.libraries.generic',
            # ogl_utils/hou_context before the renderers and usd_baker — those
            # from-import them, so reloading only the consumer rebinds to stale
            'soul_asset_browser.ogl_utils',
            'soul_asset_browser.hou_context',
            'soul_asset_browser.renderers.base',
            'soul_asset_browser.renderers.karma',
            'soul_asset_browser.about',
            # stamp before scan_cache — its from-import freezes the canary rev
            'soul_asset_browser.detection_stamp',
            'soul_asset_browser.scan_cache',
            'soul_asset_browser.hdri_preview',
            'soul_asset_browser.geo_preview',
            'soul_asset_browser.mat_preview',
            'soul_asset_browser.texture_preview',
            'soul_asset_browser.mat_preview_hda',
            'soul_asset_browser.thumbnail_cache',
            'soul_asset_browser.node_serializer',
            'soul_asset_browser.usd_baker',
            'soul_asset_browser.asset_loader',
            'soul_asset_browser.renderer_icons',
            'soul_asset_browser.asset_tree',
            'soul_asset_browser.asset_grid',
            'soul_asset_browser.sbsar_editor',
            'soul_asset_browser.preview_panel',
            'soul_asset_browser.project_collections',
            'soul_asset_browser.project_collections_ui',
            # Reload main_panel last so all from-imports resolve to fresh classes
            'soul_asset_browser.main_panel',
        ]
        for mod_name in (_reload_order if self._content is not None else ()):
            if mod_name in sys.modules:
                importlib.reload(sys.modules[mod_name])

        # Re-point module-level theme singleton
        import soul_asset_browser.main_panel as _self_mod
        import soul_asset_browser.theme as _theme_mod
        _self_mod.theme = _theme_mod.theme

        old_sizes = None
        if self._content is not None:
            try:
                old_sizes = self._content._splitter.sizes()
            except Exception:
                old_sizes = None
            if hasattr(self._content, 'cleanup_workers'):
                self._content.cleanup_workers()
            self.layout().removeWidget(self._content)
            self._content.setParent(None)
            self._content.deleteLater()
        self._content = _BrowserContent(self)
        self.layout().addWidget(self._content)
        # The fresh splitter is laid out at a transient near-zero size during the
        # swap, compressing the side panes (growth then goes only to the grid's
        # stretch pane) — re-apply the prior sizes after the pending resize.
        # Only carry over a HEALTHY prior layout — restoring a degenerate
        # snapshot (e.g. [250, 86, 276] captured while squeezed) would re-pin the
        # compression. A discarded snapshot falls through to the fresh content's
        # own first-show fit + re-arm.
        _c = self._content
        if old_sizes and _c._sizes_are_healthy(old_sizes):
            def _restore(c=_c, s=old_sizes):
                # A superseding reload already deleteLater()'d c — setSizes would hit a dead C++ object.
                if self._content is not c:
                    return
                try:
                    c._splitter.setSizes(s)
                    c._splitter_fit_provisional = False
                except Exception:
                    pass
            QTimer.singleShot(0, _restore)

        # Belt: the starvation usually lands AFTER this tick (host bookkeeping
        # races the swap), which resizeEvent catches; this covers a swap that
        # happens while already starved.
        QTimer.singleShot(0, self._unstarve)
        # No extra _load_libraries here — __init__ already loads (cache-friendly); the old forced duplicate cost a ~4 s full rescan on every startup and code reload

    def cleanup_workers(self):
        """Public entry point for Houdini's onDestroyInterface() hook (see the
        .pypanel script) — join worker QThreads before Houdini tears down the
        Qt widget hierarchy synchronously, which bypasses the DeferredDelete
        path below entirely."""
        if self._content is not None:
            self._content.cleanup_workers()

    def event(self, ev):
        # Pane close / app quit destroys this widget via DeferredDelete — join worker QThreads first or Qt aborts ("QThread: Destroyed while thread is still running")
        if ev.type() == QEvent.DeferredDelete and self._content is not None:
            with contextlib.suppress(Exception):
                self._content.cleanup_workers()
        _EVT_SHORTCUT_OVERRIDE = QEvent.Type.ShortcutOverride if _PYSIDE6 else QEvent.ShortcutOverride
        if ev.type() == _EVT_SHORTCUT_OVERRIDE and self._content is not None:
            del_keys = (_K.Key_Delete, _K.Key_Backspace)
            if ev.key() in del_keys or ev.key() in _GRID_NAV_KEYS:
                focus = QApplication.focusWidget()
                if focus is not None and not (focus is self or self.isAncestorOf(focus)):
                    return super().event(ev)
                is_text = isinstance(focus, (QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox))
                if not is_text:
                    ev.accept()
                    return True
        return super().event(ev)


class _CollapseHandle(QSplitterHandle):
    """Splitter handle showing a small chevron that collapses the adjacent panel."""

    _ARROW_PX = 8  # glyph pixel size — keeps it subtle, not button-sized

    def __init__(self, orientation, parent, on_click, left_panel: bool = False, panel_index: int = None):
        super().__init__(orientation, parent)
        self._on_click = on_click
        self._panel_index = panel_index if panel_index is not None else (0 if left_panel else 2)
        self._left_panel = self._panel_index == 0
        self._press_pos = None
        self._press_sizes = None

    def _arrow(self) -> str:
        sizes = self.splitter().sizes()
        if self._left_panel:
            return '▶' if sizes[0] == 0 else '◀'
        return '◀' if sizes[self._panel_index] == 0 else '▶'

    def paintEvent(self, event):
        painter = QPainter(self)
        if self.underMouse():
            painter.fillRect(self.rect(), _theme_qcolor(theme.collapse_handle_hover))
        f = QFont(painter.font())
        f.setPixelSize(self._ARROW_PX)
        painter.setFont(f)
        fm = painter.fontMetrics()
        arrow = self._arrow()
        x = (self.width()  - fm.horizontalAdvance(arrow)) // 2
        y = (self.height() - fm.height()) // 2 + fm.ascent()
        painter.setPen(QColor(theme.text_muted))
        painter.drawText(x, y, arrow)

    def enterEvent(self, event):
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        btn = Qt.MouseButton.LeftButton if _PYSIDE6 else Qt.LeftButton
        if event.button() == btn:
            self._press_pos = event.pos()
            self._press_sizes = list(self.splitter().sizes())
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        btn = Qt.MouseButton.LeftButton if _PYSIDE6 else Qt.LeftButton
        if event.button() == btn and self._press_pos is not None:
            sizes_unchanged = self._press_sizes == list(self.splitter().sizes())
            if sizes_unchanged and (event.pos() - self._press_pos).manhattanLength() < 4:
                self._on_click()
        self._press_pos = None
        self._press_sizes = None
        super().mouseReleaseEvent(event)


class _PanelSplitter(QSplitter):
    """QSplitter with collapse-chevron handles for the nav and preview panels."""

    def __init__(self, orientation, toggle_nav, toggle_preview):
        super().__init__(orientation)
        self._toggle_nav = toggle_nav
        self._toggle_preview = toggle_preview

    def createHandle(self) -> QSplitterHandle:
        # count() reflects widgets already in the splitter when this is called.
        # handle(1) = nav|grid  → count==1 when grid is added
        # handle(2) = grid|preview → count==2 when preview is added
        n = self.count()
        if n == 1:
            return _CollapseHandle(self.orientation(), self,
                                   self._toggle_nav, left_panel=True)
        if n == 2:
            return _CollapseHandle(self.orientation(), self,
                                   self._toggle_preview, left_panel=False)
        return super().createHandle()


class _RightPanelSplitter(QSplitter):
    def __init__(self, orientation, toggle_right):
        super().__init__(orientation)
        self._toggle_right = toggle_right

    def createHandle(self) -> QSplitterHandle:
        if self.count() == 1:
            return _CollapseHandle(self.orientation(), self,
                                   self._toggle_right, panel_index=1)
        return super().createHandle()


def _merge_provider_entries(all_entries, provider, new_entries) -> list:
    # in place, not appended: appending would push the reloaded lib to the bottom of the nav tree
    merged = []
    inserted = False
    for e in all_entries:
        if e.library is not provider:
            merged.append(e)
        elif not inserted:
            merged.extend(new_entries)
            inserted = True
    if not inserted:
        merged.extend(new_entries)
    return merged


def _unregister_drop_consumer(consumer):
    """Module-level (not a method) so a QObject.destroyed callback can call it without
    touching the dying widget — see _BrowserContent.__init__."""
    try:
        import soul_dragdrop
        soul_dragdrop.service().unregister(consumer)
    except Exception:
        pass


from .project_collections_ui import ProjectCollectionsMixin
from .tagging_ui import TaggingMixin
from .library_watch import LibraryWatchMixin


class _BrowserContent(LibraryWatchMixin, TaggingMixin, ProjectCollectionsMixin, QWidget):
    """All browser UI and logic. Replaced entirely on each hot-reload."""

    _sbsar_bake_done = Signal(str, object, str)

    def minimumSizeHint(self):
        return QSize(0, 0)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._all_entries: List[AssetEntry] = []
        self._workers_stopped = False
        self._session_digests = {}
        self._session_restored = False
        self._pending_startup_path = None
        self._lib_scan_done = False
        self._scan_notice_yielded = False
        self._pending_scan_publication = None
        self._scan_publish_timer = QTimer(self)
        self._scan_publish_timer.setSingleShot(True)
        self._scan_publish_timer.setInterval(100)
        self._scan_publish_timer.timeout.connect(self._retry_scan_publication)
        self._session_display_worker = None
        self._session_display_jobs = {}
        self._session_display_queue = []
        self._session_display_providers = {}
        self._session_display_timer = QTimer(self)
        self._session_display_timer.setSingleShot(True)
        self._session_display_timer.timeout.connect(self._start_session_display)
        self._session_folder_worker = None
        self._pending_folder_publication = None
        self._session_folder_override = None
        self._folder_view_path = ''
        self._folder_view_serial = 0
        self._cap_locked_count = 0
        self._tag_counts_cache = None
        self._all_entries_flat: List[AssetEntry] = []
        self._provider_index: list = []  # [(normcase-normpath root, provider)] longest-root-first
        self._nav_entries: List[AssetEntry] = []
        self._flat_mode: bool = False
        self._browse_mode: bool = True  # Explorer-style drill-down (folder tiles + immediate-level assets only)
        self._browse_path: str = ''      # overrides nav-tree path when drilling into read-only libs (GSG/Quixel)
        from .favorites import load_favorites
        self._favorites: set = load_favorites(_FAVORITES_FILE)  # {(library_name, normcase'd folder, name)}
        self._folder_asset_count: dict = {}  # normcase'd folder → recursive asset count, populated in _on_scan_finished
        self._filters: FilterState = FilterState()
        self._theme_restyle_steps: list = []  # (name, callback) restyle steps replayed on every theme switch; widgets self-register at construction
        self._favorites_under_here: bool = False
        self._filter_all_libs: bool = False  # scope modifier: filter/search across all libraries instead of just the current one
        self._in_grid_mode: bool = True
        self._nav_visible: bool     = True
        self._preview_visible: bool = True
        self._nav_saved_size: int     = theme.nav_pane_default_w
        self._preview_saved_size: int = theme.preview_pane_default_w
        self._cache_worker       = None
        self._auto_cache_worker  = None   # background thumbnail scaler for the current view
        self._auto_cache_entries = None
        self._auto_cache_done    = 0
        self._scan_worker        = None
        self._scan_cancelled     = False   # user hit Cancel; keeps the empty grid honest until the next scan
        self._orphaned_workers   = []
        self._last_skipped_libs  = set()
        self._prescan_skipped    = []
        self._geo_thumb_worker   = None
        self._geo_thumb_progress = None
        self._geo_thumb_source_to_entry = {}
        self._pending_thumb_after_geo = None
        self._pending_thumb_after_hdri = None
        self._hdri_thumb_worker  = None
        self._hdri_thumb_progress = None
        self._hdri_thumb_source_to_entry = {}
        self._texture_thumb_worker = None
        self._texture_thumb_progress = None
        self._texture_thumb_source_to_entry = {}
        self._saved_scan_path    = ''
        self._pending_auto_thumb_libs = set()  # library names to auto-render after next scan
        self._pending_auto_thumb_files = set()  # specific source paths to auto-render after next scan
        self._pending_scoped_reloads = set()  # library NAMES queued while a scan is in flight; drained at _on_scan_finished tail
        self._pending_scoped_select = ''      # folder to select once a scoped reload surfaces it (_select_folder_after_reload)
        self._overwrite_ok_session = set()  # save-asset target paths the user cleared to overwrite this session

        self._loader = AssetLoader()
        self._loader.register_renderer(KarmaBuilder())

        # Resolve the per-machine base roots ($SOULASSETLIB_ASSETS[_REMOTE]) into the
        # env BEFORE the config is read/scanned, so template-relative library
        # paths expand. Env wins over machine.json.
        self._first_run = False
        machine_config.apply_env(machine_config.load())
        self._disabled_libs = set(machine_config.disabled_names())
        self._refresh_skipped_dirs()
        self._any_cloud_backed = False
        self._prefetch_enabled = machine_config.prefetch_on_select()
        self._prefetch_timer = QTimer(self)
        self._prefetch_timer.setSingleShot(True)
        self._prefetch_timer.timeout.connect(self._fire_prefetch)
        self._prefetch_worker = None
        self._prefetch_pending = None
        self._pull_queue = []
        self._pull_worker = None
        self._pull_current = None

        self._init_preferences(self._load_user_libs_config())
        from .hou_context import supports_scatter_instances
        self._scatter_instances_available = supports_scatter_instances()
        debug_log.set_enabled(self._debug_logging)
        if debug_log.enabled():
            self._print_diagnostic_header()
        self._active_hip_local_root = None
        if self._thumbnail_cache_path:
            machine_config.set_option(_CACHE_ENV, self._thumbnail_cache_path)
        self._loader.configure(self._prefs_dict())
        from .renderers.base import set_tex_name_from_file
        set_tex_name_from_file(self._tex_name_from_file)
        app = QApplication.instance()
        if app is not None and hasattr(app, 'paletteChanged'):
            with contextlib.suppress(Exception):
                app.paletteChanged.connect(self._on_app_palette_changed)
        try:
            from hutil.qt.pluto import themes as _pluto_themes
            _mgr = _pluto_themes.globalThemeManager()
            if hasattr(_mgr, 'appThemeChanged'):
                _mgr.appThemeChanged.connect(self._on_app_palette_changed)
        except Exception:
            pass
        self._theme_qss_path = None
        self._load_theme_only(self._theme_name)
        self._build_ui()
        self._apply_theme(self._theme_name)
        self._last_native_fingerprint = getattr(theme, '_last_native_fingerprint', None)
        self._default_renderer = 'Karma'
        self._preview.set_renderer('Karma')
        self._grid.set_relativize_fn(self._loader._relativize)
        self._clean_preview_hdas()
        self._load_libraries()

        self._hip_event_cb = None
        try:
            import hou
            # sweep a stale callback leaked by a failed teardown — hou's strong ref would keep the dead content alive
            for cb in hou.hipFile.eventCallbacks():
                if (getattr(cb, '__qualname__', '').endswith('._on_hip_file_event')
                        and getattr(cb, '__module__', '') == __name__):
                    hou.hipFile.removeEventCallback(cb)
            self._hip_event_cb = self._on_hip_file_event
            hou.hipFile.addEventCallback(self._hip_event_cb)
        except Exception:
            pass

        # Panel-scoped undo for move / rename / create-folder. Lives on the
        # widget so hot-reload disposes it cleanly.
        self._undo_stack = QUndoStack(self)
        self._undo_stack.setUndoLimit(30)
        self._nav_history = []
        self._nav_hist_idx = -1
        self._nav_hist_suppress = False
        self._substance_watcher = None
        self._sbsar_editor = None
        self._pending_substance_thumb_paths = set()

        app = QApplication.instance()
        if app is not None:
            # Belt-and-braces with the DeferredDelete intercepts: quit must never destroy a parented worker QThread while it runs
            app.aboutToQuit.connect(self.cleanup_workers)

        # Built here but registered only in showEvent — a content widget constructed while
        # the panel is hidden never gets a hideEvent, so registering here could never be
        # undone and kept eating external drops app-wide (live leak, 2026-08-28).
        # Internal browser drags stay on the DropInterceptor; this only handles external
        # (non-SoulAssetLib) uri-list drops.
        self._ext_drop_consumer = None
        try:
            from .dnd_consumer import DropConsumer
            self._ext_drop_consumer = DropConsumer(
                self._on_external_drop, self._on_unrecognized_drop)
        except Exception:
            self._ext_drop_consumer = None
        if self._ext_drop_consumer is not None:
            # soul_dragdrop's service is a persistent singleton with no liveness check on
            # claim(), so one registration surviving past its widget's death silently
            # eats every future external drop app-wide until Houdini restarts (a
            # floating panel closed via the OS titlebar can skip onDestroyInterface —
            # found live 2026-08-27). destroyed fires on any teardown path; the lambda
            # can't reference self, whose C++ object is already gone by then.
            consumer = self._ext_drop_consumer
            self.destroyed.connect(lambda *_a, c=consumer: _unregister_drop_consumer(c))

        del_seq = QKeySequence(_K.Key_Delete)
        self._del_shortcut = QShortcut(del_seq, self)
        self._del_shortcut.setContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut if _PYSIDE6 else Qt.WidgetWithChildrenShortcut
        )
        self._del_shortcut.activated.connect(self._on_delete_shortcut_activated)

    def _on_delete_shortcut_activated(self):
        if self._tabs.currentIndex() != 0:
            return
        focus = QApplication.focusWidget()
        if focus is None or not (focus is self or self.isAncestorOf(focus)):
            return
        if isinstance(focus, (QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox)):
            return
        self._grid.delete_selected_entries()

    def event(self, ev):
        if ev.type() == QEvent.DeferredDelete:
            with contextlib.suppress(Exception):
                self.cleanup_workers()
        _EVT_SHORTCUT_OVERRIDE = QEvent.Type.ShortcutOverride if _PYSIDE6 else QEvent.ShortcutOverride
        if ev.type() == _EVT_SHORTCUT_OVERRIDE:
            del_keys = (_K.Key_Delete, _K.Key_Backspace)
            if ev.key() in del_keys or ev.key() in _GRID_NAV_KEYS:
                focus = QApplication.focusWidget()
                if focus is not None and not (focus is self or self.isAncestorOf(focus)):
                    return super().event(ev)
                is_text = isinstance(focus, (QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox))
                if not is_text:
                    ev.accept()
                    return True
        return super().event(ev)

    def _apply_panel_on_top(self):
        win = self.window()
        try:
            import hou
            if win is hou.qt.mainWindow().window():
                return  # docked — never touch the main window's level
        except Exception:
            return
        on_top = bool(machine_config.load().get('panel_on_top', _panel_on_top_default()))
        _set_window_on_top(win, on_top)

    def showEvent(self, event):
        super().showEvent(event)
        self._register_drop_consumer()
        # Re-applied every show: float/dock transitions swap self.window().
        self._apply_panel_on_top()
        if not getattr(self, '_initial_layout_done', False):
            self._initial_layout_done = True
            QTimer.singleShot(0, self._apply_initial_splitter_sizes)
            if self._first_run or machine_config._env_truthy('SOULASSETLIB_FORCE_FIRST_RUN'):
                QTimer.singleShot(0, self._show_welcome)
            elif self._should_prompt_ondemand():
                QTimer.singleShot(0, self._prompt_ondemand_optin)
        elif getattr(self, '_splitter_fit_provisional', False):
            # Reopened still compressed; the provisional gate (cleared by a manual drag) keeps this off a user-set layout.
            QTimer.singleShot(0, self._maybe_rearm_splitter_fit)

    def hideEvent(self, event):
        # Houdini caches a closed panel's widget (no DeferredDelete fires), so drive external-drop claiming off visibility instead.
        self._unregister_drop_consumer()
        import hou
        # the pack picker parents to the main window, not this panel, so it outlives a closed browser unless closed here
        picker = getattr(hou.session, '_soulassetlib_pack_picker', None)
        if picker is not None:
            try:
                picker.close()
            except RuntimeError:
                pass
        super().hideEvent(event)

    def changeEvent(self, event):
        # H22 theme edits (Edit > Color Theme) apply live to the app palette;
        # re-derive the palette-tracking tokens and restyle after the burst of
        # PaletteChange / StyleChange events settles.
        ev_type = event.type()
        if (ev_type in (QEvent.PaletteChange, QEvent.ApplicationPaletteChange, QEvent.StyleChange)
                and not getattr(self, '_palette_refresh_pending', False)):
            self._palette_refresh_pending = True
            QTimer.singleShot(100, self._on_app_palette_changed)
        super().changeEvent(event)

    def _on_app_palette_changed(self, *args):
        # Keep the pending flag up through the apply — setStyleSheet with a
        # skin qss recomputes widget palettes, and the resulting PaletteChange
        # events would otherwise re-arm the refresh in a perpetual loop.
        try:
            from .theme import theme, _derive_native_tokens
            _derive_native_tokens(theme)
            fp = getattr(theme, '_last_native_fingerprint', None)
            if fp != getattr(self, '_last_native_fingerprint', None):
                self._last_native_fingerprint = fp
                self._apply_theme(getattr(self, '_theme_name', 'default'))
        except Exception:
            debug_log.exc('theme_palette_refresh', always=True)
        finally:
            self._palette_refresh_pending = False

    def _on_preview_tags_mutated(self, entry, tags, remove):
        if not tags or entry is None:
            return
        if not hasattr(self, '_tag_store') or self._tag_store is None:
            return
        selected = [e for e in self._grid.selected_entries() if e.asset_type != 'folder']
        targets = selected if (entry in selected and len(selected) > 1) else [entry]
        from .project_collections import asset_key
        keys = [asset_key(e) for e in targets]
        self._tag_store.edit(keys, tags, remove=remove)
        self._tags_refresh()
        if self._preview._current_entry is not None:
            self._preview._refresh_tag_pills(self._preview._current_entry)

    def _register_drop_consumer(self):
        c = getattr(self, '_ext_drop_consumer', None)
        if c is None:
            return
        try:
            import soul_dragdrop
            soul_dragdrop.service().register(c)
        except Exception:
            pass

    def _unregister_drop_consumer(self):
        c = getattr(self, '_ext_drop_consumer', None)
        if c is None:
            return
        try:
            import soul_dragdrop
            soul_dragdrop.service().unregister(c)
        except Exception:
            pass

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._squeeze_toolbar()
        self._maybe_rearm_splitter_fit()

    def _maybe_rearm_splitter_fit(self):
        # The first-show fit is one-shot, but if that first layout happened at a
        # transient sub-budget width the side panes stay compressed forever (all
        # growth flows to the grid's stretch pane). While the fit is still
        # provisional, keep the panes proportional as the panel grows, then snap
        # to the authored defaults the first time it crosses the budget and stop.
        # Panel-resize only — a manual splitter drag doesn't resize self, so a
        # user-set position is preserved.
        if not getattr(self, '_splitter_fit_provisional', False):
            return
        w = self.width()
        if w <= 0:
            return
        if w >= self._splitter_design_w():
            nav_w = theme.nav_pane_default_w
            prev_w = theme.preview_pane_default_w
            grid_w = max(180, w - nav_w - prev_w - 2 * theme.splitter_handle_w)
            self._splitter.setSizes([nav_w, grid_w, prev_w])
            self._splitter_fit_provisional = False
            self._squeeze_toolbar()
        else:
            self._apply_initial_splitter_sizes_impl()

    def _sizes_are_healthy(self, sizes) -> bool:
        # A full-budget layout with no pane below its floor — safe to carry
        # across a reload without re-pinning a squeezed [nav, grid, preview].
        if not sizes or len(sizes) != 3:
            return False
        nav_w, grid_w, prev_w = sizes
        # sizes() are pane widths without the two handle widths design_w counts.
        pane_budget = self._splitter_design_w() - 2 * theme.splitter_handle_w
        return (sum(sizes) >= pane_budget
                and nav_w >= 100 and grid_w >= 180
                and prev_w >= theme.preview_pane_min_w)

    def _squeeze_toolbar(self):
        """Yield order under horizontal pressure, so nothing ever overlaps:
        the collections field holds flush at the nav-tree width and only starts
        shrinking once the asset-search has already reached its own (placeholder-
        readable) minimum; below that the field collapses toward a square (its ▾
        plus a little body) and, only when even that won't fit, the lower-priority
        controls hide one at a time (size slider, Maps, view, Browse, favourites,
        Filter). Search, renderer and reload always stay. The hand-off point is
        read from the live layout's minimum width, so the field never shrinks a
        moment too early and the order stays monotonic (no sawtooth)."""
        if not hasattr(self, '_btn_reload') or getattr(self, '_squeezing', False):
            return
        self._squeezing = True
        try:
            avail = self.width() - theme.gap_sm * 2 - 12
            if avail <= 0:
                return
            gap = theme.toolbar_group_gap
            cf = getattr(self, '_collection_field', None)
            if cf is None:
                return
            # Collapsed size = the embedded ▾ on a flat field (viewport empties at
            # this width, so no stub text-well shows beside the arrow). This is the
            # floor before the field disappears.
            arrow_only = cf._arrow_reserve() + 2 * cf.frameWidth()
            # Readability floor: enough to show the placeholder comfortably (text +
            # arrow + breathing), derived from the live font so it scales — a high-DPI
            # nav pane is barely placeholder-width, so flush-with-nav alone leaves it
            # cramped. Readability wins over strict flush.
            _fm = cf.fontMetrics()
            field_readable = (_fm.horizontalAdvance(cf.placeholderText()) + cf._arrow_reserve()
                              + 2 * cf.frameWidth() + 3 * theme.gap_sm + _fm.height())
            # Flush with the nav tree when the nav is wider than that floor; the nav
            # pane width comes from the live splitter (fallback to the saved width
            # before it is first sized / while the nav pane is shut).
            # Flush + placeholder-readable, enforced declaratively: give the nav
            # pane a minimum width of the readable size so QSplitter keeps the nav
            # (and the flush field that tracks it) at least that wide and clamps a
            # drag-narrow itself — no imperative resize in the layout path. A no-op
            # on macOS 1x, where the readable size is below the nav default. Only
            # while the nav is open (a 0 min lets _toggle_nav collapse it); when the
            # minimum changes the field re-flushes once the splitter has settled.
            nav_sizes = self._splitter.sizes() if hasattr(self, '_splitter') else []
            nav_cur = nav_sizes[0] if nav_sizes else 0
            if hasattr(self, '_nav_tree'):
                want_min = int(field_readable) if nav_cur > 0 else 0
                if self._nav_tree.minimumWidth() != want_min:
                    self._nav_tree.setMinimumWidth(want_min)
                    if nav_cur > 0:
                        QTimer.singleShot(0, self._squeeze_toolbar)
            nav_w = nav_cur or self._nav_saved_size
            field_target = max(arrow_only, nav_w)

            def _w(widget):
                # Clamp to maximumWidth so capped controls (slider, fixed icon
                # buttons) aren't over-counted by an inflated sizeHint.
                return min(widget.maximumWidth(),
                           max(widget.minimumWidth(), widget.sizeHint().width()))

            right_fixed = _w(self._btn_reload) + (_w(self._btn_save_asset) if hasattr(self, '_btn_save_asset') else 0) + self._search.minimumWidth()
            optional = [self._size_slider, self._btn_flat, self._btn_view,
                        self._btn_browse, self._btn_favorites, self._btn_filter]

            def _others(kept):
                # Everything to the field's right, at minimum, plus the group gaps.
                return right_fixed + sum(_w(x) for x in kept) + gap * (3 + len(kept))

            # Drop the lowest-priority controls one at a time until the field can
            # sit flush at the full nav-tree width; only at the extreme (all gone)
            # does the field itself give, collapsing toward its square.
            kept = list(optional)
            while kept and field_target + _others(kept) > avail:
                kept.pop(0)
            for x in optional:
                x.setVisible(x in kept)

            # Shrink gradually as search-assets grows: flush at the nav-tree width
            # when it fits, then down toward the ▾-only square. The field itself
            # suppresses its text-well while narrow (see _CollectionSearchEdit
            # .resizeEvent) so the shrink never shows an awkward stub well.
            room = avail - _others(kept)
            field_w = min(field_target, room) if room >= arrow_only else 0
            cf.setVisible(field_w > 0)
            if field_w > 0 and field_w != cf.width():
                cf.setFixedWidth(field_w)
        finally:
            self._squeezing = False

    def _apply_initial_splitter_sizes(self):
        try:
            self._apply_initial_splitter_sizes_impl()
        except Exception:
            debug_log.exc('splitter_sizes', always=True)

    @staticmethod
    def _houdini_ui_scale() -> float:
        # scaledSize(100)/100 is the effective UI scale; globalScaleFactor()
        # reports 1.5 on macOS where logical pixels are NOT inflated (Qt DPR
        # handles Retina), so it must never drive geometry.
        try:
            import hou
            return max(1.0, hou.ui.scaledSize(100) / 100.0)
        except Exception:
            return 1.0

    @staticmethod
    def _splitter_design_w() -> int:
        # The pane defaults were authored on Windows at 150% UI scale, so the
        # budget is already in that platform's logical units — no rescaling.
        return (theme.nav_pane_default_w + theme.grid_pane_default_w +
                theme.preview_pane_default_w + 2 * theme.splitter_handle_w)

    def _apply_initial_splitter_sizes_impl(self):
        w = self.width()
        if w <= 0:
            # Degenerate first layout — arm the re-fit for when a real width arrives.
            self._splitter_fit_provisional = True
            return

        design_w = self._splitter_design_w()
        if w >= design_w:
            self._splitter_fit_provisional = False
            return

        # Below budget: a transient small show would otherwise stay compressed,
        # so mark the fit provisional for _maybe_rearm_splitter_fit to revisit.
        scale = max(0.45, w / design_w)
        nav_w  = max(100, int(theme.nav_pane_default_w  * scale))
        prev_w = max(theme.preview_pane_min_w, int(theme.preview_pane_default_w * scale))
        grid_w = max(180, w - nav_w - prev_w - 2 * theme.splitter_handle_w)

        self._splitter.setSizes([nav_w, grid_w, prev_w])
        self._splitter_fit_provisional = True
        self._squeeze_toolbar()

    def keyPressEvent(self, event):
        """Panel-scoped Ctrl+Z / Ctrl+Y / Ctrl+Shift+Z / Ctrl+A (grid select-all).

        Children (e.g. the search bar's QLineEdit) receive the key first;
        this only fires when they ignore() it. That's what keeps the search
        bar's native text-undo working — and Houdini's scene-undo fires
        only when focus is in the viewport, never inside this panel.
        """
        if event.key() == _KEY_ESC and (self._pull_worker is not None
                                        or self._pull_queue):
            self._cancel_pull_queue()
            event.accept()
            return
        if event.modifiers() & (Qt.KeyboardModifier.ControlModifier if _PYSIDE6 else Qt.ControlModifier):
            key = event.key()
            shift = bool(event.modifiers() & (
                Qt.KeyboardModifier.ShiftModifier if _PYSIDE6 else Qt.ShiftModifier))
            if key == Qt.Key.Key_Z and not shift:
                if self._undo_stack.canUndo():
                    self._undo_stack.undo()
                event.accept()
                return
            if key == Qt.Key.Key_Y or (key == Qt.Key.Key_Z and shift):
                if self._undo_stack.canRedo():
                    self._undo_stack.redo()
                event.accept()
                return
            if key == Qt.Key.Key_A and not shift:
                self._grid.select_all()
                event.accept()
                return
        # Houdini parks Qt focus on the pane shell after a tile click, so the grid never sees keys natively; relay unless another child control owns focus.
        # Only when the grid's own (Browse) tab is showing — otherwise Return on the
        # Preferences/Libraries tab reaches the grid and imports an asset (the grid is
        # hidden there and never legitimately owns these keys).
        focus = QApplication.focusWidget()
        is_text_input = isinstance(focus, (QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox))
        grid_has_focus = (
            focus is None
            or focus is self
            or not self.isAncestorOf(focus)
            or self._grid.isAncestorOf(focus)
            or focus is self._grid._list
            or (hasattr(self._grid, '_list') and hasattr(self._grid._list, 'viewport') and focus is self._grid._list.viewport())
        )
        grid_owns_focus = grid_has_focus and not is_text_input
        browse_active = self._tabs.currentIndex() == 0
        if event.key() in _GRID_NAV_KEYS and grid_owns_focus and browse_active:
            if event.key() == _K.Key_Backspace:
                self._browse_up()
                event.accept()
                return
            if event.key() == _K.Key_Delete:
                self._grid.delete_selected_entries()
                event.accept()
                return
            self._grid._list.keyPressEvent(event)
            if event.isAccepted():
                return
        super().keyPressEvent(event)

    def _browse_up(self):
        folder = self._browse_path or self._nav_tree.selected_folder_path()
        if not folder or self._is_lib_root(folder):
            return
        parent = os.path.dirname(folder)
        if self._provider_for_path(parent) is self._provider_for_path(folder) is not None:
            self._on_folder_navigate_requested(parent)

    def _orphan_worker(self, worker):
        """Park a cancelled worker until joined — destroying a running QThread aborts Houdini."""
        self._orphaned_workers = [w for w in self._orphaned_workers if w.isRunning()] + [worker]

    def cleanup_workers(self):
        """Cancel and join background threads before this widget is destroyed.

        Qt's QThread destructor blocks until the thread finishes, so without
        this call a hot-reload would hang for the full duration of any
        in-progress scan or cache operation.
        """
        self._workers_stopped = True
        polyhaven_dialog = getattr(self, '_polyhaven_dialog', None)
        if polyhaven_dialog is not None:
            polyhaven_dialog.shutdown()
        substance_watcher = getattr(self, '_substance_watcher', None)
        if substance_watcher is not None:
            substance_watcher.shutdown()
            self._substance_watcher = None
        sbsar_editor = getattr(self, '_sbsar_editor', None)
        if sbsar_editor is not None:
            try:
                sbsar_editor.shutdown()
                sbsar_editor.close()
            except Exception:
                pass
            self._sbsar_editor = None
        self._view_revision = getattr(self, '_view_revision', 0) + 1
        self._grid.cancel_thumbnail_updates()
        self._scan_publish_timer.stop()
        self._pending_scan_publication = None
        self._cancel_session_display()
        self._unregister_drop_consumer()
        self._ext_drop_consumer = None
        cb = getattr(self, '_hip_event_cb', None)
        if cb is not None:
            self._hip_event_cb = None
            try:
                import hou
                hou.hipFile.removeEventCallback(cb)
            except Exception:
                pass
        if getattr(self, '_search_debounce', None) is not None:
            self._search_debounce.stop()
        self._cancel_measure_worker()
        self._cancel_prefetch(wait=True)
        self._cancel_pull_queue(wait=True)
        for w in self._orphaned_workers:
            w.wait()
        self._orphaned_workers = []
        if self._scan_worker is not None:
            self._scan_worker.finished.disconnect()
            _safe_disconnect(self._scan_worker.progress)   # a queued progress emit would land on a torn-down widget
            _safe_disconnect(self._scan_worker.sub_progress)
            self._scan_worker.cancel()
            self._scan_worker.wait()
            self._scan_worker = None
        if self._cache_worker is not None:
            _safe_disconnect(self._cache_worker.progress)   # a queued progress emit would land on a torn-down widget
            _safe_disconnect(self._cache_worker.finished)
            self._cache_worker.cancel()
            self._cache_worker.wait()
            self._cache_worker = None
        if self._auto_cache_worker is not None:
            _safe_disconnect(self._auto_cache_worker.progress)
            _safe_disconnect(self._auto_cache_worker.finished)
            self._auto_cache_worker.cancel()
            self._auto_cache_worker.wait()
            self._auto_cache_worker = None
        if self._geo_thumb_worker is not None:
            self._geo_thumb_worker.finished.disconnect()
            _safe_disconnect(self._geo_thumb_worker.progress)
            self._geo_thumb_worker.cancel()
            self._geo_thumb_worker.wait()
        self._geo_thumb_worker = None
        self._geo_thumb_source_to_entry = {}
        self._pending_thumb_after_geo = None
        if self._geo_thumb_progress is not None:
            self._geo_thumb_progress.close()
            self._geo_thumb_progress = None
        if self._hdri_thumb_worker is not None:
            self._hdri_thumb_worker.finished.disconnect()
            self._hdri_thumb_worker.cancel()
            self._hdri_thumb_worker.wait()
            self._hdri_thumb_worker = None
            self._hdri_thumb_source_to_entry = {}
        if self._hdri_thumb_progress is not None:
            self._hdri_thumb_progress.close()
            self._hdri_thumb_progress = None
        if self._texture_thumb_worker is not None:
            self._texture_thumb_worker.finished.disconnect()
            self._texture_thumb_worker.cancel()
            self._texture_thumb_worker.wait()
            self._texture_thumb_worker = None
            self._texture_thumb_source_to_entry = {}
        if self._texture_thumb_progress is not None:
            self._texture_thumb_progress.close()
            self._texture_thumb_progress = None

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self):
        self.setObjectName('SoulBrowserContent')
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground if _PYSIDE6 else Qt.WA_StyledBackground, True)
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # combo_style bakes menu tokens per-combo, so one scan-based step covers
        # every current and future _FitComboBox — no per-combo registration.
        self._register_theme_restyle('combos', self._restyle_combos)

        self._tabs = QTabWidget()
        self._tabs.setTabBar(_UniformTabBar())
        self._configure_main_tabs()
        self._tabs.setStyleSheet(theme.tab_bar_style())
        self._register_theme_restyle('tabs_pane',
            lambda: self._restyle_widget(self._tabs, theme.tab_bar_style()))
        _prof = profiling.enabled()
        for _builder, _label in ((self._build_browse_tab, 'Browse'),
                                 (self._build_libraries_tab, 'Libraries'),
                                 (self._build_project_vars_tab, 'Project Variables'),
                                 (self._build_prefs_tab, 'Preferences')):
            _t0 = profiling.now_ms() if _prof else 0.0
            self._tabs.addTab(_builder(), _label)
            if _prof:
                print('SoulAssetLib PROFILE | build tab {}: {:.0f}ms'.format(
                    _label, profiling.now_ms() - _t0))

        # Modern tab icons
        _browse_ico = self._houdini_icon('BUTTONS_search') or self._houdini_icon('BUTTONS_grid')
        if _browse_ico and not _browse_ico.isNull():
            self._tabs.setTabIcon(0, _browse_ico)
        _lib_ico = self._houdini_icon('BUTTONS_folder') or self._houdini_icon('COMMON_folder')
        if _lib_ico and not _lib_ico.isNull():
            self._tabs.setTabIcon(1, _lib_ico)
        _vars_ico = (self._houdini_icon('BUTTONS_parm_expression')
                     or self._houdini_icon('VOP_parameter')
                     or self._houdini_icon('BUTTONS_variable'))
        if _vars_ico and not _vars_ico.isNull():
            self._tabs.setTabIcon(2, _vars_ico)
        _pref_ico = self._houdini_icon('BUTTONS_gear')
        if _pref_ico and not _pref_ico.isNull():
            self._tabs.setTabIcon(3, _pref_ico)

        self._tabs.currentChanged.connect(self._on_main_tab_changed)
        root.addWidget(self._tabs)

        # Allow Houdini to resize the panel below its natural minimum height.
        self.setMinimumSize(0, 0)
        self._tabs.setMinimumSize(0, 0)

    def _configure_main_tabs(self) -> None:
        self._tabs.setObjectName('asset_browser_tabs')
        self._tabs.setDocumentMode(False)
        self._tabs.setMovable(False)
        self._tabs.setTabsClosable(False)
        bar = self._tabs.tabBar()
        bar.setObjectName('asset_browser_tabbar')
        bar.setExpanding(False)
        bar.setUsesScrollButtons(False)

    def _tab_root_layout(self, tab: QWidget, *, top_offset: bool = False) -> QVBoxLayout:
        top = theme.gap_sm + (theme.gap_md if top_offset else 0)
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(theme.gap_sm, top, theme.gap_sm, theme.gap_sm)
        layout.setSpacing(theme.gap_sm)
        return layout

    def _tab_surface(self, *, margins=None, spacing: int = 0):
        surface = QWidget()
        surface.setProperty('role', 'section_card')
        surface.setStyleSheet(_section_card_style(theme))
        layout = QVBoxLayout(surface)
        if margins is None:
            margins = (0, 0, 0, 0)
        layout.setContentsMargins(*margins)
        layout.setSpacing(spacing)
        return surface, layout

    def _build_browse_tab(self) -> QWidget:
        tab = QWidget()
        layout = self._tab_root_layout(tab)
        proj_bar = self._build_project_collections(_PACKAGE_ROOT)
        layout.addWidget(proj_bar)
        self._build_tagging(_PACKAGE_ROOT)

        # Compact secondary actions integrated onto project bar
        self._live_index_enabled = True
        self._live_index_button = QPushButton('Live index')
        self._live_index_button.setToolTip('Continuously re-index assets as files change on disk')
        self._live_index_button.setCheckable(True)
        self._live_index_button.setChecked(True)
        self._live_index_button.toggled.connect(self._toggle_live_index)

        if proj_bar.layout() is not None:
            proj_bar.layout().addWidget(self._live_index_button)
        else:
            preset_actions = QHBoxLayout()
            preset_actions.addWidget(self._live_index_button)
            preset_actions.addStretch()
            layout.addLayout(preset_actions)

        def _toolbar_group() -> QHBoxLayout:
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(theme.gap_sm)
            return row

        toolbar = QHBoxLayout()
        self._toolbar_layout = toolbar
        toolbar.setSpacing(theme.toolbar_group_gap)
        toolbar.setContentsMargins(0, theme.gap_md, 0, theme.gap_md)
        search_tools = _toolbar_group()
        browse_tools = _toolbar_group()
        display_tools = _toolbar_group()
        size_tools = _toolbar_group()
        utility_tools = _toolbar_group()

        self._collection_field = None
        self._collection_completer = None

        _fh = self.fontMetrics().height()
        _th = max(theme.toolbar_h_min, _fh + theme.toolbar_h_pad)

        self._search = _SearchEdit()
        self._search.setObjectName('search_edit')
        # Shrink only to where its own placeholder still reads.
        _search_chrome = theme.gap_sm * 2 + self._search.frameWidth() * 2
        _search_floor = (self._search.fontMetrics().horizontalAdvance(self._search.placeholderText())
                         + _search_chrome + theme.gap_sm)
        self._search.setMinimumWidth(max(theme.toolbar_search_min_w, _search_floor))
        self._register_theme_restyle('search_focus', self._search._refresh_theme)
        self._search_debounce = QTimer(self)
        self._search_debounce.setSingleShot(True)
        self._search_debounce.setInterval(150)
        self._search_debounce.timeout.connect(self._apply_filter)
        self._search.search_changed.connect(
            lambda _text='': self._search_debounce.start())
        search_tools.addWidget(self._search, stretch=1)

        self._tag_completer_model = QStandardItemModel()
        self._tag_completer_counts = None
        self._tag_completing = False
        # No parent on purpose: a parented QCompleter segfaults when cascade-destroyed during Houdini exit teardown — self._tag_completer keeps it alive, leaking harmlessly.
        _tc = QCompleter(self._tag_completer_model)
        _tc.setFilterMode(_MATCH_CONTAINS)
        _tc.setCaseSensitivity(_CASE_INSENSITIVE)
        _tc.setCompletionMode(QCompleter.CompletionMode.PopupCompletion
                              if _PYSIDE6 else QCompleter.PopupCompletion)
        _tc.setWidget(self._search)
        _tc.popup().setStyleSheet(_hou_styled(theme.tag_completer_popup_style(self.fontMetrics().height())))
        try:
            _tc.activated[str].connect(self._insert_tag_completion)
        except (TypeError, KeyError):
            _tc.activated.connect(self._insert_tag_completion)
        self._tag_completer = _tc
        self._search.completer = _tc
        self._register_theme_restyle('tag_popup', self._restyle_tag_popup)
        self._search.textChanged.connect(self._update_tag_completion)

        self._btn_filter = QPushButton('Filter')
        self._btn_filter.setCheckable(True)
        self._btn_filter.setToolTip('Filter the current view by favorites, type, renderer, or asset format')
        _filter_ico = self._houdini_icon('BUTTONS_filter')
        if _filter_ico and not _filter_ico.isNull():
            self._btn_filter.setIcon(_filter_ico)
        self._build_filter_menu()
        self._btn_filter.clicked.connect(self._show_filter_menu)
        search_tools.addWidget(self._btn_filter)

        self._btn_favorites = QPushButton()
        self._btn_favorites.setCheckable(True)
        self._btn_favorites.setChecked(self._filters.fav_only)
        self._btn_favorites.setToolTip('Show favorites in the current view')
        fav_icon_px = max(14, _th - 10)
        self._btn_favorites.setIcon(_make_star_icon(fav_icon_px))
        self._btn_favorites.setIconSize(QSize(fav_icon_px, fav_icon_px))
        self._btn_favorites.toggled.connect(self._set_favorites_under_here)
        search_tools.addWidget(self._btn_favorites)

        self._btn_reload = QPushButton()
        self._btn_reload.setToolTip('Reload libraries  ·  Shift-click: force-rescan all')
        _reload_icon = self._houdini_icon('BUTTONS_reload')
        if _reload_icon:
            self._btn_reload.setIcon(_reload_icon)
        else:
            self._btn_reload.setText('↺')
        self._btn_reload.clicked.connect(self._on_reload_clicked)

        self._btn_browse = QPushButton('Browse')
        self._btn_browse.setCheckable(True)
        self._btn_browse.setChecked(self._browse_mode)
        self._btn_browse.setToolTip("Browse mode: show only this folder's contents (folders + assets at this level)")
        _browse_ico = self._houdini_icon('BUTTONS_tree_open') or self._houdini_icon('BUTTONS_folder')
        if _browse_ico and not _browse_ico.isNull():
            self._btn_browse.setIcon(_browse_ico)
        self._btn_browse.clicked.connect(self._toggle_browse_mode)
        browse_tools.addWidget(self._btn_browse)

        self._btn_flat = QPushButton()
        self._btn_flat.setCheckable(True)
        self._btn_flat.setToolTip('Show individual texture maps instead of grouped sets')
        self._btn_flat.clicked.connect(self._toggle_flat_mode)
        _flat_icon = self._houdini_icon('COP2_layer')
        if _flat_icon and not _flat_icon.isNull():
            self._btn_flat.setIcon(_flat_icon)
        else:
            self._btn_flat.setText('Maps')
        display_tools.addWidget(self._btn_flat)

        self._view_icon_px = max(10, _th - 14)
        self._btn_view = QPushButton()
        self._btn_view.setIcon(_make_view_icon('list', self._view_icon_px))
        self._btn_view.setIconSize(QSize(self._view_icon_px, self._view_icon_px))
        self._btn_view.setToolTip('Switch to list view')
        self._btn_view.clicked.connect(self._toggle_view)
        display_tools.addWidget(self._btn_view)

        _HORIZONTAL_SLIDER = Qt.Orientation.Horizontal if _PYSIDE6 else Qt.Horizontal
        # 96 design tiles, scaled up with Houdini's UI scale but capped at the
        # long-standing Windows default so 150% setups open exactly as before.
        self._tile_default = min(128, int(_SLIDER_DEFAULT * self._houdini_ui_scale()))
        self._size_slider = _ResetSlider(self._tile_default, _HORIZONTAL_SLIDER)
        self._size_slider.setMinimum(64)
        self._size_slider.setMaximum(512)
        self._size_slider.setValue(self._tile_default)
        self._size_slider.setMinimumWidth(theme.toolbar_slider_w // 2)
        self._size_slider.setMaximumWidth(theme.toolbar_slider_w)
        self._size_slider.setToolTip('Thumbnail size')
        self._size_slider.valueChanged.connect(self._on_thumb_size_changed)
        size_tools.addWidget(self._size_slider)

        self._btn_save_asset = QPushButton()
        self._btn_save_asset.setToolTip('Save selected node(s) as asset')
        _save_icon = self._houdini_icon('BUTTONS_save') or self._houdini_icon('COMMON_save')
        if _save_icon and not _save_icon.isNull():
            self._btn_save_asset.setIcon(_save_icon)
        else:
            self._btn_save_asset.setText('Save')
        self._btn_save_asset.clicked.connect(lambda: self._on_save_asset())
        utility_tools.addWidget(self._btn_save_asset)
        utility_tools.addWidget(self._btn_reload)
        toolbar.addLayout(search_tools, stretch=1)
        toolbar.addLayout(browse_tools)
        toolbar.addLayout(display_tools)
        toolbar.addLayout(size_tools)
        toolbar.addLayout(utility_tools)

        for _w in (self._search,
                   self._btn_filter, self._btn_favorites, self._btn_reload, self._btn_save_asset,
                   self._btn_browse, self._btn_flat, self._btn_view):
            _w.setFixedHeight(_th)
        for _w in (self._btn_favorites, self._btn_reload, self._btn_save_asset, self._btn_flat, self._btn_view):
            _w.setFixedWidth(_th)

        layout.addLayout(toolbar)

        # Filter-chip row — only visible while filters are active.
        self._filter_chips_row = QWidget()
        chips_layout = QHBoxLayout(self._filter_chips_row)
        # Right inset gives the far-right 'Clear all' link breathing room from the
        # panel edge (chips are left-aligned, so only the clear-all is affected).
        chips_layout.setContentsMargins(0, theme.gap_xs, theme.gap_xl, theme.gap_xs)
        chips_layout.setSpacing(theme.gap_sm)
        chips_layout.addStretch(1)
        self._filter_chips_row.setSizePolicy(
            QSizePolicy.Policy.Expanding if _PYSIDE6 else QSizePolicy.Expanding,
            QSizePolicy.Policy.Fixed     if _PYSIDE6 else QSizePolicy.Fixed)
        self._filter_chips_row.setMaximumHeight(max(28, _fh + theme.gap_lg))
        self._filter_chips_row.setVisible(False)
        layout.addWidget(self._filter_chips_row)

        # Substance Downloads watch status banner — only visible while watching is active (or on start error).
        self._substance_watch_bar = QFrame()
        self._substance_watch_bar.setObjectName('substance_watch_bar')
        _sub_bar_layout = QHBoxLayout(self._substance_watch_bar)
        _sub_bar_layout.setContentsMargins(theme.gap_md, theme.gap_xs, theme.gap_md, theme.gap_xs)
        _sub_bar_layout.setSpacing(theme.gap_sm)
        self._substance_watch_dot = QLabel('●')
        self._substance_watch_label = QLabel('Watching Downloads for Substance assets...')
        self._substance_watch_label.setMinimumWidth(0)
        self._substance_watch_label.setSizePolicy(_SP_IGNORED, _SP_PREFERRED)
        self._btn_substance_open_site = QPushButton('Open Site')
        self._btn_substance_open_site.setToolTip('Open Adobe Substance 3D Assets in your browser.')
        self._btn_substance_open_site.clicked.connect(self._open_substance_site)
        self._btn_substance_stop = QPushButton('Stop Watching')
        self._btn_substance_stop.setToolTip('Stop watching the Downloads folder for Substance assets.')
        self._btn_substance_stop.clicked.connect(self._stop_substance_watch)
        _sub_bar_layout.addWidget(self._substance_watch_dot)
        _sub_bar_layout.addWidget(self._substance_watch_label, 1)
        _sub_bar_layout.addWidget(self._btn_substance_open_site)
        _sub_bar_layout.addWidget(self._btn_substance_stop)
        def _restyle_sub_bar():
            self._substance_watch_bar.setStyleSheet(
                f'QFrame#substance_watch_bar {{ background: {theme.button_bg}; '
                f'border: 1px solid {theme.border_field}; border-radius: {theme.border_radius}; }}'
            )
            self._substance_watch_dot.setStyleSheet(
                f'color: {theme.accent}; background: transparent; border: none; font-weight: bold;'
            )
            self._substance_watch_label.setStyleSheet(
                f'color: {theme.text_primary}; background: transparent; border: none;'
            )
            self._btn_substance_open_site.setStyleSheet(theme.secondary_btn_style())
            self._btn_substance_stop.setStyleSheet(
                f'QPushButton {{ background-color: {theme.accent}; color: {theme.text_on_accent}; '
                f'border: 1px solid {theme.accent_border}; border-radius: {theme.border_radius}; '
                f'font-weight: bold; padding: 4px 12px; }}'
                f'QPushButton:hover {{ border-color: {theme.text_primary}; }}'
                f'QPushButton:pressed {{ background-color: {theme.accent_border}; }}'
            )
        _restyle_sub_bar()
        self._register_theme_restyle('substance_watch_bar', _restyle_sub_bar)
        self._substance_watch_bar.setVisible(False)
        layout.addWidget(self._substance_watch_bar)

        # Three-pane split: nav tree | grid | preview
        self._splitter = _PanelSplitter(_HORIZONTAL, self._toggle_nav, self._toggle_preview)
        self._splitter.setMinimumSize(0, 0)
        self._splitter.setHandleWidth(theme.splitter_handle_w)

        self._nav_tree = AssetNavTree()
        self._nav_tree.load_expansion_state(machine_config.load().get('tree_expanded_state'))
        self._nav_tree.expansion_state_changed.connect(self._on_tree_expansion_state_changed)
        self._nav_tree.set_show_counts(self._show_nav_counts)
        self._nav_tree.setMinimumSize(0, 0)
        self._splitter.addWidget(self._nav_tree)
        # The tree's widget-level qss (selection rule + §20 surface slot) bakes
        # _native_chrome at apply time — re-compose on theme switch or a skin's
        # panel-root rules stay overridden (or the default rules never return).
        self._register_theme_restyle('nav_tree',
            lambda: self._nav_tree._set_drop_highlight(False))

        self._grid = AssetGridWidget()
        self._grid.setMinimumSize(0, 0)
        # Surface role + §20 slot bake _native_chrome at apply time — refresh
        # on theme switch (same contract as the nav_tree step).
        self._register_theme_restyle('grid_surface', self._grid._refresh_surface)
        # The slider's platform-aware default was set before its signal was
        # connected (and before the grid existed) — sync the grid manually.
        self._grid.set_thumb_size(self._tile_default)
        self._splitter.addWidget(self._grid)

        self._preview = PreviewPanel()
        self._register_theme_restyle('preview', self._preview._refresh_theme)
        self._preview.setMinimumSize(0, 0)
        self._preview_scroll = QScrollArea()
        self._preview_scroll.setWidgetResizable(True)
        self._preview_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff if _PYSIDE6 else Qt.ScrollBarAlwaysOff)
        self._preview_scroll.setFrameStyle(0)
        self._preview_scroll.setWidget(self._preview)
        self._preview_min_width = theme.preview_pane_min_w
        self._preview_scroll.setMinimumWidth(self._preview_min_width)
        self._splitter.addWidget(self._preview_scroll)

        self._splitter.setSizes([theme.nav_pane_default_w, theme.grid_pane_default_w, theme.preview_pane_default_w])
        self._splitter.setStretchFactor(1, 1)
        self._splitter_fit_provisional = False
        # Sync toolbar collapse buttons when the user drags a splitter handle
        # all the way shut (or drags a collapsed pane back open). Without
        # this, the button arrows desync from the actual panel state.
        self._splitter.splitterMoved.connect(self._on_splitter_moved)
        # Stretch 1 (like the Libraries tab): without it the footer row absorbs leftover height once it exists below the splitter.
        layout.addWidget(self._splitter, 1)

        # ── status footer (mirrors the Libraries-tab action footer proportions) ──
        self._footer_row = QWidget()
        footer = QHBoxLayout(self._footer_row)
        footer.setSpacing(theme.gap_sm)
        footer.setContentsMargins(theme.gap_xs, theme.gap_sm, theme.gap_xs, 0)
        self._asset_counter = QLabel('')
        self._asset_counter.setObjectName('asset_counter')
        self._asset_counter.setStyleSheet(theme.muted_label_style())
        self._register_theme_restyle('asset_counter', self._refresh_asset_counter)
        footer.addWidget(self._asset_counter)
        # Stretch 1, never an addStretch() before it: an _SP_IGNORED widget after a stretch gets 0 px (UI_SYSTEM §Counts).
        self._scan_status = QLabel('')
        self._scan_status.setObjectName('scan_status')
        self._scan_status.setStyleSheet(theme.muted_label_style())
        self._scan_status.setAlignment(_ALIGN_VC_R)
        self._scan_status.setMinimumWidth(0)
        self._scan_status.setSizePolicy(_SP_IGNORED, _SP_PREFERRED)
        self._register_theme_restyle('scan_status',
            lambda: self._restyle_widget(self._scan_status, theme.muted_label_style()))
        footer.addWidget(self._scan_status, 1)
        layout.addWidget(self._footer_row)
        self._refresh_footer_visibility()

        self._nav_tree.filter_changed.connect(lambda e: self._defer_heavy_task(self._nav_tree, self._on_nav_filter, e))
        self._nav_tree.folder_dropped.connect(self._add_user_lib_from_path)
        self._nav_tree.polyhaven_requested.connect(self._open_polyhaven)
        self._nav_tree.substance_requested.connect(self._start_substance_watch)
        self._nav_tree.remove_library_requested.connect(self._remove_user_lib_by_name)
        self._nav_tree.disable_library_requested.connect(
            lambda name: self._set_library_disabled(name, True))
        self._nav_tree.reload_library_requested.connect(self._on_reload_library_requested)
        self._nav_tree.library_cache_hydrate_requested.connect(
            self._on_library_cache_hydrate_requested)
        self._nav_tree.trust_cache_reload_toggled.connect(self._on_trust_cache_reload_toggled)
        self._nav_tree.folder_scan_toggled.connect(self._on_folder_scan_toggled)
        self._nav_tree.ne_nodes_dropped.connect(self._on_ne_tree_drop)
        self._nav_tree.asset_move_requested.connect(self._on_asset_move_requested)
        self._nav_tree.new_directory_requested.connect(self._on_new_directory_requested)
        self._nav_tree.delete_directory_requested.connect(self._on_delete_directory_requested)
        self._nav_tree.rename_directory_requested.connect(self._on_rename_directory_requested)
        self._nav_tree.numbered_files_mode_changed.connect(self._on_numbered_files_mode_changed)
        self._grid.numbered_files_mode_changed.connect(self._on_numbered_files_mode_changed)
        self._nav_tree.folder_move_requested.connect(self._on_folder_move_requested)
        self._grid.asset_selected.connect(lambda e: self._defer_heavy_task(self._grid, self._preview.set_entry, e))
        # the inspector's per-card edits (USD Import mode) apply to the whole
        # LIVE selection — see PreviewPanel.set_selection_provider
        self._preview.set_selection_provider(self._grid.selected_entries)
        self._preview.tag_mutation_requested.connect(self._on_preview_tags_mutated)
        self._grid.asset_selected.connect(self._schedule_prefetch)
        self._grid.set_pre_drag_hook(self._preview.stamp_sticky_defaults)
        self._grid.load_requested.connect(self._on_grid_load_requested)
        self._grid.folder_dropped.connect(self._add_user_lib_from_path)
        self._grid.ne_nodes_dropped.connect(self._on_ne_grid_drop)
        self._grid.ne_nodes_update_requested.connect(self._update_material_asset)
        self._grid.asset_delete_requested.connect(self._on_asset_delete_requested)
        self._grid.thumbnail_generate_requested.connect(self._on_thumbnail_generate_requested)
        self._grid.thumbnail_delete_requested.connect(self._on_thumbnail_delete_requested)
        self._grid.thumbnail_set_requested.connect(self._on_thumbnail_set_requested)
        self._grid.new_directory_requested.connect(self._on_new_directory_requested)
        self._grid.folder_context_op_requested.connect(self._on_grid_folder_op_requested)
        self._grid.favorite_toggle_requested.connect(self._on_favorite_toggle_requested)
        self._grid.scan_cancel_requested.connect(self._on_scan_cancel_requested)
        self._grid.clear_search_requested.connect(self._search.clear)
        self._grid.convert_fbx_requested.connect(self._on_convert_fbx_requested)
        self._grid.material_presets_requested.connect(self._on_material_presets_requested)
        self._grid.cache_clear_requested.connect(self._on_cache_clear_requested)
        self._grid.cache_hydrate_requested.connect(self._on_cache_hydrate_requested)
        self._grid.usd_cache_deleted.connect(self._preview.refresh_cache_state)
        self._grid.unlock_requested.connect(self._show_cap_blocked_message)
        self._grid.request_thumbnail_cache.connect(self._on_request_thumb_cache)
        self._grid._list.asset_move_requested.connect(self._on_asset_move_requested)
        self._grid.folder_navigate_requested.connect(self._on_folder_navigate_requested)
        self._preview.load_requested.connect(self._on_load_requested)
        self._preview.material_load_requested.connect(self._on_material_load_requested)
        self._preview.tag_clicked.connect(self._on_tag_clicked)
        self._preview.variant_deleted.connect(self._on_variant_deleted)
        self._preview.sbsar_edit_requested.connect(self._on_sbsar_edit_requested)
        self._preview.sbsar_bake_requested.connect(self._on_sbsar_bake_requested)
        self._sbsar_bake_done.connect(self._on_sbsar_bake_finished)
        self._preview.set_sbsar_default_maps(getattr(self, '_substance_preferred_maps', ()))
        self._grid.drop_interceptor.set_panel_widget(self)
        self._grid.drop_interceptor.set_internal_drop_targets(
            [self._nav_tree, self._grid._list])
        self._grid.drop_interceptor.asset_dropped.connect(self._on_ne_drop)
        self._nav_tree.set_drop_interceptor(self._grid.drop_interceptor)
        self._preview.set_renderer('Karma')
        self._preview.set_default_uv_mode(self._uv_mode)
        self._preview.set_usd_cache_to_hip(self._usd_cache_to_hip)
        self._preview.set_usd_renderer_suffix(self._usd_renderer_suffix)
        self._preview.set_prefer_mtlx_builder(self._prefer_mtlx_builder)
        self._preview.set_default_create_instances(self._default_create_instances)
        self._preview.set_instance_method_options(
            self._scatter_instances_available, self._default_instance_method)
        self._preview_instance_method_pref = self._default_instance_method
        self._preview.set_default_single_usd_node(self._combine_crowd_references)
        self._preview_single_usd_node_pref = self._combine_crowd_references
        self._preview.set_default_lod(self._default_lod)
        self._preview.set_prefetch_enabled(self._prefetch_enabled)
        self._grid.set_usd_cache_to_hip(self._usd_cache_to_hip)

        for w in (self, self._nav_tree.viewport(), self._grid._list.viewport(), self._preview):
            if w is not None:
                w.installEventFilter(self)

        return tab

    def _build_libraries_tab(self) -> QWidget:
        tab = QWidget()
        root = self._tab_root_layout(tab, top_offset=True)

        content, layout = self._tab_surface(
            margins=(theme.gap_xl, theme.gap_xl, theme.gap_xl, theme.gap_xl),
            spacing=theme.gap_lg,
        )
        self._libs_wrapper = content
        self._register_theme_restyle('libs_tab',
            lambda: self._restyle_widget(self._libs_wrapper, _section_card_style(theme)))

        # ── table: Name (editable) | Path (stretch, display) ──
        self._lib_table = _DroppableLibTable(0, 3)
        self._lib_table.setHorizontalHeaderLabels(['Name', 'Path', 'Status'])
        _apply_table_style(self._lib_table, theme)
        self._register_theme_restyle('lib_table', self._restyle_lib_table)
        self._lib_table.setItemDelegateForColumn(1, _ElidePathDelegate(self._lib_table))
        _SB_OFF = (Qt.ScrollBarPolicy.ScrollBarAlwaysOff if _PYSIDE6
                   else Qt.ScrollBarAlwaysOff)
        self._lib_table.setVerticalScrollBarPolicy(_SB_OFF)
        self._lib_table.setHorizontalScrollBarPolicy(_SB_OFF)
        self._lib_table.setViewportMargins(0, 0, 0, 0)
        self._lib_table.setContentsMargins(0, 0, 0, 0)
        self._lib_table.setSelectionBehavior(_SELECT_ROWS)
        self._lib_table.setSelectionMode(_SELECT_EXTENDED)
        self._lib_table.verticalHeader().setVisible(False)
        hdr = self._lib_table.horizontalHeader()
        hdr.setStyleSheet(_table_header_style(theme))
        _STRETCH     = QHeaderView.ResizeMode.Stretch      if _PYSIDE6 else QHeaderView.Stretch
        _INTERACTIVE = QHeaderView.ResizeMode.Interactive  if _PYSIDE6 else QHeaderView.Interactive
        # Column widths derived from current font metrics so they scale with
        # Houdini's UI scale instead of being pinned to 1x px values.
        fm = self._lib_table.fontMetrics()
        ch = fm.horizontalAdvance('M')
        _NO_FRAME = QFrame.Shape.NoFrame if _PYSIDE6 else QFrame.NoFrame
        name_w = ch * 16
        _labels = ['Name', 'Path', 'Status']
        _min_w  = max(fm.horizontalAdvance(l) for l in _labels) + ch * 2
        hdr.setMinimumSectionSize(_min_w)
        hdr.setSectionResizeMode(0, _INTERACTIVE); hdr.resizeSection(0, name_w)
        hdr.setSectionResizeMode(1, _STRETCH)
        hdr.setSectionResizeMode(2, _INTERACTIVE); hdr.resizeSection(2, ch * 9)
        hdr.setStretchLastSection(False)
        self._lib_table.verticalHeader().setDefaultSectionSize(int(fm.height() * 1.8))

        _CUSTOM_MENU = (Qt.ContextMenuPolicy.CustomContextMenu if _PYSIDE6
                        else Qt.CustomContextMenu)
        self._lib_table.setContextMenuPolicy(_CUSTOM_MENU)
        self._lib_table.customContextMenuRequested.connect(self._on_lib_table_context_menu)
        self._lib_table.setShowGrid(False)
        self._lib_table.setFrameStyle(0)
        self._lib_table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked if _PYSIDE6
            else QAbstractItemView.DoubleClicked
        )
        for entry in self._user_libs:
            self._insert_lib_row(entry)
        self._lib_table.cellChanged.connect(self._on_lib_cell_changed)
        self._lib_table.folder_dropped.connect(self._add_user_lib_from_path)
        self._lib_table.row_moved.connect(self._on_lib_row_moved)
        self._lib_table.drag_finished.connect(self._refresh_lib_table)
        self._lib_table.currentCellChanged.connect(self._on_lib_selection_changed)
        self._lib_table.itemSelectionChanged.connect(self._on_lib_item_selection_changed)

        self._inspector_row = -1

        inspector_content = QWidget()
        inspector_content.setAutoFillBackground(False)
        insp_vl = QVBoxLayout(inspector_content)
        insp_vl.setContentsMargins(theme.gap_md, theme.gap_md, theme.gap_md, theme.gap_md)
        insp_vl.setSpacing(theme.gap_md)

        _insp_title = _hdr('Selected Library')
        _insp_title.setContentsMargins(theme.gap_md, 0, 0, 0)
        insp_vl.addWidget(_insp_title)
        insp_vl.addSpacing(theme.gap_sm)

        insp_card = QWidget()
        insp_card.setProperty('role', 'section_card')
        insp_inner = QVBoxLayout(insp_card)
        insp_inner.setSpacing(theme.prefs_row_gap)
        insp_inner.setContentsMargins(theme.gap_xl, theme.gap_lg, theme.gap_xl, theme.gap_lg)

        _lbl_path = QLabel('Path')
        _lbl_path.setStyleSheet(theme.muted_label_style())
        insp_inner.addWidget(_lbl_path)
        self._insp_path_edit = _InspectorPathEdit()
        self._insp_path_edit.setToolTip('Library folder path')
        self._insp_path_edit.setMinimumWidth(0)
        self._insp_path_edit.setSizePolicy(_SP_IGNORED, _SP_PREFERRED)
        _path_field_row = QHBoxLayout()
        _path_field_row.setSpacing(theme.gap_sm)
        _path_field_row.setContentsMargins(0, 0, 0, 0)
        _path_field_row.addWidget(self._insp_path_edit, 1)
        self._insp_path_chooser = self._make_directory_chooser_button()
        _path_field_row.addWidget(self._insp_path_chooser)
        insp_inner.addLayout(_path_field_row)
        _path_btn_row = QHBoxLayout()
        _path_btn_row.setSpacing(theme.gap_sm)
        _path_btn_row.setContentsMargins(0, 0, 0, 0)
        _path_btn_size = max(theme.toolbar_h_min, fm.height() + theme.toolbar_h_pad)
        self._insp_relative_btn = QPushButton('Use Relative Path')
        self._insp_relative_btn.setFixedHeight(_path_btn_size)
        self._insp_relative_btn.setToolTip('Convert to a $VAR-relative path so the config is portable across machines — pick the variable when more than one matches')
        _path_btn_row.addWidget(self._insp_relative_btn)
        self._insp_slash_btn = QPushButton('/')
        self._insp_slash_btn.setFixedSize(_path_btn_size, _path_btn_size)
        self._insp_slash_btn.setToolTip('Toggle between forward slashes and backslashes')
        _path_btn_row.addWidget(self._insp_slash_btn)
        _path_btn_row.addStretch()
        insp_inner.addLayout(_path_btn_row)
        variable_label = QLabel('Houdini Variable')
        variable_label.setStyleSheet(theme.muted_label_style())
        insp_inner.addWidget(variable_label)
        self._insp_variable_edit = QLineEdit()
        self._insp_variable_edit.setPlaceholderText('LIBX')
        self._insp_variable_edit.setToolTip('Variable used for this library. Its folder binding is saved on this computer.')
        self._insp_variable_edit.editingFinished.connect(self._edit_library_variable)
        insp_inner.addWidget(self._insp_variable_edit)
        insp_inner.addSpacing(theme.gap_xl)

        self._insp_readonly_chk = _check_row(
            insp_inner, 'Read-Only Library',
            'Treat this library as managed by an external tool.\n'
            'Disables folder drag-move, new folder, delete, and drops.\n'
            'Auto-set for Greyscalegorilla / Quixel / Fab on first run.')

        self._insp_enabled_chk = _check_row(
            insp_inner, 'Enabled on This Machine',
            'Enable this library on this computer.\n'
            'Saved locally on this machine only — your synced library list is unchanged.\n'
            'Stored in: {}'.format(os.path.normpath(machine_config.machine_json_path())))

        self._insp_expand_chk = _check_row(
            insp_inner, 'Expand in Nav Tree',
            'Expand this library in the nav tree on load.\n'
            'Uncheck to start collapsed.')

        self._insp_cache_chk = _check_row(
            insp_inner, 'Enable On-Demand Caching',
            'Enable local, on-demand caching/copying of assets from a remote root.')

        self._lbl_remote_path = QLabel('Remote Source Root')
        self._lbl_remote_path.setStyleSheet(theme.muted_label_style())
        insp_inner.addWidget(self._lbl_remote_path)

        self._insp_remote_path_edit = _InspectorPathEdit()
        self._insp_remote_path_edit.setToolTip('The master/remote location (e.g. NAS) to pull from. The library Path above is the local cache.')
        self._insp_remote_path_edit.setMinimumWidth(0)
        self._insp_remote_path_edit.setSizePolicy(_SP_IGNORED, _SP_PREFERRED)

        _remote_path_field_row = QHBoxLayout()
        _remote_path_field_row.setSpacing(theme.gap_sm)
        _remote_path_field_row.setContentsMargins(0, 0, 0, 0)
        _remote_path_field_row.addWidget(self._insp_remote_path_edit, 1)
        self._insp_remote_path_chooser = self._make_remote_directory_chooser_button()
        _remote_path_field_row.addWidget(self._insp_remote_path_chooser)
        insp_inner.addLayout(_remote_path_field_row)

        self._insp_cloud_label = QLabel('Cloud-synced — files download automatically when you use them.')
        self._insp_cloud_label.setStyleSheet(theme.muted_label_style())
        self._insp_cloud_label.setWordWrap(True)
        self._insp_cloud_label.setVisible(False)
        insp_inner.addWidget(self._insp_cloud_label)

        self._insp_cache_note = QLabel(
            "This machine reads this library directly. Turn on 'On-Demand Caching "
            "on This Machine' in Preferences to pull from the remote instead.")
        self._insp_cache_note.setStyleSheet(theme.muted_label_style())
        self._insp_cache_note.setWordWrap(True)
        self._insp_cache_note.setVisible(False)
        insp_inner.addWidget(self._insp_cache_note)

        _measure_row = QHBoxLayout()
        _measure_row.setSpacing(theme.gap_sm)
        _measure_row.setContentsMargins(0, 0, 0, 0)
        self._insp_cache_size_label = QLabel('Local files: —')
        self._insp_cache_size_label.setStyleSheet(theme.muted_label_style())
        self._insp_cache_size_label.setToolTip(
            "Total size of everything under this library's local path — the local "
            'cache and any always-local files together.')
        _measure_row.addWidget(self._insp_cache_size_label)
        _measure_row.addStretch()
        self._insp_measure_btn = QPushButton('Measure')
        self._insp_measure_btn.setToolTip(
            "Measure the total size of this library's local files.")
        _measure_row.addWidget(self._insp_measure_btn)
        self._insp_evict_btn = QPushButton('Make Online-only…')
        self._insp_evict_btn.setToolTip(
            'Remove this library\'s local copies to free up space — files stay '
            'on the NAS and re-download when used.')
        _measure_row.addWidget(self._insp_evict_btn)
        insp_inner.addLayout(_measure_row)
        for _w in (self._insp_cache_size_label, self._insp_measure_btn, self._insp_evict_btn):
            _w.setVisible(False)

        insp_inner.addSpacing(theme.gap_xl)

        _lbl_ignore = QLabel('Ignore Pattern')
        _lbl_ignore.setStyleSheet(theme.muted_label_style())
        insp_inner.addWidget(_lbl_ignore)
        self._insp_ignore_chips = _IgnoreChipsCell()
        self._insp_ignore_chips.setMinimumHeight(int(fm.height() * theme.chip_cell_lines))
        _frm_ignore = QFrame()
        _frm_ignore.setStyleSheet(theme.field_frame_style())
        _frm_ignore_vl = QVBoxLayout(_frm_ignore)
        _frm_ignore_vl.setContentsMargins(theme.gap_sm, theme.gap_xs, theme.gap_sm, theme.gap_xs)
        _frm_ignore_vl.setSpacing(0)
        _frm_ignore_vl.addWidget(self._insp_ignore_chips)
        self._field_focus_bindings = [
            _FieldFocusFrame(_frm_ignore, self._insp_ignore_chips.focus_widget())]
        insp_inner.addWidget(_frm_ignore)
        insp_inner.addSpacing(theme.gap_md)

        _lbl_ignore_dirs = QLabel('Ignore Directories')
        _lbl_ignore_dirs.setStyleSheet(theme.muted_label_style())
        insp_inner.addWidget(_lbl_ignore_dirs)
        self._insp_ignore_dirs_chips = _IgnoreChipsCell()
        self._insp_ignore_dirs_chips.setMinimumHeight(int(fm.height() * theme.chip_cell_lines))
        _frm_ignore_dirs = QFrame()
        _frm_ignore_dirs.setStyleSheet(theme.field_frame_style())
        _frm_ignore_dirs_vl = QVBoxLayout(_frm_ignore_dirs)
        _frm_ignore_dirs_vl.setContentsMargins(theme.gap_sm, theme.gap_xs, theme.gap_sm, theme.gap_xs)
        _frm_ignore_dirs_vl.setSpacing(0)
        _frm_ignore_dirs_vl.addWidget(self._insp_ignore_dirs_chips)
        self._field_focus_bindings.append(
            _FieldFocusFrame(_frm_ignore_dirs, self._insp_ignore_dirs_chips.focus_widget()))
        insp_inner.addWidget(_frm_ignore_dirs)
        insp_inner.addSpacing(theme.gap_xl)

        _lbl_notes = QLabel('Notes')
        _lbl_notes.setStyleSheet(theme.muted_label_style())
        insp_inner.addWidget(_lbl_notes)
        self._insp_notes = QTextEdit()
        self._insp_notes.setFrameShape(_NO_FRAME)
        self._insp_notes.document().setDocumentMargin(theme.gap_sm)
        self._insp_notes.setFixedHeight(int(fm.height() * theme.notes_edit_lines))
        _frm_notes = QFrame()
        _frm_notes.setStyleSheet(theme.field_frame_style())
        _frm_notes_vl = QVBoxLayout(_frm_notes)
        _frm_notes_vl.setContentsMargins(theme.gap_xs, theme.gap_xs, theme.gap_xs, theme.gap_xs)
        _frm_notes_vl.setSpacing(0)
        _frm_notes_vl.addWidget(self._insp_notes)
        self._field_focus_bindings.append(
            _FieldFocusFrame(_frm_notes, self._insp_notes))
        self._register_theme_restyle('field_frames', lambda: [
            b.refresh() for b in self._field_focus_bindings])
        insp_inner.addWidget(_frm_notes)
        insp_inner.addSpacing(theme.gap_lg)

        insp_vl.addWidget(insp_card)
        insp_vl.addStretch()

        self._insp_readonly_chk.toggled.connect(
            lambda checked: self._mutate_lib_field(self._inspector_row, 'read_only', checked)
        )
        self._insp_expand_chk.toggled.connect(
            lambda checked: self._mutate_lib_field(self._inspector_row, 'auto_expand', checked)
        )
        self._insp_cache_chk.toggled.connect(self._on_cache_chk_toggled)
        self._insp_measure_btn.clicked.connect(self._on_measure_cache_clicked)
        self._insp_evict_btn.clicked.connect(self._on_evict_library_clicked)
        self._insp_enabled_chk.toggled.connect(self._on_enabled_chk_toggled)
        self._insp_path_edit.editingFinished.connect(self._finish_inspector_path_edit)
        self._insp_path_edit.escaped.connect(self._cancel_inspector_path_edit)
        self._insp_remote_path_edit.editingFinished.connect(self._finish_inspector_remote_path_edit)
        self._insp_remote_path_edit.escaped.connect(self._cancel_inspector_remote_path_edit)
        self._insp_relative_btn.clicked.connect(self._toggle_inspector_path_form)
        self._insp_slash_btn.clicked.connect(self._toggle_path_slashes)
        self._insp_ignore_chips.patternsChanged.connect(
            lambda: self._mutate_lib_field(self._inspector_row, 'ignore', self._insp_ignore_chips.to_text())
        )
        self._insp_ignore_dirs_chips.patternsChanged.connect(
            lambda: self._mutate_lib_field(self._inspector_row, 'ignore_dirs', self._insp_ignore_dirs_chips.to_text())
        )
        self._notes_save_timer = QTimer(self)
        self._notes_save_timer.setSingleShot(True)
        self._notes_save_timer.setInterval(400)
        self._notes_save_timer.timeout.connect(
            lambda: self._mutate_lib_field(self._inspector_row, 'notes', self._insp_notes.toPlainText())
        )
        self._insp_notes.textChanged.connect(self._notes_save_timer.start)

        self._inspector_scroll = QScrollArea()
        self._inspector_scroll.setObjectName('library_inspector_scroll')
        self._inspector_scroll.setWidget(inspector_content)
        self._inspector_scroll.setWidgetResizable(True)
        self._inspector_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff if _PYSIDE6 else Qt.ScrollBarAlwaysOff)
        self._inspector_scroll.setAutoFillBackground(False)
        self._inspector_scroll.viewport().setAutoFillBackground(False)
        self._inspector_scroll.setFrameShape(_NO_FRAME)
        self._inspector_scroll.setStyleSheet(
            'QScrollArea#library_inspector_scroll { background: transparent; border: none; }'
            'QScrollArea#library_inspector_scroll > QWidget > QWidget { background: transparent; }'
        )

        self._insp_pane = QWidget()
        self._insp_pane.setProperty('role', 'section_card')
        self._insp_pane.setAutoFillBackground(False)
        self._insp_pane.setMinimumWidth(0)
        _insp_pane_vl = QVBoxLayout(self._insp_pane)
        _insp_pane_vl.setContentsMargins(0, 0, 0, 0)
        _insp_pane_vl.setSpacing(0)
        _insp_pane_vl.addWidget(self._inspector_scroll)
        self._insp_pane.setVisible(False)

        _table_card = QWidget()
        _table_card.setProperty('role', 'section_card')
        _table_vl = QVBoxLayout(_table_card)
        _table_vl.setContentsMargins(theme.gap_xs, theme.gap_xs, theme.gap_xs, 0)
        _table_vl.setSpacing(0)
        _table_vl.addWidget(self._lib_table)

        # The inspector is a container pane beside the table, so it opens at a
        # share of the Libraries-tab width (ratio) — clamped so it never grows
        # past the form's natural width nor shrinks below its functional minimum.
        # This keeps it from dominating a narrow floating panel while staying
        # snug on wide ones. (Content sizing alone made it eat a narrow panel.)
        _insp_sb = self._inspector_scroll.verticalScrollBar().sizeHint().width()
        self._insp_w_natural = inspector_content.sizeHint().width() + _insp_sb + theme.gap_lg
        self._insp_w_floor = inspector_content.minimumSizeHint().width() + _insp_sb + theme.gap_lg
        self._lib_insp_saved_size = self._insp_w_natural
        self._lib_insp_user_collapsed = False
        self._lib_splitter = _RightPanelSplitter(_HORIZONTAL, self._toggle_lib_inspector)
        self._lib_splitter.setMinimumSize(0, 0)
        self._lib_splitter.setHandleWidth(theme.splitter_handle_w)
        self._lib_splitter.addWidget(_table_card)
        self._lib_splitter.addWidget(self._insp_pane)
        self._lib_splitter.setSizes([1000, self._insp_w_natural])
        self._lib_splitter.setStretchFactor(0, 1)
        layout.addWidget(self._lib_splitter, 1)

        # ── action footer ─────────────────────────────────────────────────
        layout.addSpacing(theme.gap_sm)
        btn_row = QHBoxLayout()
        btn_row.setSpacing(theme.gap_sm)
        btn_row.setContentsMargins(theme.gap_xs, 0, theme.gap_xs, 0)
        btn_add = QPushButton('Add...')
        btn_add.setStyleSheet(theme.primary_btn_style())
        btn_add.clicked.connect(self._add_user_lib)
        btn_row.addWidget(btn_add)
        self._lib_btn_add = btn_add

        btn_remove = QPushButton('Remove')
        btn_remove.setStyleSheet(theme.secondary_btn_style())
        btn_remove.clicked.connect(self._remove_user_lib)
        btn_row.addWidget(btn_remove)
        self._lib_btn_remove = btn_remove

        order_row = QHBoxLayout()
        order_row.setSpacing(theme.gap_xs)
        btn_up = QPushButton('↑')
        btn_up.setStyleSheet(theme.secondary_btn_style())
        btn_up.setToolTip('Move library up')
        btn_up.clicked.connect(self._move_lib_up)
        order_row.addWidget(btn_up)
        self._lib_btn_up = btn_up

        btn_down = QPushButton('↓')
        btn_down.setStyleSheet(theme.secondary_btn_style())
        btn_down.setToolTip('Move library down')
        btn_down.clicked.connect(self._move_lib_down)
        order_row.addWidget(btn_down)
        self._lib_btn_down = btn_down
        btn_row.addLayout(order_row)

        self._insp_relative_btn.setStyleSheet(theme.secondary_btn_style())
        self._insp_slash_btn.setStyleSheet(theme.secondary_btn_style())
        self._insp_measure_btn.setStyleSheet(theme.secondary_btn_style())
        self._insp_evict_btn.setStyleSheet(theme.secondary_btn_style())
        self._register_theme_restyle('lib_buttons', self._restyle_lib_buttons)

        btn_row.addStretch()

        startup_lbl = QLabel('Startup')
        startup_lbl.setStyleSheet(theme.muted_label_style())
        btn_row.addWidget(startup_lbl)

        self._startup_combo = _FitComboBox()
        self._startup_combo.setMaximumWidth(theme.prefs_combo_w_major)
        self._startup_combo.setToolTip(
            'Select a collection to auto-select on next open.\n'
            'Populated from the current nav tree after each scan.'
        )
        self._startup_combo.currentTextChanged.connect(self._on_startup_combo_changed)
        btn_row.addWidget(self._startup_combo)

        layout.addLayout(btn_row)
        self._refresh_startup_combo()

        root.addWidget(content)
        return tab

    def _insert_lib_row(self, entry, row=None):
        if row is None:
            row = self._lib_table.rowCount()
        _was_blocked = self._lib_table.signalsBlocked()
        self._lib_table.blockSignals(True)
        self._lib_table.insertRow(row)

        # Col 0: Name — editable via double-click
        self._lib_table.setItem(row, 0, QTableWidgetItem(entry.get('name', '')))

        # Col 1: Path — editable via double-click (stretch column)
        _path_val = entry.get('path', '')
        path_item = QTableWidgetItem(_path_val)
        path_item.setToolTip(_path_val)
        self._lib_table.setItem(row, 1, path_item)

        # Col 2: Status — read-only health/count, filled by _apply_lib_status
        status_item = QTableWidgetItem()
        status_item.setFlags(status_item.flags() & ~(
            Qt.ItemFlag.ItemIsEditable if _PYSIDE6 else Qt.ItemIsEditable))
        status_item.setTextAlignment(_ALIGN_VC_C)
        self._lib_table.setItem(row, 2, status_item)
        self._apply_lib_status(row, entry)

        self._lib_table.blockSignals(_was_blocked)

    def _cloud_provider_roots(self):
        """Detected cloud-sync folder roots (normcased), cached once. Used to
        de-alarm a library that lives in a paused/offline cloud folder."""
        roots = getattr(self, '_cloud_roots_cache', None)
        if roots is None:
            try:
                from . import first_run
                roots = [os.path.normcase(os.path.normpath(p))
                         for _, p in first_run.detect_providers()]
            except Exception:
                roots = []
            self._cloud_roots_cache = roots
        return roots

    def _is_under_cloud_root(self, path: str) -> bool:
        if not path:
            return False
        p = os.path.normcase(os.path.normpath(path))
        for r in self._cloud_provider_roots():
            if r and _path_under(p, r):
                return True
        return False

    def _lib_on_demand(self, lib) -> bool:
        # Sync badges / prefetch / pull-queue eligibility care whether the
        # STORAGE is remote at all, not whether the freshness-check-skip opt-in
        # is on — use the unconditional _remote_backed(), not _on_demand().
        if lib is None:
            return False
        fn = getattr(lib, '_remote_backed', None)
        return bool(fn and fn())

    def _library_reachable(self, lib, cached: bool = False) -> bool:
        ce = getattr(lib, '_cache_enabled', None)
        if ce and ce():
            return lib.remote_reachable(cached=cached)
        return _isdir_no_hang(lib.root)

    def _compute_lib_status(self, entry):
        """(text, state) for a row's Status cell. Probes the filesystem
        (_isdir_no_hang can block ~2s on a dead mount) only for zero-count rows
        after a scan — a positive count already proves the root resolved, so
        healthy libs and the pre-scan pass never stat on the main thread. Count is
        the recursive folder total (nested libraries overlap). An existing-but-
        empty root under a cloud-sync folder reads as neutral 'Cloud'
        (paused/syncing); a missing root still reads 'Not found'."""
        if entry.get('name', '') in self._disabled_libs:
            return ('Disabled', 'muted', '')
        raw = entry.get('path', '')
        if not raw:
            return ('No path', 'warning', '')
        # Remote var unset on this machine → the library silently runs as LOCAL
        # (live scans, not cached) — no warning state, just a discoverable note.
        tip = ''
        remote = self._lib_effective_remote(entry)
        if _ondemand_cache_allowed() and entry.get('synced_cache_mode') and remote:
            from .libraries.base import leading_env_unset
            conflict = self._lib_cache_conflict(entry)
            if conflict:
                return ('Cache roots conflict', 'warning',
                        'On-demand caching is off for this library: {}. Fix the Remote '
                        'Source Root or the library Path.'.format(conflict))
            _unset = leading_env_unset(remote)
            if _unset:
                tip = ('Remote Source Root starts with ${0}, which is not set on '
                       'this machine, so SoulAssetLib reads this library from its local '
                       'folder (scans are not cached). Set ${0}, or clear the '
                       'Remote Source Root, to make this a synced library again.'
                       .format(_unset))
            elif entry.get('trust_cache_on_reload'):
                tip = ('Trust Cache on Reload is ON for this library — a plain '
                       'Reload won\'t check the NAS for changes. Right-click the '
                       'library in the nav tree to turn it off, or use Shift/'
                       'Ctrl-click Reload to force a real check.')
        if not getattr(self, '_lib_scan_done', False):
            return ('…', 'muted', tip or 'Waiting for the library scan to finish.')
        expanded = self._expand_path(raw)
        norm = os.path.normcase(os.path.normpath(expanded)) if expanded else ''
        count = self._folder_asset_count.get(norm, 0) if norm else 0
        if count:
            return ('{:,}'.format(count), 'success', tip)
        if not expanded or not _isdir_no_hang(expanded):
            return ('Not found', 'warning', tip)
        # Exists but empty: a cloud-synced root is likely paused/syncing, so read
        # it as neutral 'Cloud' rather than a bare '0'.
        if self._is_under_cloud_root(expanded):
            return ('Cloud', 'pending', tip)
        return ('0', 'muted', tip)

    def _apply_lib_status(self, row, entry=None):
        if row < 0 or row >= self._lib_table.rowCount():
            return
        item = self._lib_table.item(row, 2)
        if item is None:
            return
        if entry is None:
            if row >= len(self._user_libs):
                return
            entry = self._user_libs[row]
        text, state, tip = self._compute_lib_status(entry)
        item.setText(text)
        item.setToolTip(tip)
        item.setData(_LIB_STATUS_ROLE, state)
        item.setForeground(QColor(status_color(theme, state)))

    def _refresh_lib_status_column(self):
        if not hasattr(self, '_lib_table'):
            return
        _was_blocked = self._lib_table.signalsBlocked()
        self._lib_table.blockSignals(True)
        for row in range(self._lib_table.rowCount()):
            self._apply_lib_status(row)
        self._lib_table.blockSignals(_was_blocked)

    def _recolor_lib_status_column(self):
        """Re-apply status colors from each cell's cached state for a theme switch
        — no filesystem re-probe, unlike _refresh_lib_status_column."""
        if not hasattr(self, '_lib_table'):
            return
        _was_blocked = self._lib_table.signalsBlocked()
        self._lib_table.blockSignals(True)
        for row in range(self._lib_table.rowCount()):
            item = self._lib_table.item(row, 2)
            if item is not None:
                state = item.data(_LIB_STATUS_ROLE) or 'muted'
                item.setForeground(QColor(status_color(theme, state)))
        self._lib_table.blockSignals(_was_blocked)

    def _refresh_lib_table(self):
        prev_row = self._inspector_row if hasattr(self, '_inspector_row') else -1
        self._lib_table.blockSignals(True)
        self._lib_table.setRowCount(0)
        for entry in self._user_libs:
            self._insert_lib_row(entry)
        self._lib_table.blockSignals(False)
        if 0 <= prev_row < self._lib_table.rowCount():
            self._lib_table.setCurrentCell(prev_row, 0)
        elif hasattr(self, '_inspector_scroll'):
            self._inspector_row = -1
            self._insp_pane.setVisible(False)

    def _unique_lib_name(self, proposed: str, exclude_row: int = -1) -> str:
        # Library name is the cross-machine scan-cache key, so a collision would make two libraries share one cache file — keep names unique, suffixing on conflict.
        proposed = (str(proposed).strip() if proposed else '') or 'Library'
        existing = {e.get('name', '') for i, e in enumerate(self._user_libs) if i != exclude_row}
        if proposed not in existing:
            return proposed
        n = 2
        while '{} ({})'.format(proposed, n) in existing:
            n += 1
        return '{} ({})'.format(proposed, n)

    def _migrate_lib_name(self, old_name: str, new_name: str, exclude_row: int = -1) -> str:
        """Single choke point for a library rename: unique-name check plus
        migration of everything keyed by lib name (favorites, machine-local
        disabled flag, scan-cache file). Returns the (possibly suffixed) name;
        the caller writes it to the entry and saves the config."""
        new_name = self._unique_lib_name(new_name, exclude_row=exclude_row)
        if old_name and old_name != new_name:
            from .scan_cache import drop_cached_scan, rename_cached_scan
            if old_name in self._disabled_libs:
                rename_cached_scan(old_name, new_name, self._scan_cache_dir())
            else:
                drop_cached_scan(old_name, self._scan_cache_dir())
            # favorites + machine-local disabled flag are keyed by lib name — migrate or the next prune deletes them
            renamed = {((new_name if lib == old_name else lib), f, n)
                       for (lib, f, n) in self._favorites}
            if renamed != self._favorites:
                self._favorites = renamed
                self._save_favorites_state()
            if old_name in self._disabled_libs:
                self._disabled_libs.discard(old_name)
                self._disabled_libs.add(new_name)
                machine_config.set_library_disabled(old_name, False)
                machine_config.set_library_disabled(new_name, True)
            if old_name in self._skipped_dirs:
                machine_config.rename_skipped_dirs(old_name, new_name)
                self._refresh_skipped_dirs()
            usd_catalog.rename_cap_saves(old_name, new_name)
        return new_name

    def _mutate_lib_field(self, row: int, key: str, value) -> None:
        """Single write path for all library field changes — table and inspector alike."""
        if row < 0 or row >= len(self._user_libs):
            return
        if key == 'path' and (self._user_libs[row].get('variable') or 'use_relative_paths' in self._user_libs[row]):
            self._apply_library_path_settings(row, folder=self._expand_path(value))
            return
        if key in ('name', 'path', 'ignore', 'ignore_dirs', 'remote_root',
                   'synced_cache_mode', 'read_only', 'trust_cache_on_reload'):
            session_snapshot.invalidate(_USER_LIBS_FILE, {self._user_libs[row].get('name', '')})
        if key == 'name':
            old_name = self._user_libs[row].get('name', '')
            value = self._migrate_lib_name(old_name, value, exclude_row=row)
            self._user_libs[row][key] = value
            self._save_user_libs_config()
        else:
            self._user_libs[row][key] = value
            self._save_user_libs_config()
        # remote_root / synced_cache_mode change WHAT gets scanned, so force a rescan — they're no longer part of the cache identity (kept machine-neutral for cross-machine reuse).
        def _deferred_reload(force_rescan=False, refresh_combo=False):
            self._load_libraries(force=force_rescan)
            if refresh_combo:
                self._refresh_startup_combo()

        if key in ('ignore', 'ignore_dirs', 'remote_root', 'synced_cache_mode'):
            QTimer.singleShot(0, lambda: _deferred_reload(force_rescan=True))
        elif key == 'name':
            QTimer.singleShot(0, lambda: _deferred_reload(refresh_combo=True))
        elif key in ('path', 'read_only', 'trust_cache_on_reload'):
            # trust_cache_on_reload: rebuilds providers so the nav-tree menu's setChecked() (reads the provider, not this dict) isn't stale.
            QTimer.singleShot(0, _deferred_reload)
        elif key == 'auto_expand':
            self._apply_expand_map()
        self._refresh_lib_row(row)
        if row == getattr(self, '_inspector_row', -1) and key != 'notes':
            self._refresh_inspector_fields()

    def _refresh_lib_row(self, row: int) -> None:
        """Update the 3 display items for a single table row from _user_libs."""
        if row < 0 or row >= self._lib_table.rowCount() or row >= len(self._user_libs):
            return
        entry = self._user_libs[row]
        self._lib_table.blockSignals(True)
        t0 = self._lib_table.item(row, 0)
        if t0:
            t0.setText(entry.get('name', ''))
        t1 = self._lib_table.item(row, 1)
        if t1:
            _p = entry.get('path', '')
            t1.setText(_p)
            t1.setToolTip(_p)
        self._apply_lib_status(row, entry)
        self._lib_table.blockSignals(False)

    def _on_tree_expansion_state_changed(self, state_map: dict):
        cfg = machine_config.load()
        cfg['tree_expanded_state'] = dict(state_map)
        machine_config.save(cfg)

    def _expand_map(self) -> dict:
        return {lib.get('name', ''): lib.get('auto_expand', True)
                for lib in self._user_libs}

    def _apply_expand_map(self):
        """Rebuild the nav tree with current expand settings (no rescan)."""
        if self._all_entries:
            self._nav_tree.set_entries(self._all_entries, expand_map=self._expand_map(), favorites_keys=self._favorites,
                                   skipped_dirs=self._tree_skipped_dirs())
            self._refresh_startup_combo()
            self._refresh_collection_combo()

    def _toggle_lib_inspector(self) -> None:
        if self._inspector_row < 0 or not self._insp_pane.isVisible():
            return
        sizes = self._lib_splitter.sizes()
        if len(sizes) < 2:
            return
        if sizes[1] == 0:
            self._lib_insp_user_collapsed = False
            self._lib_splitter.setSizes([max(sizes[0], 1), self._lib_insp_saved_size])
        else:
            self._lib_insp_saved_size = sizes[1] or self._lib_insp_saved_size
            self._lib_insp_user_collapsed = True
            self._lib_splitter.setSizes([max(sizes[0], 1), 0])
        self._lib_splitter.handle(1).update()

    def _on_lib_cell_changed(self, row, col):
        if row >= len(self._user_libs):
            return
        item = self._lib_table.item(row, col)
        if item is None:
            return
        if col == 0:
            self._mutate_lib_field(row, 'name', item.text())
        elif col == 1:
            self._mutate_lib_field(row, 'path', item.text())
    def _defer_heavy_task(self, widget, func, *args, **kwargs):
        """Repaint `widget` now (so selection highlights land on the active
        frame), then run `func` next tick so heavy I/O doesn't freeze the UI
        mid-paint. The 0 ms timer can fire after _BrowserContent is torn down
        (pane close / dev reload) — both the repaint and the deferred call are
        guarded against dead C++ objects."""
        if widget is getattr(self, '_nav_tree', None):
            self._pending_startup_path = None
        try:
            widget.repaint()
        except RuntimeError:
            return
        tracks_view = (widget is getattr(self, '_nav_tree', None)
                       or widget is getattr(self, '_grid', None))
        revision = getattr(self, '_view_revision', 0)
        def _run():
            try:
                if tracks_view and revision != getattr(self, '_view_revision', 0):
                    return
                func(*args, **kwargs)
            except RuntimeError:
                pass
        QTimer.singleShot(0, _run)

    def _schedule_prefetch(self, entry):
        # B2: debounce so arrow-key scrubbing doesn't fire a pull per cell.
        if not self._prefetch_enabled:
            return
        self._prefetch_pending = entry
        self._prefetch_timer.start(350)

    def _fire_prefetch(self):
        if self._prefetch_pending is not None:
            self._start_prefetch(self._prefetch_pending)

    def _cancel_prefetch(self, wait: bool = False):
        w = self._prefetch_worker
        self._prefetch_worker = None
        if w is None:
            return
        with contextlib.suppress(Exception):
            w.finished.disconnect()
        w.cancel()
        with contextlib.suppress(Exception):
            self._preview.clear_prefetch_status()
        if wait:
            w.wait()
        else:
            # Non-blocking: let it unwind and self-delete (isFinished covers the already-done race).
            w.finished.connect(w.deleteLater)
            if w.isFinished():
                w.deleteLater()

    def _start_prefetch(self, entry):
        self._cancel_prefetch()
        # A gesture pull owns the NAS pipe (and the status line) — don't compete.
        if self._pull_worker is not None:
            return
        if entry is None or getattr(entry, 'asset_type', None) == 'folder':
            return
        # gate to on-demand libs so a plain lib on a stale mount never hits per-file lstat on the main thread
        if not self._lib_on_demand(getattr(entry, 'library', None)):
            return
        paths, total = self._loader.online_only_files([entry])
        if not paths:
            return
        from .asset_loader import _HydrateWorker
        worker = _HydrateWorker(paths, total, parent=self)
        self._prefetch_worker = worker

        def _progress(done, tot, e=entry, w=worker):
            if self._prefetch_worker is w:
                self._preview.set_prefetch_progress(e, done, tot)

        def _done(e=entry, w=worker):
            # Clear inside the guard — a stale queued finished must not wipe the new worker's status.
            if self._prefetch_worker is w:
                self._prefetch_worker = None
                self._preview.clear_prefetch_status()
            try:
                self._refresh_sync_after_load([e])
            except RuntimeError:
                pass
        worker.progress.connect(_progress)
        worker.finished.connect(_done)
        worker.finished.connect(worker.deleteLater)
        self._preview.set_prefetch_progress(entry, 0, total)
        worker.start()

    def _queue_nas_pull(self, targets, run):
        """True if the gesture was deferred behind a background NAS pull.
        *run* is the fully-captured wire-up (targets, renderer, flags bound at
        gesture time); it fires on the main thread once the files are local."""
        jobs = self._loader.missing_nas_jobs(targets)
        if not jobs:
            return False
        label = targets[0].name if len(targets) == 1 else '{} assets'.format(len(targets))
        self._pull_queue.append({'jobs': jobs, 'run': run, 'label': label})
        self._pump_pull_queue()
        return True

    def _pump_pull_queue(self):
        if self._pull_worker is not None or not self._pull_queue:
            self._show_pull_status()   # refresh '· N queued' / clear when idle
            return
        item = self._pull_queue.pop(0)
        from .asset_loader import _PullWorker
        worker = _PullWorker(item['jobs'], self._loader._pull_file, parent=self)
        self._pull_current = item
        self._pull_worker = worker
        self._pull_progress = (0, 0)

        def _progress(done, tot, w=worker):
            if self._pull_worker is w:
                self._pull_progress = (done, tot)
                self._show_pull_status()

        def _finished(w=worker, it=item):
            if self._pull_worker is not w:
                return   # cancelled/stale — _cancel_pull_queue already cleaned up
            self._pull_worker = None
            self._pull_current = None
            w.deleteLater()
            try:
                # Re-check every destination, not just the worker's failures — a
                # multi-entry gesture must not build entry 1 and abort on entry 2.
                missing = [l for _, l in it['jobs'] if not os.path.exists(l)]
                if missing:
                    with contextlib.suppress(Exception):
                        import hou
                        hou.ui.displayMessage(
                            "Can't load {} — {} file(s) could not be pulled from the remote.\n"
                            'Check the remote / cloud source connection and try again.'
                            .format(it['label'], len(missing)),
                            severity=hou.severityType.Warning, title='SoulAssetLib On-Demand Cache')
                else:
                    it['run']()
            finally:
                self._pump_pull_queue()   # a wire-up error must not stall the queued gestures behind it

        worker.progress.connect(_progress)
        worker.finished.connect(_finished)
        self._show_pull_status()
        worker.start()

    def _show_pull_status(self):
        item = self._pull_current
        if item is None:
            self._preview.set_pull_status(None)
            return
        done, total = self._pull_progress
        txt = 'Caching {}… {:.0f} / {:.0f} MB'.format(
            item['label'], done / 1048576.0, total / 1048576.0)
        if self._pull_queue:
            txt += ' · {} queued'.format(len(self._pull_queue))
        txt += ' · Esc cancels'
        self._preview.set_pull_status(txt)

    def _cancel_pull_queue(self, wait: bool = False):
        """One cancel kills everything: the in-flight copy aborts within one
        chunk (atomic — no partials), queued gestures are dropped, no wire-ups fire."""
        self._pull_queue = []
        self._pull_current = None
        w = self._pull_worker
        self._pull_worker = None
        with contextlib.suppress(Exception):
            self._preview.set_pull_status(None)
        if w is None:
            return
        w.cancel()
        if wait:
            w.wait()
        else:
            w.finished.connect(w.deleteLater)
            if w.isFinished():
                w.deleteLater()

    def _on_panel_on_top_toggled(self, *args):
        # Machine-local, same pattern as the trust-cloud-cache toggle.
        cfg = machine_config.load()
        cfg['panel_on_top'] = self._pref_on_top.isChecked()
        machine_config.save(cfg)
        self._apply_panel_on_top()

    def _on_prefetch_pref_changed(self, *args):
        # Machine-local — writes machine.json, NOT the synced app settings.
        enabled = self._pref_prefetch.isChecked()
        self._prefetch_enabled = enabled
        machine_config.set_prefetch_on_select(enabled)
        self._preview.set_prefetch_enabled(enabled)
        if not enabled:
            self._prefetch_timer.stop()
            self._cancel_prefetch()
        self._preview.refresh_sync_state()

    def _on_ondemand_machine_toggled(self, *args):
        # Machine-local opt-in — mirror first-run: write SOULASSETLIB_ONDEMAND_CACHE to machine.json + live env.
        val = '1' if self._ondemand_machine_chk.isChecked() else '0'
        cfg = machine_config.load()
        cfg['SOULASSETLIB_ONDEMAND_CACHE'] = val
        machine_config.save(cfg)
        machine_config.set_option('SOULASSETLIB_ONDEMAND_CACHE', val)
        self._load_libraries(force=True)
        if 0 <= self._inspector_row < len(self._user_libs):
            self._refresh_inspector_fields()

    def _on_trust_cloud_cache_toggled(self, *args):
        # Machine-local opt-in, same pattern as _on_ondemand_machine_toggled:
        # write SOULASSETLIB_TRUST_CLOUD_CACHE to machine.json + live env. Force-reload
        # so flipping it on/off takes effect immediately, not on next launch.
        val = '1' if self._trust_cloud_cache_chk.isChecked() else '0'
        cfg = machine_config.load()
        cfg['SOULASSETLIB_TRUST_CLOUD_CACHE'] = val
        machine_config.save(cfg)
        machine_config.set_option('SOULASSETLIB_TRUST_CLOUD_CACHE', val)
        self._load_libraries(force=True)

    def _should_prompt_ondemand(self) -> bool:
        # Joining machine: inherited synced-cache libs but made no per-machine decision (first-run never fired here).
        if machine_config.load().get('SOULASSETLIB_ONDEMAND_CACHE') is not None:
            return False
        if _ondemand_cache_allowed():
            return False
        return any(lib.get('synced_cache_mode') for lib in self._user_libs)

    def _prompt_ondemand_optin(self):
        if not self._should_prompt_ondemand():
            return
        import hou
        btn = hou.ui.displayMessage(
            'This machine has libraries set up for on-demand caching, but it is '
            'off here.\n\nEnable it to pull remote assets into a local cache as '
            'you use them, or leave it off if this machine already has the assets '
            'locally.\n\nYou can change this any time in Preferences → Caching.',
            buttons=('Enable On-Demand Caching', 'Leave It Off'),
            default_choice=0, close_choice=1, title='On-Demand Caching')
        enable = (btn == 0)
        val = '1' if enable else '0'
        cfg = machine_config.load()
        cfg['SOULASSETLIB_ONDEMAND_CACHE'] = val
        machine_config.save(cfg)
        machine_config.set_option('SOULASSETLIB_ONDEMAND_CACHE', val)
        chk = getattr(self, '_ondemand_machine_chk', None)
        if chk is not None:
            chk.blockSignals(True)
            chk.setChecked(enable)
            chk.blockSignals(False)
        if enable:
            self._load_libraries(force=True)
            if 0 <= self._inspector_row < len(self._user_libs):
                self._refresh_inspector_fields()

    def _on_lib_selection_changed(self, row, col, prev_row, prev_col):
        # Defer the heavy follow-up (notes disk flush + inspector rebuild) so
        # the selection repaints BOTH columns in one frame first — running it
        # inside this signal paints the clicked cell before the rest of the row.
        self._defer_heavy_task(self._lib_table, self._lib_selection_changed_impl, row, col, prev_row, prev_col)

    def _lib_selection_changed_impl(self, row, col, prev_row, prev_col):
        # The 0 ms timer can fire after _BrowserContent is torn down (dev
        # reload / pane close in the same turn) — touching a deleted C++ widget
        # raises RuntimeError. One probe guards the whole body (the inspector
        # widgets die together with the table).
        try:
            viewport = self._lib_table.viewport()
        except RuntimeError:
            return
        # Selection is fully committed by now (we're a tick past the signal) —
        # paint the whole row synchronously BEFORE the slow work below; a 0 ms
        # timer fires ahead of Qt's queued paint events, so without this the
        # notes flush + inspector refresh still land between two frames.
        viewport.repaint()
        # Flush any pending notes save for the row being left.
        if getattr(self, '_notes_save_timer', None) and self._notes_save_timer.isActive():
            self._notes_save_timer.stop()
            if 0 <= prev_row < len(self._user_libs):
                self._mutate_lib_field(prev_row, 'notes', self._insp_notes.toPlainText())
        if row < 0 or row >= len(self._user_libs):
            self._inspector_row = -1
            self._insp_pane.setVisible(False)
            return
        self._inspector_row = row
        self._refresh_inspector_fields()

    def _on_lib_item_selection_changed(self):
        if not self._lib_table.selectedItems() and self._lib_table.currentRow() < 0:
            self._inspector_row = -1
            self._insp_pane.setVisible(False)

    def _refresh_inspector_fields(self) -> None:
        row = self._inspector_row
        if row < 0 or row >= len(self._user_libs):
            self._insp_pane.setVisible(False)
            self._inspector_row = -1
            return
        entry = self._user_libs[row]
        self._insp_variable_edit.setText(entry.get('variable', ''))
        for w in (self._insp_readonly_chk, self._insp_expand_chk, self._insp_path_edit,
                  self._insp_ignore_chips, self._insp_ignore_dirs_chips, self._insp_notes,
                  self._insp_cache_chk, self._insp_remote_path_edit, self._insp_enabled_chk):
            w.blockSignals(True)
        self._insp_readonly_chk.setChecked(bool(entry.get('read_only', False)))
        self._insp_enabled_chk.setChecked(entry.get('name', '') not in self._disabled_libs)
        path = entry.get('path', '')
        self._insp_path_edit.setText(path)
        self._insp_path_edit.setToolTip(path)
        self._insp_path_edit.setCursorPosition(0)
        self._refresh_path_chooser(path)
        self._refresh_path_slash_button(path)
        self._refresh_path_form_button(path)
        self._insp_expand_chk.setChecked(entry.get('auto_expand', True))

        # On-demand caching is offered for every library — a user might keep
        # a read-only vendor library on a NAS. We only ever read the remote
        # source and write the local cache, so the read-only contract holds.
        cache_enabled = bool(entry.get('synced_cache_mode', False))
        is_cloud = self._is_under_cloud_root(self._expand_path(entry.get('path', '')))
        machine_on = _ondemand_cache_allowed()
        for w in (self._insp_cache_chk, self._lbl_remote_path,
                  self._insp_remote_path_edit, self._insp_remote_path_chooser):
            w.setVisible(not is_cloud)
        self._insp_cloud_label.setVisible(is_cloud)
        self._insp_cache_note.setVisible(not is_cloud and cache_enabled and not machine_on)
        self._cancel_measure_worker()
        self._insp_cache_size_label.setText('Local files: —')
        _show_cache_tools = not is_cloud and cache_enabled and machine_on
        for w in (self._insp_cache_size_label, self._insp_measure_btn, self._insp_evict_btn):
            w.setVisible(_show_cache_tools)
        self._insp_cache_chk.setChecked(cache_enabled)
        self._insp_cache_chk.setEnabled(machine_on)
        self._insp_cache_chk.setToolTip(
            'Enable local, on-demand caching/copying of assets from a remote root.'
            if machine_on else
            "On-demand caching is off on this machine — enable 'On-Demand Caching "
            "on This Machine' in Preferences.")
        remote_path = entry.get('remote_root', '')
        derived = '' if remote_path else self._lib_effective_remote(entry)
        conflict = self._lib_cache_conflict(entry) if cache_enabled else ''
        self._insp_remote_path_edit.setText(remote_path)
        self._insp_remote_path_edit.setPlaceholderText(derived)
        self._insp_remote_path_edit.setToolTip(
            'On-demand caching is off for this library: {}.'.format(conflict) if conflict else
            remote_path or
            ('Derived from $SOULASSETLIB_ASSETS_REMOTE: {} — set a path here to override.'.format(derived) if derived else
             'The master/remote location (e.g. NAS) to pull from — the library Path above is the local cache.'))
        self._insp_remote_path_edit.setCursorPosition(0)
        self._refresh_remote_path_chooser(remote_path or derived)

        self._insp_remote_path_edit.setEnabled(machine_on and cache_enabled)
        self._insp_remote_path_chooser.setEnabled(machine_on and cache_enabled)
        self._lbl_remote_path.setEnabled(machine_on and cache_enabled)

        self._insp_ignore_chips.set_text(entry.get('ignore', ''))
        self._insp_ignore_dirs_chips.set_text(entry.get('ignore_dirs', ''))
        self._insp_notes.setPlainText(entry.get('notes', ''))
        for w in (self._insp_readonly_chk, self._insp_expand_chk, self._insp_path_edit,
                  self._insp_ignore_chips, self._insp_ignore_dirs_chips, self._insp_notes,
                  self._insp_cache_chk, self._insp_remote_path_edit, self._insp_enabled_chk):
            w.blockSignals(False)
        self._insp_pane.setVisible(True)
        if hasattr(self, '_lib_splitter'):
            sizes = self._lib_splitter.sizes()
            if len(sizes) >= 2 and sizes[1] == 0 and not self._lib_insp_user_collapsed:
                self._lib_insp_saved_size = self._inspector_open_width()
                self._lib_splitter.setSizes([max(sizes[0], 1), self._lib_insp_saved_size])
            self._lib_splitter.handle(1).update()

    def _inspector_open_width(self) -> int:
        # Share of the Libraries-tab width, clamped to [functional min, natural].
        total = sum(self._lib_splitter.sizes()) or self._lib_splitter.width()
        if total <= 0:
            return self._insp_w_natural
        target = int(theme.libs_inspector_frac * total)
        return max(self._insp_w_floor, min(self._insp_w_natural, target))

    def _make_directory_chooser_button(self):
        try:
            import hou
            btn = hou.qt.FileChooserButton()
            btn.setFileChooserTitle('Select Library Folder')
            btn.setFileChooserFilter(hou.fileType.Directory)
            btn.setFileChooserMode(hou.fileChooserMode.Read)
            btn.fileSelected.connect(self._on_inspector_path_chosen)
            return btn
        except Exception:
            btn = QToolButton()
            btn.setText('...')
            btn.setToolTip('Select library folder')
            btn.clicked.connect(self._browse_inspector_path_fallback)
            return btn

    def _make_remote_directory_chooser_button(self):
        try:
            import hou
            btn = hou.qt.FileChooserButton()
            btn.setFileChooserTitle('Select Remote Source Folder')
            btn.setFileChooserFilter(hou.fileType.Directory)
            btn.setFileChooserMode(hou.fileChooserMode.Read)
            btn.fileSelected.connect(self._on_inspector_remote_path_chosen)
            return btn
        except Exception:
            btn = QToolButton()
            btn.setText('...')
            btn.setToolTip('Select remote source folder')
            btn.clicked.connect(self._browse_inspector_remote_path_fallback)
            return btn

    def _refresh_path_chooser(self, path: str) -> None:
        if not hasattr(self._insp_path_chooser, 'setFileChooserStartDirectory'):
            return
        expanded = self._expand_path(path)
        start_dir = expanded if os.path.isdir(expanded) else os.path.dirname(expanded)
        if start_dir:
            self._insp_path_chooser.setFileChooserStartDirectory(start_dir.replace('\\', '/'))
        if hasattr(self._insp_path_chooser, 'setFileChooserDefaultValue'):
            self._insp_path_chooser.setFileChooserDefaultValue(path)

    def _finish_inspector_path_edit(self) -> None:
        self._commit_inspector_path_edit()
        self._insp_path_edit.setCursorPosition(0)

    def _cancel_inspector_path_edit(self) -> None:
        if self._inspector_row < 0:
            return
        current = self._user_libs[self._inspector_row].get('path', '')
        self._insp_path_edit.setText(current)
        self._insp_path_edit.setToolTip(current)
        self._insp_path_edit.setCursorPosition(0)
        self._insp_path_edit.clearFocus()

    def _commit_inspector_path_edit(self) -> None:
        if self._inspector_row < 0:
            return
        updated = self._insp_path_edit.text().strip()
        current = self._user_libs[self._inspector_row].get('path', '')
        if updated and updated != current:
            self._mutate_lib_field(self._inspector_row, 'path', updated)
        else:
            self._insp_path_edit.setText(current)
            self._insp_path_edit.setToolTip(current)
            self._insp_path_edit.setCursorPosition(0)

    def _on_inspector_path_chosen(self, path: str) -> None:
        if self._inspector_row < 0 or not path:
            return
        self._mutate_lib_field(self._inspector_row, 'path', os.path.normpath(path))

    def _browse_inspector_path_fallback(self):
        if self._inspector_row < 0:
            return
        current = self._user_libs[self._inspector_row].get('path', '')
        path = QFileDialog.getExistingDirectory(self, 'Select Library Folder', current)
        if path:
            self._mutate_lib_field(self._inspector_row, 'path', os.path.normpath(path))

    def _refresh_path_slash_button(self, path: str) -> None:
        self._insp_slash_btn.setText(_path_slash_marker(path))

    def _toggle_path_slashes(self) -> None:
        if self._inspector_row < 0:
            return
        current = self._user_libs[self._inspector_row].get('path', '')
        updated = _toggle_path_slashes(current, self._insp_slash_btn.text())
        if updated != current:
            self._mutate_lib_field(self._inspector_row, 'path', updated)

    def _refresh_path_form_button(self, path: str) -> None:
        from .library_paths import relative
        row = getattr(self, '_inspector_row', -1)
        entry = self._user_libs[row] if 0 <= row < len(self._user_libs) else {'path': path}
        enabled = relative(entry)
        self._insp_relative_btn.setText('Use Absolute Path' if enabled else 'Use Relative Path')
        self._insp_relative_btn.setToolTip('Changes both saved library paths and paths used for new imports.')

    def _toggle_inspector_path_form(self) -> None:
        from .library_paths import relative
        row = self._inspector_row
        if row < 0:
            return
        entry = self._user_libs[row]
        self._apply_library_path_settings(row, use_relative=not relative(entry))

    def _edit_library_variable(self):
        row = self._inspector_row
        if row < 0:
            return
        text = self._insp_variable_edit.text().strip()
        if text == self._user_libs[row].get('variable', ''):
            return
        self._apply_library_path_settings(row, variable=text, use_relative=bool(text))

    def _apply_library_path_settings(self, row, variable=None, folder=None, use_relative=None):
        from . import library_paths
        entry = self._user_libs[row]
        previous_cfg = machine_config.load()
        try:
            updated, cfg = library_paths.configure(
                entry, entry.get('variable', '') if variable is None else variable,
                folder=folder, use_relative=use_relative, entries=self._user_libs)
            if not machine_config.save(cfg):
                raise OSError("Could not save this computer's library binding.")
            self._user_libs[row] = updated
            if not self._save_user_libs_config():
                self._user_libs[row] = entry
                machine_config.save(previous_cfg)
                raise OSError('Could not save library settings.')
            library_paths.install(self._user_libs, cfg)
            self._refresh_lib_row(row)
            self._refresh_inspector_fields()
            self._loader.set_path_roots(self._current_path_roots())
            QTimer.singleShot(0, self._load_libraries)
        except (ValueError, OSError) as exc:
            self._user_libs[row] = entry
            QMessageBox.warning(self, 'Library Paths', str(exc))
            self._refresh_inspector_fields()

    def _refresh_remote_path_chooser(self, path: str) -> None:
        if not hasattr(self._insp_remote_path_chooser, 'setFileChooserStartDirectory'):
            return
        expanded = self._expand_path(path)
        start_dir = expanded if _isdir_no_hang(expanded) else os.path.dirname(expanded)
        if start_dir:
            self._insp_remote_path_chooser.setFileChooserStartDirectory(start_dir.replace('\\', '/'))
        if hasattr(self._insp_remote_path_chooser, 'setFileChooserDefaultValue'):
            self._insp_remote_path_chooser.setFileChooserDefaultValue(path)

    def _finish_inspector_remote_path_edit(self) -> None:
        self._commit_inspector_remote_path_edit()
        self._insp_remote_path_edit.setCursorPosition(0)

    def _cancel_inspector_remote_path_edit(self) -> None:
        if self._inspector_row < 0:
            return
        current = self._user_libs[self._inspector_row].get('remote_root', '')
        self._insp_remote_path_edit.setText(current)
        self._insp_remote_path_edit.setToolTip(current)
        self._insp_remote_path_edit.setCursorPosition(0)
        self._insp_remote_path_edit.clearFocus()

    def _lib_effective_remote(self, lib) -> str:
        return effective_remote_root(self._expand_path(lib.get('path', '')),
                                     lib.get('remote_root', ''), self._expand_path)

    def _lib_cache_conflict(self, lib) -> str:
        return cache_roots_conflict(self._expand_path(lib.get('path', '')),
                                    self._expand_path(self._lib_effective_remote(lib)))

    def _set_inspector_remote(self, remote: str) -> bool:
        """Persist a new Remote Source Root unless it overlaps the library path;
        a rejected value is reverted in the field and the reason shown."""
        row = self._inspector_row
        lib = self._user_libs[row]
        conflict = cache_roots_conflict(self._expand_path(lib.get('path', '')),
                                        self._expand_path(remote))
        if conflict:
            self._refresh_inspector_fields()
            self._insp_remote_path_edit.setToolTip('Not saved: {}.'.format(conflict))
            import hou
            hou.ui.setStatusMessage('SoulAssetLib: Remote Source Root not saved — {}.'.format(conflict),
                                    severity=hou.severityType.Warning)
            return False
        self._mutate_lib_field(row, 'remote_root', remote)
        return True

    def _commit_inspector_remote_path_edit(self) -> None:
        if self._inspector_row < 0:
            return
        updated = self._insp_remote_path_edit.text().strip()
        current = self._user_libs[self._inspector_row].get('remote_root', '')
        if updated != current:
            self._set_inspector_remote(updated)
        else:
            self._insp_remote_path_edit.setText(current)
            self._insp_remote_path_edit.setToolTip(current)
            self._insp_remote_path_edit.setCursorPosition(0)

    def _on_inspector_remote_path_chosen(self, path: str) -> None:
        if self._inspector_row < 0 or not path:
            return
        self._set_inspector_remote(os.path.normpath(path))

    def _browse_inspector_remote_path_fallback(self):
        if self._inspector_row < 0:
            return
        current = self._user_libs[self._inspector_row].get('remote_root', '')
        path = QFileDialog.getExistingDirectory(self, 'Select Remote Source Folder', current)
        if path:
            self._set_inspector_remote(os.path.normpath(path))

    def _on_cache_chk_toggled(self, checked: bool) -> None:
        if self._inspector_row < 0:
            return
        self._mutate_lib_field(self._inspector_row, 'synced_cache_mode', checked)
        self._insp_remote_path_edit.setEnabled(checked)
        self._insp_remote_path_chooser.setEnabled(checked)
        self._lbl_remote_path.setEnabled(checked)
        # A derived $SOULASSETLIB_ASSETS_REMOTE remote counts — seeding the preset over it was B1's data-loss path.
        if (checked and not self._insp_remote_path_edit.text().strip()
                and not self._lib_effective_remote(self._user_libs[self._inspector_row])):
            import sys
            default_preset = "$HOME/Documents/Studio_Assets" if sys.platform != 'win32' else "$HOME/Studio_Assets"
            if self._set_inspector_remote(default_preset):
                self._insp_remote_path_edit.setText(default_preset)
                self._insp_remote_path_edit.setToolTip(default_preset)
                self._insp_remote_path_edit.setCursorPosition(0)

    def _on_measure_cache_clicked(self) -> None:
        row = self._inspector_row
        if row < 0 or row >= len(self._user_libs):
            return
        entry = self._user_libs[row]
        root = os.path.normpath(self._expand_path(entry.get('path', '')))
        if not os.path.isdir(root):
            self._insp_cache_size_label.setText('Local files: folder not found')
            return
        self._cancel_measure_worker()
        worker = _CacheSizeWorker(entry.get('name', ''), root, parent=self)
        worker.measured.connect(self._on_cache_size_measured)
        self._measure_worker = worker
        self._insp_cache_size_label.setText('Local files: measuring…')
        self._insp_measure_btn.setEnabled(False)
        worker.start()

    def _cancel_measure_worker(self) -> None:
        worker = getattr(self, '_measure_worker', None)
        if worker is not None:
            worker.cancel()
            worker.wait()
            self._measure_worker = None
        if hasattr(self, '_insp_measure_btn'):
            self._insp_measure_btn.setEnabled(True)

    def _on_cache_size_measured(self, lib_name, total, count) -> None:
        self._measure_worker = None
        self._insp_measure_btn.setEnabled(True)
        row = self._inspector_row
        # a completed walk can deliver after the user switched libraries — drop it
        current = self._user_libs[row].get('name', '') if 0 <= row < len(self._user_libs) else None
        if lib_name != current:
            return
        self._insp_cache_size_label.setText(
            'Local files: {} ({} file{})'.format(
                fs_utils.format_size(total), count, '' if count == 1 else 's'))

    def _on_enabled_chk_toggled(self, checked: bool) -> None:
        if self._inspector_row < 0 or self._inspector_row >= len(self._user_libs):
            return
        name = self._user_libs[self._inspector_row].get('name', '')
        if name:
            self._set_library_disabled(name, not checked)

    def _set_library_disabled(self, name: str, disabled: bool) -> None:
        self._set_libraries_disabled([name], disabled)

    def _set_libraries_disabled(self, names, disabled: bool) -> None:
        # Machine-local only — must NOT go through _mutate_lib_field, which writes
        # the synced user_libraries.json. This writes machine.json exclusively.
        names = [n for n in names if n]
        if not names:
            return
        for name in names:
            if disabled:
                self._disabled_libs.add(name)
            else:
                self._disabled_libs.discard(name)
            machine_config.set_library_disabled(name, disabled)
        self._clean_preview_hdas()
        self._load_libraries()
        self._refresh_lib_status_column()
        if 0 <= self._inspector_row < len(self._user_libs) \
                and self._user_libs[self._inspector_row].get('name', '') in names:
            self._refresh_inspector_fields()

    def _add_user_lib(self):
        path = QFileDialog.getExistingDirectory(self, 'Select Library Folder')
        if not path:
            return
        self._add_user_lib_from_path(path)

    def _open_polyhaven(self):
        from .polyhaven_ui import PolyHavenDialog
        dialog = getattr(self, '_polyhaven_dialog', None)
        if dialog is None:
            dialog = PolyHavenDialog(self)
            dialog.downloaded.connect(self._polyhaven_downloaded)
            if hasattr(dialog, 'download_and_import_requested'):
                dialog.download_and_import_requested.connect(self._polyhaven_download_and_import)
            self._polyhaven_dialog = dialog
        dialog.set_libraries(self._polyhaven_libraries(), current_folder=self._nav_tree.selected_folder_path(), user_libs=self._user_libs)
        if hasattr(dialog, 'apply_preferences'):
            dialog.apply_preferences(
                model_fmt=self._polyhaven_preferred_model_format,
                tex_res=self._polyhaven_preferred_tex_res,
                preferred_maps=self._polyhaven_preferred_maps,
            )
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _validate_polyhaven_destination(self, root):
        root = os.path.normcase(os.path.realpath(root))
        for entry in self._user_libs:
            existing = os.path.normcase(os.path.realpath(self._expand_path(entry.get('path', ''))))
            if _path_under(root, existing):
                return not entry.get('read_only', False) and entry.get('name') not in self._disabled_libs
            if _path_under(existing, root):
                return False  # A new parent library would duplicate an existing one.
        return not self._config_read_failed

    def _polyhaven_downloaded(self, root, folder):
        provider = self._provider_for_path(folder)
        if provider is not None:
            self._reload_library(provider, force=True)
            self._select_folder_after_reload(folder)
        else:
            self._load_libraries(force=True)

    def _polyhaven_download_and_import(self, root, folder, slug):
        self._polyhaven_downloaded(root, folder)
        if not slug:
            return
        norm_slug = slug.lower()
        target = None
        for entry in (self._all_entries or ()):
            if getattr(entry, 'asset_type', None) == 'folder':
                continue
            mf = os.path.basename((entry.metadata or {}).get('file', '') or '').lower()
            ename = (getattr(entry, 'name', '') or '').lower().replace(' ', '_')
            if norm_slug in mf or ename == norm_slug:
                target = entry
                break
        if target is not None:
            self._on_load_requested(target)

    def _polyhaven_libraries(self):
        from . import library_paths
        return [(entry['name'], library_paths.root(entry)) for entry in self._user_libs
                if entry.get('name') not in self._disabled_libs
                and not entry.get('read_only', False) and library_paths.root(entry)]

    def _ensure_substance_watcher(self):
        watcher = getattr(self, '_substance_watcher', None)
        if watcher is None:
            from .substance_watcher import SubstanceDownloadWatcher
            watcher = SubstanceDownloadWatcher(self)
            watcher.watch_state_changed.connect(self._on_substance_watch_state)
            watcher.processing_started.connect(self._on_substance_processing)
            watcher.assets_imported.connect(self._on_substance_imported)
            watcher.import_error.connect(self._on_substance_error)
            self._substance_watcher = watcher
        return watcher

    def _substance_resolve_target(self, configured: str) -> str:
        raw = str(configured or '').strip()
        if not raw:
            return ''
        expanded = self._expand_library_var(raw)
        if expanded == raw:
            expanded = self._expand_path(raw)
        return os.path.abspath(expanded) if expanded else ''

    def _substance_watcher_prefs(self) -> dict:
        return {
            'substance_watch_dir': self._substance_resolve_target(self._substance_watch_dir),
            'substance_models_dir': self._substance_resolve_target(self._substance_models_dir),
            'substance_textures_dir': self._substance_resolve_target(self._substance_textures_dir),
            'substance_hdris_dir': self._substance_resolve_target(self._substance_hdris_dir),
            'substance_preferred_maps': list(getattr(self, '_substance_preferred_maps', ()) or ()),
            'substance_delete_archive': bool(getattr(self, '_substance_delete_archive', False)),
        }

    def _substance_fallback_dir(self) -> str:
        libs = self._polyhaven_libraries()
        writable_roots = [os.path.normcase(os.path.realpath(r)) for _n, r in libs if r]
        cur_folder = self._nav_tree.selected_folder_path()
        if cur_folder and os.path.isdir(cur_folder):
            cur_norm = os.path.normcase(os.path.realpath(cur_folder))
            for root_norm in writable_roots:
                if _path_under(cur_norm, root_norm):
                    return cur_folder
        for _n, root in libs:
            if root and os.path.isdir(root):
                return root
        return ''

    def _open_substance_site(self):
        import webbrowser
        from .substance_watcher import SUBSTANCE_ASSETS_URL
        webbrowser.open(SUBSTANCE_ASSETS_URL)

    def _start_substance_watch(self):
        watcher = self._ensure_substance_watcher()
        if hasattr(self, '_tabs') and self._tabs is not None:
            self._tabs.setCurrentIndex(0)
        self._open_substance_site()
        if watcher.is_watching():
            return
        ok, msg = watcher.start(self._substance_watcher_prefs, self._substance_fallback_dir)
        if not ok:
            if hasattr(self, '_substance_watch_dot') and self._substance_watch_dot is not None:
                self._substance_watch_dot.setStyleSheet(
                    f'color: {theme.status_error}; background: transparent; border: none; font-weight: bold;'
                )
            if hasattr(self, '_substance_watch_label') and self._substance_watch_label is not None:
                self._substance_watch_label.setText(msg)
            if hasattr(self, '_substance_watch_bar') and self._substance_watch_bar is not None:
                self._substance_watch_bar.setVisible(True)
            self._scan_status.setText(msg)

    def _toggle_substance_watch(self):
        watcher = self._ensure_substance_watcher()
        if watcher.is_watching():
            self._stop_substance_watch()
            return
        self._start_substance_watch()

    def _stop_substance_watch(self):
        watcher = getattr(self, '_substance_watcher', None)
        if watcher is not None and watcher.is_watching():
            watcher.stop()
        else:
            self._nav_tree.set_substance_watching(False)
            if hasattr(self, '_substance_watch_bar') and self._substance_watch_bar is not None:
                self._substance_watch_bar.setVisible(False)

    def _on_substance_watch_state(self, watching: bool, message: str):
        self._nav_tree.set_substance_watching(watching)
        if hasattr(self, '_substance_watch_dot') and self._substance_watch_dot is not None:
            dot_col = theme.accent if watching else theme.status_error
            self._substance_watch_dot.setStyleSheet(
                f'color: {dot_col}; background: transparent; border: none; font-weight: bold;'
            )
        if hasattr(self, '_substance_watch_bar') and self._substance_watch_bar is not None:
            self._substance_watch_bar.setVisible(bool(watching))
        if hasattr(self, '_substance_watch_label') and self._substance_watch_label is not None and message:
            self._substance_watch_label.setText(message)
        if not watching and message:
            self._scan_status.setText(message)

    def _on_substance_processing(self, filename: str):
        if not filename:
            return
        msg = f'Importing {filename}...'
        if hasattr(self, '_substance_watch_label') and self._substance_watch_label is not None:
            self._substance_watch_label.setText(msg)
        self._scan_status.setText(msg)

    def _on_substance_imported(self, result: dict):
        label = (result or {}).get('label') or 'Substance assets'
        dest_dirs = (result or {}).get('dest_dirs') or []
        imported_files = (result or {}).get('imported') or []
        if imported_files:
            pending = getattr(self, '_pending_substance_thumb_paths', None)
            if pending is None:
                pending = set()
                self._pending_substance_thumb_paths = pending
            for p in imported_files:
                if p:
                    pending.add(os.path.normcase(os.path.abspath(p)))
        if hasattr(self, '_substance_watch_label') and self._substance_watch_label is not None:
            self._substance_watch_label.setText(f'Imported {label} — continuing to watch Downloads...')
        self._scan_status.setText(f'Substance imported: {label}')

        reloaded_names: set[str] = set()
        reloaded_any = False
        for folder in dest_dirs:
            if not folder:
                continue
            provider = self._provider_for_path(folder)
            if provider is not None:
                pname = getattr(provider, 'name', '') or str(id(provider))
                if pname not in reloaded_names:
                    reloaded_names.add(pname)
                    self._reload_library(provider, force=True)
                    reloaded_any = True
        if not reloaded_any and dest_dirs:
            self._load_libraries(force=True)

    def _on_substance_error(self, reason: str):
        if not reason:
            return
        print(f'SoulAssetLib Substance: {reason}')
        if hasattr(self, '_substance_watch_dot') and self._substance_watch_dot is not None:
            self._substance_watch_dot.setStyleSheet(
                f'color: {theme.status_error}; background: transparent; border: none; font-weight: bold;'
            )
        if hasattr(self, '_substance_watch_label') and self._substance_watch_label is not None:
            self._substance_watch_label.setText(reason)
        if hasattr(self, '_substance_watch_bar') and self._substance_watch_bar is not None:
            self._substance_watch_bar.setVisible(True)
        self._scan_status.setText(reason)

    def _on_sbsar_edit_requested(self, entry):
        if entry is None or getattr(entry, 'asset_type', None) != 'sbsar':
            return
        from .sbsar_editor import SbsarEditorDialog
        dlg = getattr(self, '_sbsar_editor', None)
        if dlg is None:
            dlg = SbsarEditorDialog(self, default_maps=getattr(self, '_substance_preferred_maps', ()))
            dlg.bake_requested.connect(self._on_sbsar_bake_requested)
            self._sbsar_editor = dlg
        else:
            dlg.set_default_maps(getattr(self, '_substance_preferred_maps', ()))
            dlg.restyle_theme()
        dlg.open_entry(entry)
        dlg.showMaximized()
        dlg.raise_()
        dlg.activateWindow()

    def _on_sbsar_bake_requested(self, entry, opts: dict):
        sbsar_path = str(((getattr(entry, 'metadata', None) or {}).get('file') or '')).strip()
        dlg = getattr(self, '_sbsar_editor', None)
        if not sbsar_path or not os.path.isfile(sbsar_path):
            self._preview.set_sbsar_bake_busy(False, 'SBSAR source file not found.')
            if dlg is not None:
                dlg.set_bake_busy(False, 'SBSAR source file not found.')
            return
        dest_dir = os.path.dirname(sbsar_path)
        res = str((opts or {}).get('resolution') or '2K').strip().upper()
        maps = (opts or {}).get('maps') or getattr(self, '_substance_preferred_maps', ())
        parm_overrides = dict((opts or {}).get('parm_overrides') or {})
        variant_suffix = str((opts or {}).get('variant') or '').strip()
        bname = os.path.basename(sbsar_path)
        self._preview.set_sbsar_bake_busy(True, f'Baking {bname} ({res})...')
        if dlg is not None:
            dlg.set_bake_busy(True, f'Baking {bname} ({res})...')
        self._scan_status.setText(f'Baking texture maps from {bname} ({res})...')

        def _worker():
            baked = []
            err = ''
            try:
                from .substance_watcher import bake_sbsar_into_folder
                baked = bake_sbsar_into_folder(
                    sbsar_path,
                    dest_dir,
                    preferred_res=res,
                    preferred_maps=maps,
                    parm_overrides=parm_overrides or None,
                    variant_suffix=variant_suffix,
                )
            except Exception as exc:
                err = str(exc)
            if not getattr(self, '_workers_stopped', False):
                self._sbsar_bake_done.emit(sbsar_path, baked, err)

        import threading
        threading.Thread(target=_worker, daemon=True, name='sal-sbsar-bake').start()

    def _on_sbsar_bake_finished(self, sbsar_path: str, baked_files, err: str):
        files = [p for p in (baked_files or ()) if p]
        dlg = getattr(self, '_sbsar_editor', None)
        if err:
            self._preview.set_sbsar_bake_busy(False, f'Bake failed: {err}')
            if dlg is not None:
                dlg.set_bake_busy(False, f'Bake failed: {err}')
            self._scan_status.setText(f'SBSAR bake failed: {err}')
            return
        if not files:
            self._preview.set_sbsar_bake_busy(False, 'No texture maps produced.')
            if dlg is not None:
                dlg.set_bake_busy(False, 'No texture maps produced.')
            self._scan_status.setText('SBSAR bake produced no texture maps.')
            return
        pending = getattr(self, '_pending_substance_thumb_paths', None)
        if pending is None:
            pending = set()
            self._pending_substance_thumb_paths = pending
        for p in files:
            pending.add(os.path.normcase(os.path.abspath(p)))
        bname = os.path.basename(sbsar_path)
        msg = f'Baked {len(files)} map(s) from {bname}.'
        self._preview.set_sbsar_bake_busy(False, msg)
        if dlg is not None:
            dlg.set_bake_busy(False, msg)
        self._scan_status.setText(msg)
        dest_dir = os.path.dirname(sbsar_path)
        provider = self._provider_for_path(dest_dir)
        if provider is not None:
            self._reload_library(provider, force=True)
        else:
            self._load_libraries(force=True)

    def _add_user_lib_from_path(self, path: str):
        """Register a folder as a new user library (used by both dialog and drag & drop)."""
        path = os.path.normpath(path)
        resolved = os.path.normcase(os.path.normpath(self._expand_path(path)))
        clash = []
        for e in self._user_libs:
            ex = os.path.normcase(os.path.normpath(self._expand_path(e.get('path', ''))))
            if ex == resolved:
                return  # already registered — silent no-op
            if _paths_overlap(resolved, ex):
                clash.append(e.get('name', '') or ex)
        if clash:
            QMessageBox.warning(
                self, 'Overlapping Library',
                f'"{os.path.basename(path) or path}" overlaps an existing library '
                f'({", ".join(clash)}).\n\nNested libraries list every asset twice — '
                'add the folders separately, or remove the overlapping one first.')
            return
        libs_before = [dict(e) for e in self._user_libs]
        favs_before = set(self._favorites)
        name = self._unique_lib_name(os.path.basename(path) or path)
        entry = {'name': name, 'path': path.replace('\\', '/'), 'notes': '',
                 'read_only': False, 'use_relative_paths': False}
        self._user_libs.append(entry)
        self._insert_lib_row(entry)
        self._save_user_libs_config()
        self._load_libraries()
        self._push_lib_config_undo(libs_before, favs_before, 'Add library')
        self._lib_table.setCurrentCell(self._lib_table.rowCount() - 1, 0)

    def _show_welcome(self):
        """Open (or re-focus) the non-modal first-run welcome dialog."""
        from . import first_run
        existing = getattr(self, '_welcome', None)
        if existing is not None:
            try:
                existing.setStyleSheet(self._build_theme_qss())
                existing.raise_()
                existing.activateWindow()
                return
            except RuntimeError:
                pass
        from .asset_root import preferred_variable, resolved_root
        base = resolved_root(preferred_variable())
        self._welcome = first_run.WelcomeDialog(
            self._apply_first_run, existing_base=base, first_run=self._first_run,
            existing_roots=[self._expand_path(e.get('path', ''))
                            for e in self._user_libs])
        self._welcome.setStyleSheet(self._build_theme_qss())
        self._welcome.show()
        self._welcome.raise_()
        self._welcome.activateWindow()

    def _apply_first_run(self, base, remote, selections, variable=None):
        """Add paths first; library variables are an explicit later choice."""
        base = os.path.normpath(self._expand_path(base))
        remote = os.path.normpath(self._expand_path(remote)) if remote else ''
        if remote and cache_roots_conflict(base, remote):
            return False
        before = [dict(e) for e in self._user_libs]
        favs = set(self._favorites)
        existing = [os.path.normcase(os.path.normpath(self._expand_path(e.get('path', '')))) for e in before]
        if remote:
            cfg = machine_config.load()
            cfg['SOULASSETLIB_ONDEMAND_CACHE'] = '1'
            if not machine_config.save(cfg):
                return False
            machine_config.set_option('SOULASSETLIB_ONDEMAND_CACHE', '1')
        for selection in selections:
            source = os.path.normpath(selection.get('path', ''))
            local = os.path.join(base, os.path.relpath(source, remote)) if remote else source
            if any(_paths_overlap(os.path.normcase(local), other) for other in existing):
                continue
            entry = {'name': self._unique_lib_name(os.path.basename(source) or source),
                     'path': local.replace('\\', '/'), 'notes': '',
                     'use_relative_paths': False, 'read_only': bool(selection.get('read_only', False))}
            if remote:
                entry.update(synced_cache_mode=True, remote_root=source.replace('\\', '/'))
            self._user_libs.append(entry)
            existing.append(os.path.normcase(local))
        self._first_run = False
        self._save_user_libs_config()
        self._refresh_lib_table()
        self._clean_preview_hdas()
        self._load_libraries()
        if self._user_libs != before:
            self._push_lib_config_undo(before, favs, 'First-run setup')
        return True

    def _on_asset_root_changed(self, variable, rename=False):
        return  # Legacy callback; library settings own variable configuration.

    def _remove_user_lib(self):
        rows = sorted({i.row() for i in self._lib_table.selectionModel().selectedRows()})
        if not rows and self._lib_table.currentRow() >= 0:
            rows = [self._lib_table.currentRow()]
        self._remove_user_lib_rows(rows)

    def _on_lib_table_context_menu(self, pos):
        """Right-click menu for the libraries table.

        Acts on the full row selection when the clicked row is part of it;
        a click outside the selection re-targets to that row alone. On empty
        space → Add a new one.
        """
        row = self._lib_table.rowAt(pos.y())
        menu = QMenu(self._lib_table)
        if row >= 0:
            sel_rows = sorted({i.row() for i in self._lib_table.selectionModel().selectedRows()})
            if row not in sel_rows:
                self._lib_table.setCurrentCell(row, 0)
                sel_rows = [row]
            entries = [self._user_libs[r] for r in sel_rows if 0 <= r < len(self._user_libs)]
            multi = len(sel_rows) > 1
            if not multi:
                folder = self._expand_path((entries[0] if entries else {}).get('path', ''))
                if folder and os.path.isdir(folder):
                    act_open = menu.addAction('Open Folder in Explorer')
                    act_open.triggered.connect(
                        lambda _=False, p=folder: _reveal_in_file_manager(p))
            names = [e.get('name', '') for e in entries if e.get('name', '')]
            on_names  = [n for n in names if n not in self._disabled_libs]
            off_names = [n for n in names if n in self._disabled_libs]
            if on_names:
                act = menu.addAction('Disable on This Machine'
                                     + (f' ({len(on_names)})' if multi else ''))
                act.triggered.connect(
                    lambda _=False, ns=on_names: self._set_libraries_disabled(ns, True))
            if off_names:
                act = menu.addAction('Enable on This Machine'
                                     + (f' ({len(off_names)})' if multi else ''))
                act.triggered.connect(
                    lambda _=False, ns=off_names: self._set_libraries_disabled(ns, False))
            act_remove = menu.addAction(
                f'Remove {len(sel_rows)} Libraries' if multi else 'Remove Library')
            act_remove.triggered.connect(
                lambda _=False, rs=list(sel_rows): self._remove_user_lib_rows(rs))
        else:
            act_add = menu.addAction('Add Library...')
            act_add.triggered.connect(self._add_user_lib)
        global_pos = self._lib_table.viewport().mapToGlobal(pos)
        (menu.exec if _PYSIDE6 else menu.exec_)(global_pos)

    def _remove_user_lib_by_name(self, name: str):
        """Remove a library by its display name (called from nav tree context menu)."""
        for row, entry in enumerate(self._user_libs):
            if entry.get('name') == name:
                self._remove_user_lib_at_row(row)
                return

    def _remove_user_lib_at_row(self, row: int):
        self._remove_user_lib_rows([row])

    def _remove_user_lib_rows(self, rows):
        rows = sorted({r for r in rows if 0 <= r < len(self._user_libs)}, reverse=True)
        if not rows:
            return
        libs_before = [dict(e) for e in self._user_libs]
        favs_before = set(self._favorites)
        removed = [self._user_libs.pop(r) for r in rows]
        self._inspector_row = -1
        self._refresh_lib_table()
        self._save_user_libs_config()
        from .scan_cache import drop_cached_scan
        favs_changed = False
        for entry in removed:
            session_snapshot.invalidate(_USER_LIBS_FILE, {entry.get('name', '')})
            drop_cached_scan(entry.get('name', ''), self._scan_cache_dir())
            favs_changed = self._drop_favorites_for_library(entry.get('name', '')) or favs_changed
            machine_config.drop_skipped_dirs(entry.get('name', ''))
        if favs_changed:
            self._save_favorites_state()
        self._clean_preview_hdas()
        self._load_libraries()
        self._push_lib_config_undo(
            libs_before, favs_before,
            'Remove library' if len(rows) == 1 else 'Remove {} libraries'.format(len(rows)))
        if self._lib_table.rowCount() > 0:
            self._lib_table.setCurrentCell(min(rows[-1], self._lib_table.rowCount() - 1), 0)
        else:
            self._insp_pane.setVisible(False)

    def _move_lib_up(self):
        row = self._lib_table.currentRow()
        if row <= 0:
            return
        libs_before = [dict(e) for e in self._user_libs]
        favs_before = set(self._favorites)
        self._user_libs.insert(row - 1, self._user_libs.pop(row))
        self._refresh_lib_table()
        self._lib_table.setCurrentCell(row - 1, 1)
        self._save_user_libs_config()
        self._load_libraries()
        self._push_lib_config_undo(libs_before, favs_before, 'Reorder library')

    def _move_lib_down(self):
        row = self._lib_table.currentRow()
        if row < 0 or row >= self._lib_table.rowCount() - 1:
            return
        libs_before = [dict(e) for e in self._user_libs]
        favs_before = set(self._favorites)
        self._user_libs.insert(row + 1, self._user_libs.pop(row))
        self._refresh_lib_table()
        self._lib_table.setCurrentCell(row + 1, 1)
        self._save_user_libs_config()
        self._load_libraries()
        self._push_lib_config_undo(libs_before, favs_before, 'Reorder library')

    def _on_lib_row_moved(self, from_row, to_row):
        if from_row == to_row or from_row < 0:
            return
        libs_before = [dict(e) for e in self._user_libs]
        favs_before = set(self._favorites)
        lib = self._user_libs.pop(from_row)
        self._user_libs.insert(to_row, lib)
        self._refresh_lib_table()
        self._lib_table.setCurrentCell(to_row, 1)
        self._save_user_libs_config()
        self._load_libraries()
        self._push_lib_config_undo(libs_before, favs_before, 'Reorder library')

    def _push_lib_config_undo(self, libs_before, favs_before, label):
        from .undo_commands import LibraryConfigCommand
        self._undo_stack.push(LibraryConfigCommand(
            self, libs_before, [dict(e) for e in self._user_libs],
            favs_before, set(self._favorites), label))

    def _get_context_save_dir(self, nodes):
        """Determine the configured context save directory for the given nodes.
        Context categories:
          - Shader / Material level: _shader_networks_save_dir (fallback _materials_save_dir)
          - OBJ level: _obj_networks_save_dir
          - General / other networks: _general_networks_save_dir
        """
        import hou
        from soul_pipeline.material_networks import is_material_selection

        def _is_shader_node(n):
            if n is None:
                return False
            try:
                cat = n.type().category().name()
                if cat in ('Vop', 'Shop', 'VopNet'):
                    return True
                parent = n.parent()
                if parent and (parent.path() == '/mat' or parent.type().category().name() in ('Vop', 'Shop', 'VopNet')):
                    return True
            except Exception:
                pass
            return False

        def _is_obj_node(n):
            if n is None:
                return False
            try:
                cat = n.type().category().name()
                if cat == 'Object':
                    return True
                parent = n.parent()
                if parent and parent.path() == '/obj':
                    return True
            except Exception:
                pass
            return False

        # 1. Shader context
        if is_material_selection(nodes) or any(_is_shader_node(n) for n in nodes):
            d = (getattr(self, '_shader_networks_save_dir', '') or
                 getattr(self, '_materials_save_dir', '')).strip()
            if d:
                return self._expand_library_var(d).strip()

        # 2. OBJ context
        if any(_is_obj_node(n) for n in nodes):
            d = getattr(self, '_obj_networks_save_dir', '').strip()
            if d:
                return self._expand_library_var(d).strip()

        # 3. General context
        d = getattr(self, '_general_networks_save_dir', '').strip()
        if d:
            return self._expand_library_var(d).strip()

        return None

    def _on_save_asset(self, node=None):
        import hou
        if node is not None:
            if isinstance(node, (list, tuple, set)):
                selected = [n for n in node if n is not None]
            else:
                selected = [node]
        else:
            selected = list(hou.selectedNodes())
        if not selected:
            hou.ui.displayMessage(
                'Select one or more nodes first.',
                severity=hou.severityType.Warning,
            )
            return

        target_folder = self._get_context_save_dir(selected)
        if not target_folder:
            target_folder = self._get_nav_folder()
        if not target_folder:
            from .library_folder_dialog import pick_library_folder
            chosen = pick_library_folder(
                self,
                self._user_libs,
                title='Select Destination Folder',
                prompt='Choose a library folder to save asset into:'
            )
            if not chosen:
                return
            target_folder = self._expand_library_var(chosen).strip()
        if target_folder and not os.path.exists(target_folder):
            try:
                os.makedirs(target_folder, exist_ok=True)
            except Exception:
                pass
        self._save_dragged_networks(list(selected), target_folder)

    def _on_update_asset(self, node=None):
        """Update selected node or shader network instance to latest library definition while preserving parameter values."""
        import hou
        if node is not None:
            if isinstance(node, (list, tuple, set)):
                nodes = [n for n in node if n is not None]
            else:
                nodes = [node]
        else:
            nodes = list(hou.selectedNodes())

        if not nodes:
            if hasattr(hou, 'ui') and hasattr(hou.ui, 'displayMessage'):
                hou.ui.displayMessage(
                    'Select one or more nodes to update.',
                    severity=hou.severityType.Warning,
                )
            return

        with hou.undos.group('SoulAssetLib: Update Asset'):
            updated_count = 0
            for n in nodes:
                try:
                    if self._update_single_node_asset(n):
                        updated_count += 1
                except Exception as exc:
                    if hasattr(hou, 'ui') and hasattr(hou.ui, 'displayMessage'):
                        hou.ui.displayMessage(
                            f"Failed to update asset '{n.name()}':\n{exc}",
                            severity=hou.severityType.Error,
                        )
            if updated_count > 0:
                if hasattr(hou, 'ui') and hasattr(hou.ui, 'setStatusMessage'):
                    hou.ui.setStatusMessage(
                        f"Updated {updated_count} asset node(s).",
                        severity=hou.severityType.Message,
                    )

    @staticmethod
    def _extract_node_parm_state(node):
        """Capture parameter values, ramps, and expressions so they survive structure updates."""
        import hou
        state = {}
        for p in node.parms():
            try:
                ptype = p.parmTemplate().type()
                pname = p.name()
                if ptype == hou.parmTemplateType.Ramp:
                    try:
                        state[pname] = ('ramp', p.evalAsRamp())
                    except Exception:
                        pass
                elif ptype == hou.parmTemplateType.String:
                    try:
                        val = p.unexpandedString()
                    except Exception:
                        val = p.evalAsString()
                    state[pname] = ('str', val)
                else:
                    try:
                        expr = p.expression()
                        lang = p.expressionLanguage()
                        state[pname] = ('expr', expr, lang)
                    except Exception:
                        state[pname] = ('val', p.eval())
            except Exception:
                pass
        return state

    @staticmethod
    def _restore_node_parm_state(node, state):
        """Restore parameter values, ramps, and expressions on *node* where matching."""
        for pname, item in state.items():
            p = node.parm(pname)
            if p is None or p.isLocked():
                continue
            kind = item[0]
            try:
                if kind == 'ramp':
                    p.set(item[1])
                elif kind == 'expr':
                    p.setExpression(item[1], language=item[2])
                elif kind in ('str', 'val'):
                    p.deleteAllKeyframes()
                    p.set(item[1])
            except Exception:
                pass

    @staticmethod
    def _is_uber_shader_node(node):
        """Check if *node* is an OpenPBR/MaterialX Uber shader subnet."""
        uber_parm_names = {'base_color_file', 'basecolor_texture', 'roughness_texture',
                           'roughness_file', 'normal_texture', 'normal_file', 'metalness_texture'}
        node_parms = {p.name() for p in node.parms()}
        if len(node_parms.intersection(uber_parm_names)) >= 1:
            return True
        for c in node.children():
            if c.type().name() in ('mtlxopen_pbr_surface', 'mtlxstandard_surface'):
                return True
        return False

    def _resolve_node_asset_path(self, node):
        """Return the resolved library asset path for *node* if found, or ''."""
        p = node.userData('soul_asset_path')
        if p:
            expanded = self._expand_path(p)
            if os.path.isfile(expanded):
                return os.path.normpath(expanded)

        n_name = node.name()
        for e in self._all_entries:
            if getattr(e, 'asset_type', '') in ('material', 'node_tree', 'pbr'):
                from .fs_utils import safe_stem
                if e.name == n_name or safe_stem(e.name) == n_name:
                    f = (e.metadata or {}).get('file', '')
                    if f and os.path.isfile(self._expand_path(f)):
                        return os.path.normpath(self._expand_path(f))
        return ''

    def _update_single_node_asset(self, node):
        import hou
        # 1. HDA check
        definition = node.type().definition()
        if definition is not None:
            asset_path = node.userData('soul_asset_path') or ''
            hda_file = asset_path if asset_path and os.path.isfile(asset_path) else definition.libraryFilePath()
            if hda_file and os.path.isfile(hda_file):
                try:
                    hou.hda.installFile(hda_file, force_use_assets=True)
                except Exception:
                    pass
            try:
                node.matchCurrentDefinition()
                if hasattr(hou, 'ui') and hasattr(hou.ui, 'setStatusMessage'):
                    hou.ui.setStatusMessage(
                        f"Updated HDA '{node.name()}' to latest definition.",
                        severity=hou.severityType.Message,
                    )
                return True
            except Exception as e:
                raise RuntimeError(f"Could not update HDA definition: {e}")

        # 2. Shader Network / Subnet check
        if not node.isNetwork() and not bool(node.children()) and node.type().name() not in ('subnet', 'materialbuilder', 'vopmaterial'):
            raise ValueError(f"Node '{node.name()}' is not a subnet, material, or HDA asset.")

        asset_path = self._resolve_node_asset_path(node)
        is_uber_shader = self._is_uber_shader_node(node)

        if not asset_path and not is_uber_shader:
            if not hasattr(hou, 'ui') or not hasattr(hou.ui, 'selectFile'):
                raise ValueError(f"Cannot prompt for asset file in non-interactive session for '{node.name()}'.")
            chosen = hou.ui.selectFile(
                title=f"Select Asset File to Update '{node.name()}' From",
                pattern='*.json',
                chooser_mode=hou.fileChooserMode.Read
            )
            if not chosen:
                return False
            asset_path = self._expand_path(chosen)
            if not os.path.isfile(asset_path):
                raise ValueError(f"Selected asset file does not exist: {chosen}")
            node.setUserData('soul_asset_path', os.path.normpath(asset_path))

        return self._update_shader_network_node(node, asset_path, is_uber_shader=is_uber_shader)

    def _update_shader_network_node(self, node, asset_path, is_uber_shader=False):
        import hou
        import json
        from pathlib import Path
        parent = node.parent()
        if parent is None:
            raise ValueError(f"Cannot update root node '{node.name()}'.")

        # 1. Capture current parameter state
        saved_state = self._extract_node_parm_state(node)

        # 2. Stage updated template node
        staged = None
        try:
            if asset_path and os.path.isfile(asset_path):
                raw_data = json.loads(Path(asset_path).read_text(encoding='utf-8'))
                if raw_data.get('soul_format') == 'soul-native-material-network-v1':
                    from soul_pipeline import material_networks
                    loaded = material_networks.load(asset_path, parent)
                    staged = loaded[0] if loaded else None
                else:
                    from . import node_serializer
                    staged = node_serializer.load_node_tree(asset_path, parent)
            elif is_uber_shader:
                from .renderers.karma import KarmaBuilder
                builder = KarmaBuilder()
                tex_files = {}
                for ch in ('basecolor', 'roughness', 'metallic', 'metalness', 'normal', 'bump', 'displacement', 'opacity', 'ao', 'arm'):
                    for pname in (f"{ch}_texture", f"{ch}_file", ch):
                        p = node.parm(pname)
                        if p is not None:
                            try:
                                s_val = p.unexpandedString().strip()
                            except Exception:
                                s_val = p.evalAsString().strip()
                            if s_val:
                                canon = 'metallic' if ch == 'metalness' else ch
                                tex_files[canon] = s_val
                                break
                staged = builder.build_material(node.name() + '__update_tmp', tex_files, parent=parent)

            if staged is None:
                raise RuntimeError("Could not construct updated template network.")

            # 3. Diff and update parameter interface on node
            node.setParmTemplateGroup(staged.parmTemplateGroup())

            # 4. Restore user-configured values on matching parms
            self._restore_node_parm_state(node, saved_state)

            # 5. Clear old children and copy new internal structure into node
            for child in list(node.children()):
                try:
                    child.destroy()
                except Exception:
                    pass

            hou.copyNodesTo(staged.children(), node)

            # 6. Re-sync parameter VOP default fields inside node to match restored parms
            for child in node.children():
                if child.type().name() in ('parameter', 'subnetconnector'):
                    pn = child.parm('parmname')
                    if pn:
                        parm_name = pn.eval()
                        sp = node.parm(parm_name)
                        if sp is not None:
                            try:
                                val = sp.unexpandedString() if sp.parmTemplate().type() == hou.parmTemplateType.String else sp.eval()
                            except Exception:
                                val = sp.evalAsString() if sp.parmTemplate().type() == hou.parmTemplateType.String else sp.eval()
                            pt_type = child.parm('parmtype')
                            type_name = pt_type.evalAsString() if pt_type else ''
                            p_def = child.parm(f"{type_name}def") if type_name else None
                            if p_def is not None:
                                try:
                                    p_def.set(val)
                                except Exception:
                                    pass
                            else:
                                tmpl_type = sp.parmTemplate().type()
                                fallback_name = None
                                if tmpl_type == hou.parmTemplateType.Float:
                                    fallback_name = 'floatdef'
                                elif tmpl_type == hou.parmTemplateType.Int:
                                    fallback_name = 'intdef'
                                elif tmpl_type == hou.parmTemplateType.Toggle:
                                    fallback_name = 'toggledef'
                                elif tmpl_type == hou.parmTemplateType.String:
                                    fallback_name = 'filedef' if child.parm('filedef') is not None else 'stringdef'
                                if fallback_name:
                                    p_fallback = child.parm(fallback_name)
                                    if p_fallback is not None:
                                        try:
                                            p_fallback.set(val)
                                        except Exception:
                                            pass

            with contextlib.suppress(Exception):
                node.layoutChildren()

            if asset_path:
                with contextlib.suppress(Exception):
                    node.setUserData('soul_asset_path', os.path.normpath(asset_path))

            if hasattr(hou, 'ui') and hasattr(hou.ui, 'setStatusMessage'):
                hou.ui.setStatusMessage(
                    f"Successfully updated network '{node.name()}'.",
                    severity=hou.severityType.Message,
                )
            return True

        finally:
            if staged is not None:
                try:
                    staged.destroy()
                except Exception:
                    pass

    def _get_nav_folder(self):
        """Return the folder path of the currently selected nav tree item, or None."""
        from .asset_tree import _FOLDER_PATH_ROLE
        item = self._nav_tree.currentItem()
        if item is None:
            return None
        folder = item.data(0, _FOLDER_PATH_ROLE)
        if folder:
            if (item.parent() is None and self._active_hip_local_root
                    and os.path.normcase(os.path.normpath(folder))
                    == os.path.normcase(os.path.normpath(self._active_hip_local_root[1]))):
                return None
            return folder if os.path.isdir(folder) else None
        # Pathless category node (e.g. '3D Models' in a vendor lib): walk up so the read-only
        # guard rejects with its clear message — but never silently retarget a WRITABLE root.
        while item.parent():
            item = item.parent()
            parent_folder = item.data(0, _FOLDER_PATH_ROLE)
            if parent_folder:
                readonly = (not self._is_user_lib_path(parent_folder)
                            or self._is_under_readonly_lib(parent_folder))
                return parent_folder if readonly else None
        return None

    def _on_ne_tree_drop(self, nodes: list, target_folder: str):
        """Nodes dropped from the NE onto a nav tree folder item."""
        self._save_dragged_networks(nodes, target_folder)

    def _on_ne_grid_drop(self, nodes: list):
        """Nodes dropped from the NE onto the asset grid; folder from nav tree selection."""
        import hou
        target_folder = self._get_nav_folder()
        if not target_folder:
            hou.ui.displayMessage(
                'Select a destination folder in the left panel first.',
                severity=hou.severityType.Warning,
            )
            return
        self._save_dragged_networks(nodes, target_folder)

    def _on_thumbnail_generate_requested(self, entries, force: bool = True):
        geo_entries = []
        hdri_entries = []
        mat_entries = []
        texture_entries = []
        for entry in entries:
            at = getattr(entry, 'asset_type', None)
            if at == 'material':
                mat_entries.append(entry)
            elif at == 'node_tree':
                ntm = (entry.metadata or {}).get('node_tree_meta', {})
                if ntm.get('renderer') or ntm.get('material_flag') or ntm.get('is_material_preset'):
                    mat_entries.append(entry)
                else:
                    geo_entries.append(entry)
            elif at in ('model', 'plant', 'hda', 'preset'):
                geo_entries.append(entry)
            elif at == 'hdri':
                hdri_entries.append(entry)
            elif at in ('texture', 'atlas', 'pbr'):
                texture_entries.append(entry)

        if geo_entries:
            if hdri_entries or mat_entries or texture_entries:
                self._pending_thumb_after_geo = (
                    hdri_entries, mat_entries, texture_entries, entries, force)
            if self._generate_geo_thumbnails(geo_entries, force=force):
                return
            self._pending_thumb_after_geo = None
        if hdri_entries:
            if mat_entries or texture_entries:
                self._pending_thumb_after_hdri = (
                    mat_entries, texture_entries, entries, force)
            if self._generate_hdri_thumbnails(hdri_entries, force=force):
                return
            self._pending_thumb_after_hdri = None
        if mat_entries:
            if force:
                self._generate_mat_thumbnails(mat_entries)
            else:
                self._generate_mat_thumbnails(mat_entries, force=False)
        if texture_entries:
            if force:
                self._generate_texture_thumbnails(texture_entries)
            else:
                self._generate_texture_thumbnails(texture_entries, force=False)

        cur = getattr(self._preview, '_current_entry', None)
        if cur is not None and cur in entries:
            self._preview.set_entry(cur)

    def _make_thumb_progress(self, label: str, maximum: int):
        from .ui_helpers import progress_dialog
        return progress_dialog(label, maximum, parent=self)

    def _generate_geo_thumbnails(self, entries, force: bool = True):
        from . import geo_preview
        cache_root = self._cache_root()
        if not cache_root:
            return False
        if self._geo_thumb_worker is not None:
            return False
        jobs = []
        source_to_entry = {}
        sequence_sources = {}
        for entry in entries:
            at = getattr(entry, 'asset_type', None)
            kind = at if at in ('node_tree', 'plant', 'hda', 'preset') else 'model'
            source, lib_name, lib_root = hdri_preview.thumb_source_for(entry)
            if not source and at == 'plant':
                for var in (entry.metadata or {}).get('vars') or []:
                    for lod in var.get('lods') or []:
                        cand = lod.get('fbx') or lod.get('file') or ''
                        if cand:
                            source = cand
                            break
                    if source:
                        break
            if not source:
                source = (entry.metadata or {}).get('file') or getattr(entry, 'folder_path', '') or ''
            if not source:
                continue
            if _has_frame_token(source):
                if kind != 'model' or not source.lower().endswith(('.bgeo', '.bgeo.sc', '.abc')):
                    continue
                member = geo_preview.first_sequence_file(source, entry.metadata or {})
                if not member:
                    continue
                sequence_sources[source] = (member, entry.library)
            elif (fs_utils.is_online_only(source) if kind == 'node_tree'
                    else fs_utils.skip_heavy_online_only(source)):
                continue
            if kind == 'model' and source not in sequence_sources:
                source, lib_root = _remote_thumb_source(entry.library, source, lib_root)
            if source not in source_to_entry:   # format siblings share one render (thumb_file)
                jobs.append((kind, source, lib_name, lib_root))
            source_to_entry.setdefault(source, []).append(entry)
        if not jobs:
            return False

        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            from PySide2.QtWidgets import QApplication

        progress = self._make_thumb_progress('Generating 3D / node thumbnails…', len(jobs))
        progress.setValue(0)

        worker = _GeoPreviewWorker(jobs, cache_root, parent=self,
                                   sequence_sources=sequence_sources, force=force)
        self._geo_thumb_worker = worker
        self._geo_thumb_progress = progress
        self._geo_thumb_source_to_entry = source_to_entry

        progress.canceled.connect(worker.cancel)
        worker.progress.connect(self._on_geo_thumb_progress)
        worker.finished.connect(self._on_geo_thumb_finished)
        worker.start()
        QApplication.processEvents()
        return True

    def _on_geo_thumb_progress(self, current: int, total: int):
        dlg = self._geo_thumb_progress
        if dlg is None:
            return
        if dlg.maximum() > 0:
            dlg.setMaximum(total)
        dlg.setLabelText('Generating 3D / node thumbnails ({:,}/{:,})…'.format(current, total))
        dlg.setValue(current)

    def _on_geo_thumb_finished(self, payload: dict):
        source_to_entry = self._geo_thumb_source_to_entry
        self._geo_thumb_source_to_entry = {}
        self._geo_thumb_worker = None
        if self._geo_thumb_progress is not None:
            self._geo_thumb_progress.close()
            self._geo_thumb_progress = None
        if payload.get('cancelled'):
            done = {src: jpg for src, jpg in (payload.get('results') or {}).items() if jpg}
            self._apply_geo_preview_results(done, source_to_entry)
            self._pending_thumb_after_geo = None
            return
        self._apply_geo_preview_results(payload.get('results', {}), source_to_entry)
        pending = self._pending_thumb_after_geo
        self._pending_thumb_after_geo = None
        if pending:
            if len(pending) == 5:
                hdri_entries, mat_entries, texture_entries, all_entries, force = pending
            else:
                hdri_entries, mat_entries, texture_entries, all_entries = pending
                force = True
            if hdri_entries:
                if mat_entries or texture_entries:
                    self._pending_thumb_after_hdri = (
                        mat_entries, texture_entries, all_entries, force)
                if self._generate_hdri_thumbnails(hdri_entries, force=force):
                    return
                self._pending_thumb_after_hdri = None
            if mat_entries:
                if force:
                    self._generate_mat_thumbnails(mat_entries)
                else:
                    self._generate_mat_thumbnails(mat_entries, force=False)
            if texture_entries:
                if force:
                    self._generate_texture_thumbnails(texture_entries)
                else:
                    self._generate_texture_thumbnails(texture_entries, force=False)
            cur = getattr(self._preview, '_current_entry', None)
            if cur is not None and cur in all_entries:
                self._preview.set_entry(cur)

    def _rekey_shared_thumb(self, jpg: str, survivors, cache_root: str):
        """Copy a generated/custom thumbnail from the deleted primary's key to
        each survivor's OWN source key (what the rescan will look up)."""
        import shutil
        from types import SimpleNamespace
        from .hdri_preview import is_generated_preview, read_meta, publish_preview, _tmp_path, _remove_quiet
        if not jpg or not is_generated_preview(jpg, cache_root) or not os.path.isfile(jpg):
            return
        kind = read_meta(jpg).get('kind') or 'generated'
        for o in survivors:
            md = dict(o.metadata or {})
            md.pop('thumb_file', None)
            if not md.get('file'):
                continue
            own = SimpleNamespace(asset_type=o.asset_type, metadata=md, library=o.library)
            target = hdri_preview.mirrored_thumb_path(own, cache_root)
            if not target or os.path.normcase(target) == os.path.normcase(jpg):
                continue
            src, lib_name, lib_root = hdri_preview.thumb_source_for(own)
            tmp = _tmp_path(target)
            try:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                shutil.copy2(jpg, tmp)
                publish_preview(tmp, target, src, kind=kind,
                                source_id=hdri_preview.source_identity(src, lib_name, lib_root))
            except OSError:
                _remove_quiet(tmp)

    def _thumb_siblings(self, entries) -> list:
        """*entries* plus every card sharing a thumbnail source with one of them
        (format cards share the primary's render via thumb_file) — a thumbnail
        action on one must land on all, or the sibling keeps a stale icon."""
        keys = set()
        for e in entries:
            src = hdri_preview.thumb_source_for(e)[0]
            if src and getattr(e, 'folder_path', None):
                keys.add((os.path.normcase(os.path.normpath(e.folder_path)), os.path.normcase(src)))
        out, seen = list(entries), {id(e) for e in entries}
        if not keys:
            return out
        for o in self._all_entries:
            if id(o) in seen or not getattr(o, 'folder_path', None):
                continue
            src = hdri_preview.thumb_source_for(o)[0]
            if src and (os.path.normcase(os.path.normpath(o.folder_path)), os.path.normcase(src)) in keys:
                out.append(o)
        return out

    def _apply_geo_preview_results(self, results: dict, source_to_entry: dict):
        from . import geo_preview, thumbnail_cache
        cache_root = self._cache_root()
        updated = []
        old_paths = []
        seen_jpgs = set()
        for source, jpg in results.items():
            for entry in self._thumb_siblings(source_to_entry.get(source, [])):
                if jpg:
                    old_pp = getattr(entry, 'preview_path', '') or ''
                    if old_pp and old_pp != jpg:
                        old_paths.append(old_pp)
                    if cache_root and jpg not in seen_jpgs:
                        seen_jpgs.add(jpg)
                        thumbnail_cache.invalidate_cached_thumb(jpg, cache_root, delete_file=False)
                    entry.preview_path = jpg
                    entry.preview_resolved = True
                    entry.preview_is_remote = False
                    entry._session_preview_deferred = False
                    entry._session_thumbnail_stale = None
                    updated.append(entry)
                elif entry.asset_type == 'node_tree':
                    ntm = entry.metadata.get('node_tree_meta', {})
                    logo = geo_preview.renderer_logo_for(ntm.get('renderer', ''))
                    if logo:
                        entry.preview_path = logo
                        entry.preview_resolved = True
                        updated.append(entry)
        if old_paths:
            self._grid._list._model.invalidate_paths(old_paths)
        if updated:
            self._grid.reload_thumbnails_for(updated)
            cur = getattr(self._preview, '_current_entry', None)
            if cur is not None and cur in updated:
                self._preview.set_entry(cur)

    def _generate_hdri_thumbnails(self, entries, force: bool = True):
        cache_root = self._cache_root()
        if not cache_root:
            return False
        if self._hdri_thumb_worker is not None:
            return False
        jobs = []
        source_to_entry = {}
        for entry in entries:
            source, lib_name, lib_root = hdri_preview.thumb_source_for(entry)
            if not source:
                continue
            if fs_utils.skip_heavy_online_only(source):
                continue
            source, lib_root = _remote_thumb_source(entry.library, source, lib_root)
            jobs.append((source, lib_name, lib_root))
            source_to_entry.setdefault(source, []).append(entry)
        if not jobs:
            return False

        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            from PySide2.QtWidgets import QApplication

        progress = self._make_thumb_progress('Generating HDRI thumbnails…', len(jobs))
        progress.setValue(0)

        worker = _HDRIPreviewWorker(jobs, cache_root, parent=self, force=force)
        self._hdri_thumb_worker = worker
        self._hdri_thumb_progress = progress
        self._hdri_thumb_source_to_entry = source_to_entry

        progress.canceled.connect(worker.cancel)
        worker.progress.connect(self._on_hdri_thumb_progress)
        worker.finished.connect(self._on_hdri_thumb_finished)
        worker.start()
        QApplication.processEvents()
        return True

    def _on_hdri_thumb_progress(self, current: int, total: int):
        if self._hdri_thumb_progress is None:
            return
        self._hdri_thumb_progress.setLabelText(
            'Generating HDRI thumbnails ({:,}/{:,})…'.format(current, total))
        self._hdri_thumb_progress.setValue(current)

    def _on_hdri_thumb_finished(self, results: dict):
        source_to_entry = self._hdri_thumb_source_to_entry
        self._hdri_thumb_source_to_entry = {}
        worker = self._hdri_thumb_worker
        self._hdri_thumb_worker = None
        cancelled = bool(worker and getattr(worker, '_cancelled', False))
        if self._hdri_thumb_progress is not None:
            self._hdri_thumb_progress.setValue(self._hdri_thumb_progress.maximum())
            self._hdri_thumb_progress.close()
            self._hdri_thumb_progress = None
        self._apply_hdri_preview_results(results, source_to_entry)
        pending = getattr(self, '_pending_thumb_after_hdri', None)
        self._pending_thumb_after_hdri = None
        if pending and not cancelled:
            mat_entries, texture_entries, all_entries, force = pending
            if mat_entries:
                if force:
                    self._generate_mat_thumbnails(mat_entries)
                else:
                    self._generate_mat_thumbnails(mat_entries, force=False)
            if texture_entries:
                if force:
                    self._generate_texture_thumbnails(texture_entries)
                else:
                    self._generate_texture_thumbnails(texture_entries, force=False)
            cur = getattr(self._preview, '_current_entry', None)
            if cur is not None and cur in all_entries:
                self._preview.set_entry(cur)

    def _generate_texture_thumbnails(self, entries, force: bool = True):
        from . import texture_preview
        cache_root = self._cache_root()
        if not cache_root:
            return
        if self._texture_thumb_worker is not None:
            return
        jobs = []
        source_to_entry = {}
        for entry in entries:
            source, lib_name, lib_root = hdri_preview.thumb_source_for(entry)
            if not source:
                continue
            if fs_utils.skip_heavy_online_only(source):
                continue
            source, lib_root = _remote_thumb_source(entry.library, source, lib_root)
            jobs.append((source, lib_name, lib_root))
            source_to_entry.setdefault(source, []).append(entry)
        if not jobs:
            return

        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            from PySide2.QtWidgets import QApplication

        progress = self._make_thumb_progress('Generating texture thumbnails…', len(jobs))
        progress.setValue(0)

        worker = _HDRIPreviewWorker(jobs, cache_root, parent=self,
                                    backend=texture_preview, force=force)
        self._texture_thumb_worker = worker
        self._texture_thumb_progress = progress
        self._texture_thumb_source_to_entry = source_to_entry

        progress.canceled.connect(worker.cancel)
        worker.progress.connect(self._on_texture_thumb_progress)
        worker.finished.connect(self._on_texture_thumb_finished)
        worker.start()
        QApplication.processEvents()

    def _on_texture_thumb_progress(self, current: int, total: int):
        if self._texture_thumb_progress is None:
            return
        self._texture_thumb_progress.setLabelText(
            'Generating texture thumbnails ({:,}/{:,})…'.format(current, total))
        self._texture_thumb_progress.setValue(current)

    def _on_texture_thumb_finished(self, results: dict):
        source_to_entry = self._texture_thumb_source_to_entry
        self._texture_thumb_source_to_entry = {}
        self._texture_thumb_worker = None
        if self._texture_thumb_progress is not None:
            self._texture_thumb_progress.setValue(
                self._texture_thumb_progress.maximum())
            self._texture_thumb_progress.close()
            self._texture_thumb_progress = None
        self._apply_hdri_preview_results(results, source_to_entry)

    def _generate_mat_thumbnails(self, entries, force: bool = True):
        """Generate material preview thumbnails cleanly without creating any HDAs in /obj."""
        self._clean_preview_hdas()
        cache_root = self._cache_root()
        if not cache_root or not entries:
            return

        from . import mat_preview, mat_preview_hda, thumbnail_cache
        from .thumbnail_batch import _is_placeholder_preview
        renderer = 'karma'
        updated = []
        cache_worker = ThumbnailCacheWorker([], cache_root, _THUMB_SIZE)

        for entry in entries:
            if not force:
                pp = getattr(entry, 'preview_path', None)
                if pp and not _is_placeholder_preview(pp) and os.path.isfile(pp):
                    try:
                        if os.path.getsize(pp) > 128:
                            continue
                    except OSError:
                        pass

            cache_key = mat_preview.cache_key_for_entry(entry)
            textures = {}
            if entry.library:
                try:
                    textures = entry.library.get_asset_files(entry) or {}
                except Exception:
                    textures = {}
            if not textures:
                meta = entry.metadata or {}
                channels = meta.get('channels') or {}
                for ch, res_map in channels.items():
                    if res_map:
                        textures[ch] = next(iter(res_map.values()), '')

            jpg = mat_preview_hda.render_material_preview(
                renderer, cache_root, cache_key,
                material_name=entry.name,
                textures=textures,
                node_tree_file=(entry.metadata or {}).get('file'),
            )
            if jpg and os.path.isfile(jpg):
                thumbnail_cache.invalidate_cached_thumb(jpg, cache_root, delete_file=False)
                try:
                    cache_worker._process_one(jpg, force=True)
                except Exception:
                    pass
                entry.preview_path = jpg
                entry.preview_resolved = True
                entry._session_thumbnail_stale = None
                updated.append(entry)

        if updated:
            self._grid.reload_thumbnails_for(updated)
            cur = getattr(self._preview, '_current_entry', None)
            if cur is not None and cur in updated:
                self._preview.set_entry(cur)

    def _on_thumbnail_delete_requested(self, entries):
        cache_root = self._cache_root()
        entries = self._thumb_siblings(entries)
        deleted_models = []
        for e in entries:
            self._purge_asset_cache(e, cache_root, delete_bakes=False)
            e.preview_path = _default_virtual_preview(e)
            if e.asset_type == 'model':
                deleted_models.append(e)
        self._grid.reload_thumbnails_for(entries)
        cur = getattr(self._preview, '_current_entry', None)
        if cur is not None and cur in entries:
            self._preview.set_entry(cur)
        for e in deleted_models:
            e._session_display = True
            e.preview_resolved = False
            self._queue_session_display(e, cache_root)

    def _on_thumbnail_set_requested(self, entry):
        """Copy a user-chosen image into the entry's mirrored thumbnail-cache
        path (the same path Generate Thumbnail writes), converted to JPG, so it
        displays and round-trips with Delete Thumbnail."""
        cache_root = self._cache_root()
        if not cache_root:
            self._warn_set_thumb('No thumbnail cache path set. Add one in Preferences → Caching.')
            return
        target = hdri_preview.mirrored_thumb_path(entry, cache_root)
        if not target:
            self._warn_set_thumb('This asset has no source image to attach a thumbnail to.')
            return
        try:
            from PySide6.QtWidgets import QFileDialog
            from PySide6.QtGui import QImage
        except ImportError:
            from PySide2.QtWidgets import QFileDialog
            from PySide2.QtGui import QImage
        start_dir = entry.folder_path if entry.folder_path and os.path.isdir(entry.folder_path) else ''
        src, _ = QFileDialog.getOpenFileName(
            self, 'Set Thumbnail', start_dir,
            'Images (*.png *.jpg *.jpeg *.bmp *.tif *.tiff *.webp)')
        if not src:
            return
        img = QImage(src)
        if img.isNull():
            self._warn_set_thumb('Could not read that image.')
            return
        from .hdri_preview import _tmp_path, _remove_quiet, publish_preview
        tmp = _tmp_path(target)
        try:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            if not img.save(tmp, 'JPEG', 92):
                raise IOError('save returned False')
            # kind=custom: survives freshness checks without a .meta-less file ever counting as trusted
            if not publish_preview(tmp, target, '', kind='custom'):
                raise IOError('publish failed')
        except Exception as e:
            _remove_quiet(tmp)
            self._warn_set_thumb('Could not write the thumbnail:\n{}'.format(e))
            return
        # Drop the stale fail marker + the pre-scaled copy so the new image shows.
        _remove_quiet(target + '.fail')
        try:
            from . import thumbnail_cache
            scaled = thumbnail_cache.cache_path_for(target, cache_root)
            if os.path.isfile(scaled):
                os.remove(scaled)
        except Exception:
            pass
        siblings = self._thumb_siblings([entry])
        for e in siblings:
            e.preview_path = target
        self._grid.reload_thumbnails_for(siblings)
        cur = getattr(self._preview, '_current_entry', None)
        if cur is not None and cur in siblings:
            self._preview.set_entry(cur)

    def _warn_set_thumb(self, msg):
        try:
            import hou
            hou.ui.displayMessage(msg, severity=hou.severityType.Warning, title='Set Thumbnail')
        except Exception:
            pass

    def _apply_hdri_preview_results(self, results: dict, source_to_entry: dict):
        from . import thumbnail_cache
        cache_root = self._cache_root()
        updated = []
        old_paths = []
        for source, jpg in results.items():
            entries = source_to_entry.get(source, [])
            if not isinstance(entries, list):
                entries = [entries]
            for entry in entries:
                if not entry or not jpg:
                    continue
                old_pp = getattr(entry, 'preview_path', '') or ''
                if old_pp and old_pp != jpg:
                    old_paths.append(old_pp)
                if cache_root:
                    thumbnail_cache.invalidate_cached_thumb(jpg, cache_root, delete_file=False)
                entry.preview_path = jpg
                entry.preview_resolved = True
                entry.preview_is_remote = False
                entry._session_preview_deferred = False
                entry._session_thumbnail_stale = None
                updated.append(entry)
        if old_paths:
            self._grid._list._model.invalidate_paths(old_paths)
        if updated:
            self._grid.reload_thumbnails_for(updated)
            cur = getattr(self._preview, '_current_entry', None)
            if cur is not None and cur in updated:
                self._preview.set_entry(cur)

    def _on_asset_delete_requested(self, entries):
        """Confirm + send asset files/folders to the OS recycle bin, then refresh.

        node_tree assets → trash the single .json file.
        User library assets → trash individual files (folder_path is shared).
        GSG/Quixel assets → trash the entire folder_path directory.
        Fab and unknown providers → blocked (not user-deletable).
        """
        import hou
        from .fs_utils import move_to_trash
        if not isinstance(entries, list):
            entries = [entries]

        # Build (display_label, delete_target, is_dir) tuples.
        from .libraries.base import other_cards_by_folder, paths_held_by_others
        from .libraries import obj_mtl
        others = other_cards_by_folder(self._all_entries, entries)
        held = paths_held_by_others(self._all_entries, entries)
        targets = []
        seen = set()
        for e in entries:
            kind = asset_delete_kind(e)
            is_folder_card = getattr(e, 'asset_type', None) == 'folder'
            # is_dedicated_folder = (handled via asset_delete_kind)
            if is_folder_card:
                kind = 'folder'
            elif kind == 'folder' and others.get(os.path.normcase(os.path.normpath(e.folder_path or ''))):
                kind = 'files'   # a sibling card still lives in this vendor folder — trash only this card's own files

            if kind == 'node_tree':
                p = (e.metadata or {}).get('file', '')
                if p and os.path.isfile(p) and p not in seen:
                    seen.add(p)
                    targets.append((os.path.basename(p), p, False))
            elif kind == 'folder':
                d = getattr(e, 'folder_path', '')
                if d and os.path.isdir(d) and d not in seen:
                    seen.add(d)
                    targets.append((e.name, d, True))
            elif kind == 'files':
                folder = getattr(e, 'folder_path', '')
                clean_name = e.name.split(' (')[0].strip()
                files = []
                if getattr(e, 'library', None):
                    try:
                        files.extend(list((e.library.get_asset_files(e) or {}).values()))
                    except Exception:
                        pass
                primary_file = (e.metadata or {}).get('file')
                if primary_file and os.path.isfile(primary_file):
                    files.append(primary_file)
                source_path = (e.metadata or {}).get('source_path')
                if source_path and os.path.isfile(source_path):
                    files.append(source_path)

                # Search siblings matching clean_name in folder (skip cross-type sources like .sbsar)
                e_type = getattr(e, 'asset_type', None)
                if folder and os.path.isdir(folder) and e_type != 'sbsar':
                    try:
                        for fname in os.listdir(folder):
                            f_stem, f_ext = os.path.splitext(fname)
                            if f_ext.lower() == '.sbsar':
                                continue
                            if (f_stem == clean_name or f_stem == e.name
                                    or (clean_name and f_stem.startswith(clean_name + '_') and fs_utils.is_usd_layer_file(fname))):
                                cand = os.path.join(folder, fname)
                                if os.path.isfile(cand):
                                    files.append(cand)
                    except OSError:
                        pass

                for res_map in ((e.metadata or {}).get('channels') or {}).values():
                    if isinstance(res_map, dict):
                        files.extend(res_map.values())
                    elif isinstance(res_map, str):
                        files.append(res_map)
                for mat_channels in ((e.metadata or {}).get('mat_channels') or {}).values():
                    if isinstance(mat_channels, dict):
                        for res_map in mat_channels.values():
                            if isinstance(res_map, dict):
                                files.extend(res_map.values())
                            elif isinstance(res_map, str):
                                files.append(res_map)
                files.extend((e.metadata or {}).get('members', []))
                files.extend((e.metadata or {}).get('polyhaven_files', []))
                files.extend((e.metadata or {}).get('polyhaven_manifests', []))
                for ver in ((e.metadata or {}).get('hdri_versions') or ()):
                    if isinstance(ver, dict):
                        for vk in ('file', 'manifest', 'preview'):
                            if ver.get(vk):
                                files.append(ver[vk])
                ph_id = (e.metadata or {}).get('polyhaven_id', '')
                lib_root = getattr(getattr(e, 'library', None), 'root', None) or ''
                if ph_id and lib_root:
                    # Delete any matching .soulassetlib/polyhaven/*.json manifests & manifest_cache for this Poly Haven asset
                    ph_meta_dir = os.path.join(lib_root, '.soulassetlib', 'polyhaven')
                    if os.path.isdir(ph_meta_dir):
                        try:
                            for mname in os.listdir(ph_meta_dir):
                                if not mname.endswith('.json'):
                                    continue
                                mp = os.path.join(ph_meta_dir, mname)
                                if mname == ph_id + '.json' or mname.startswith(ph_id + '-'):
                                    if mp not in files:
                                        files.append(mp)
                        except OSError:
                            pass
                    # If no surviving entry shares the same polyhaven_id, also clear cached /files manifest
                    deleted_ids = {id(de) for de in entries}
                    other_ph = any(
                        id(o) not in deleted_ids
                        and (getattr(o, 'metadata', None) or {}).get('polyhaven_id') == ph_id
                        and os.path.normcase(os.path.normpath(getattr(getattr(o, 'library', None), 'root', '') or ''))
                        == os.path.normcase(os.path.normpath(lib_root))
                        for o in self._all_entries
                    )
                    if not other_ph:
                        mc_file = os.path.join(ph_meta_dir, 'manifest_cache', ph_id + '.json')
                        if os.path.isfile(mc_file):
                            files.append(mc_file)
                if getattr(e, 'preview_path', None):
                    files.append(e.preview_path)

                for f in files:
                    if f and os.path.isfile(f) and f not in seen:
                        # Never block the asset's own primary file from deletion
                        if os.path.normcase(os.path.normpath(f)) in held and f != primary_file:
                            continue
                        seen.add(f)
                        targets.append((os.path.basename(f), f, False))

        if not targets:
            blocked = [e for e in entries if not asset_delete_kind(e)]
            if blocked:
                libs = sorted({getattr(e.library, '_name', '') or '?'
                               for e in blocked
                               if getattr(e, 'library', None) is not None})
                msg = ('{} is read-only, so SoulAssetLib will not delete from it. '
                       'Remove the asset in the tool that manages that '
                       'library.').format(', '.join(libs) or 'This library')
            else:
                msg = ('These files are already gone from disk. '
                       'Reload the library to refresh the listing.')
            hou.ui.displayMessage(msg, severity=hou.severityType.Warning)
            return

        dir_targets = [os.path.normcase(os.path.normpath(p)) + os.sep
                       for _, p, is_dir in targets if is_dir]
        bake_dirs = [(lbl, d) for lbl, d in self._asset_bake_dirs(entries)
                     if not any((os.path.normcase(os.path.normpath(d)) + os.sep).startswith(t)
                                for t in dir_targets)]   # a trashed vendor folder takes its own bake with it

        has_dirs = any(t[2] for t in targets)
        if len(targets) == 1:
            label, path, is_dir = targets[0]
            kind = 'folder and all its contents' if is_dir else 'file'
            msg = ('Move this asset {} to the Recycle Bin?\n\n{}\n\n'
                   'You can restore it from the Recycle Bin.').format(kind, path)
        else:
            preview = '\n'.join(
                '\u2022 {} ({})'.format(t[0], 'folder' if t[2] else 'file')
                for t in targets[:10]
            )
            if len(targets) > 10:
                preview += '\n\u2022 \u2026and {} more'.format(len(targets) - 10)
            scope = 'files and folders' if has_dirs else 'files'
            msg = ('Move {} assets ({}) to the Recycle Bin?\n\n{}\n\n'
                   'You can restore them from the Recycle Bin.').format(
                       len(targets), scope, preview)
        buttons = ('Delete', 'Cancel')
        default_choice = close_choice = 1

        btn = hou.ui.displayMessage(
            msg,
            buttons=buttons,
            severity=hou.severityType.Warning,
            title='Delete Asset [Soul]',
            default_choice=default_choice,
            close_choice=close_choice,
        )
        if btn != 0:   # Cancel or window closed
            return

        errors = []
        for label, path, is_dir in targets:
            try:
                move_to_trash(path)
                session_snapshot.invalidate_paths(_USER_LIBS_FILE, [path])
            except Exception as e:
                errors.append('{}: {}'.format(label, e))
        # Trash the asset-adjacent USD bake (usd/<stem>[_<ext>]/) too, or it
        # resurfaces as an orphan model card. A folder-kind delete already took
        # it with the parent; this only fires for files-kind (user library).
        for label, bake_dir in bake_dirs:
            try:
                move_to_trash(bake_dir)
                session_snapshot.invalidate_paths(_USER_LIBS_FILE, [bake_dir])
            except OSError as exc:
                errors.append('{}: {}'.format(label, exc))
        # Generated thumbnails live in the preview caches, not next to the
        # asset — drop them (+ sidecars) so a delete leaves no orphans behind.
        from .hdri_preview import is_generated_preview
        cache_root = self._cache_root()

        def _tkey(e):
            src = hdri_preview.thumb_source_for(e)[0]
            return (os.path.normcase(os.path.normpath(e.folder_path or '')),
                    os.path.normcase(src)) if src else None
        deleted_ids = {id(e) for e in entries}
        survivors = [o for o in self._thumb_siblings(entries) if id(o) not in deleted_ids]
        survivor_keys = {_tkey(o) for o in survivors}
        for e in entries:
            is_folder = getattr(e, 'asset_type', None) == 'folder' or asset_delete_kind(e) == 'folder'
            if is_folder and getattr(e, 'folder_path', None) and cache_root:
                norm_f = os.path.normcase(os.path.normpath(e.folder_path))
                for o in self._all_entries:
                    ofp = getattr(o, 'folder_path', None)
                    if ofp:
                        n_ofp = os.path.normcase(os.path.normpath(ofp))
                        if n_ofp == norm_f or n_ofp.startswith(norm_f + os.sep):
                            self._purge_asset_cache(o, cache_root, delete_bakes=True)
            pp = getattr(e, 'preview_path', '') or ''
            key = _tkey(e)
            if key in survivor_keys:
                sharing = [o for o in survivors if _tkey(o) == key]
                if any(os.path.normcase((o.metadata or {}).get('file') or '') == key[1] for o in sharing):
                    continue   # the primary survives — the render stays keyed to its file
                # the primary is going: on rescan a survivor becomes primary (own file, no thumb_file), so re-key the render to that source first
                self._rekey_shared_thumb(pp, sharing, cache_root)
            self._purge_asset_cache(e, cache_root, delete_bakes=True)
        if errors:
            hou.ui.displayMessage(
                'Some deletes failed:\n' + '\n'.join(errors),
                severity=hou.severityType.Warning)
        parents = {getattr(e, 'folder_path', None) for e in entries if getattr(e, 'folder_path', None)}
        survivor_dirs = {os.path.normcase(os.path.normpath(e.folder_path or ''))
                         for e in self._all_entries if id(e) not in deleted_ids}
        orphaned = [d for d in parents
                    if os.path.normcase(os.path.normpath(d)) not in survivor_dirs]

        affected = {e.library for e in entries if getattr(e, 'library', None) is not None}
        ph_dlg = getattr(self, '_polyhaven_dialog', None)
        if ph_dlg is not None:
            try:
                ph_dlg._refresh_downloaded_badges()
            except Exception:
                pass
        # a surviving format sibling must be re-emitted (bare name, own thumb key), and an orphaned
        # parent needs its folder placeholder — only a rescan does either; the surgical path would
        # drop the folder from the listing AND bake that into the scan cache.
        if not survivors and not orphaned and self._surgical_delete(entries, targets, affected, errors):
            return
        if affected:
            for prov in affected:
                self._reload_library(prov, force=True)
        else:
            self._load_libraries(force=True)

    def _on_variant_deleted(self, entry, deleted_paths):
        """Sync session snapshot & grid card after deleting a map or HDRI version."""
        if deleted_paths:
            session_snapshot.invalidate_paths(_USER_LIBS_FILE, deleted_paths)
        ph_dlg = getattr(self, '_polyhaven_dialog', None)
        if ph_dlg is not None:
            try:
                ph_dlg._refresh_downloaded_badges()
            except Exception:
                pass
        if entry is None:
            return
        md = getattr(entry, 'metadata', None) or {}
        empty_pbr = entry.asset_type == 'pbr' and not (md.get('channels') or {})
        empty_hdri = entry.asset_type == 'hdri' and not md.get('file')
        if empty_pbr or empty_hdri:
            prov = getattr(entry, 'library', None)
            if prov is not None:
                self._reload_library(prov, force=True)
            else:
                self._load_libraries(force=True)
            return
        model = getattr(getattr(self._grid, '_list', None), '_model', None)
        if model is not None:
            model.invalidate_paths([p for p in deleted_paths if p])
            model.notify_entries_updated([entry])

    def _on_convert_fbx_requested(self, entries):
        """Convert selected FBX asset(s) to USD, delete original FBX file(s), and reload libraries."""
        if not isinstance(entries, list):
            entries = [entries]
        if not entries:
            return

        import hou
        from . import usd_baker

        converted_count = 0
        affected_providers = set()
        failed = []

        for e in entries:
            md = getattr(e, 'metadata', None) or {}
            fbx_path = md.get('file', '')
            if not (fbx_path and fbx_path.lower().endswith('.fbx') and os.path.isfile(fbx_path)):
                # Search folder_path for an FBX file
                folder = getattr(e, 'folder_path', '')
                if folder and os.path.isdir(folder):
                    try:
                        for fname in os.listdir(folder):
                            if fname.lower().endswith('.fbx'):
                                cand = os.path.join(folder, fname)
                                if os.path.isfile(cand):
                                    fbx_path = cand
                                    break
                    except OSError:
                        pass

            if not fbx_path or not os.path.isfile(fbx_path):
                continue

            base, _ = os.path.splitext(fbx_path)
            usd_path = base + '.usd'

            try:
                usd_baker.convert_fbx_to_usd(fbx_path, usd_path=usd_path, remove_fbx=True)
                if os.path.isfile(usd_path):
                    converted_count += 1
                    prov = getattr(e, 'library', None)
                    if prov is not None:
                        affected_providers.add(prov)
            except Exception as exc:
                failed.append(f"{getattr(e, 'name', os.path.basename(fbx_path))}: {exc}")

        if affected_providers:
            for prov in affected_providers:
                self._reload_library(prov, force=True)
        else:
            self._load_libraries(force=True)

        if converted_count > 0:
            msg = f"Converted {converted_count} FBX asset{'s' if converted_count > 1 else ''} to USD."
            try:
                hou.ui.setStatusMessage(msg, severity=hou.severityType.Message)
            except Exception:
                pass

        if failed:
            try:
                hou.ui.displayMessage(
                    "Could not convert some FBX asset(s) to USD:\n" + "\n".join(failed),
                    severity=hou.severityType.Warning
                )
            except Exception:
                pass

    def _asset_bake_dirs(self, entries):
        """The asset-adjacent USD bake dirs (usd/<stem>[_<ext>]/) of *entries* —
        trashed with a files-kind delete, or they resurface as orphan model
        cards. A folder-kind delete already took them with the parent."""
        from .fs_utils import safe_stem
        out = []
        seen = set()
        for e in entries:
            lods = (e.metadata or {}).get('lods')
            if lods:
                src, stem = lods[0].get('fbx', ''), None
                if src:
                    stem = safe_stem(src, strip_lod=True)
            else:
                src = (e.metadata or {}).get('file', '')
                stem = safe_stem(src) if src else None
            if not src or not stem:
                continue
            bake_dir = os.path.join(os.path.dirname(src), 'usd', stem)
            key = os.path.normcase(os.path.normpath(bake_dir))
            if key in seen or not os.path.isdir(bake_dir):
                continue
            if not self._folder_is_destroyable(bake_dir):
                continue
            seen.add(key)
            out.append((os.path.basename(bake_dir), bake_dir))
        return out

    def _surgical_delete(self, entries, targets, affected, errors) -> bool:
        """Drop deleted entries from the in-memory list and rewrite the affected
        caches in place — no directory walk. Returns False for the cases where
        'old list minus deleted' diverges from a rescan (deleted models can
        unsuppress claimed material groups / rename LOD-base siblings; synced
        libs must never have a locally-filtered listing saved, poisoning the
        shared cache; cloud-backed libs are excluded too — not for that reason,
        but because the "fast" path still calls _dir_fingerprint as a warm-up
        below, which is exactly the slow call this whole on-demand story exists
        to avoid; skipped libs) so the caller falls back to the scoped rescan.
        Eligibility is judged HERE, after the confirm dialog — its nested event
        loop means a scan can start or finish while the dialog is up.
        """
        session_snapshot.invalidate(_USER_LIBS_FILE, {p.name for p in affected})
        for provider in affected:
            self._session_digests.pop(provider.name, None)
        if (errors
                or self._scan_worker is not None
                or not affected
                or any(getattr(e, 'asset_type', '') == 'model' for e in entries)
                or any(bool(getattr(p, '_remote_backed', lambda: False)()) for p in affected)
                or any(p.name in self._last_skipped_libs for p in affected)):
            return False
        deleted_ids = {id(e) for e in entries}
        if sum(1 for e in self._all_entries if id(e) in deleted_ids) != len(deleted_ids):
            return False   # Maps-mode flat entries are fresh objects — only a rescan drops them

        # A trashed GSG/Quixel folder may back sibling entries that weren't selected.
        trashed_dirs = [os.path.normcase(os.path.normpath(p)) + os.sep
                        for _lbl, p, is_dir in targets if is_dir]

        def _under_trashed(e):
            fp = getattr(e, 'folder_path', '') or ''
            return bool(fp) and any(
                (os.path.normcase(os.path.normpath(fp)) + os.sep).startswith(d)
                for d in trashed_dirs)

        filtered = [e for e in self._all_entries
                    if id(e) not in deleted_ids
                    and not (trashed_dirs and _under_trashed(e))]

        per_prov = {prov: [e for e in filtered if e.library is prov] for prov in affected}
        if any(not lst for lst in per_prov.values()):
            return False   # a rescan still emits folder placeholders; saving [] would vanish the library

        from .scan_cache import save_scan_cache, _dir_fingerprint
        scan_dir = self._scan_cache_dir()
        for prov, prov_entries in per_prov.items():
            try:
                begin_scan_cache_generation(prov, scan_dir)
                # discarded warm-up: the FIRST fingerprint walk after a trash can read a not-yet-settled NTFS dir mtime — the save's own recompute is then stable
                _dir_fingerprint(prov.root)
                save_scan_cache(prov, scan_dir, prov_entries)
                self._publish_session_provider(prov, prov_entries)
            except Exception:
                pass
        self._saved_scan_path = self._nav_tree.selected_path()
        self._on_scan_finished(filtered, self._current_path_roots(),
                               sorted(self._last_skipped_libs))
        return True

    @staticmethod
    def _purge_asset_cache(entry, cache_root, delete_bakes=True):
        """Purge all cached thumbnail files, pre-scaled icons, preview renders,
        and sidecars associated with *entry* from *cache_root*.
        """
        if not entry or not cache_root or not os.path.isdir(cache_root):
            return

        import hashlib
        import shutil
        from . import geo_preview, hdri_preview, texture_preview, mat_preview, thumbnail_cache, asset_grid
        from .hdri_preview import is_generated_preview

        norm_cache_root = os.path.normcase(os.path.abspath(cache_root))

        def _is_in_cache(p):
            if not p:
                return False
            try:
                norm_p = os.path.normcase(os.path.abspath(p))
                return norm_p.startswith(norm_cache_root + os.sep)
            except Exception:
                return False

        def _evict_from_thumbnail_cache(src_path):
            if not src_path or not isinstance(src_path, str):
                return
            if hdri_preview.is_shared_category_preview(src_path, cache_root):
                return
            try:
                key = hashlib.md5(src_path.encode('utf-8')).hexdigest()
                for ext in ('.jpg', '.png'):
                    c_path = os.path.join(cache_root, key + ext)
                    try:
                        if os.path.isfile(c_path):
                            os.remove(c_path)
                    except OSError:
                        pass
                    thumbnail_cache._VALID_CACHED_MTIMES.pop(c_path, None)
                    if hasattr(asset_grid, '_icon_cache'):
                        to_pop = [k for k in asset_grid._icon_cache if k and k[0] == c_path]
                        for k in to_pop:
                            asset_grid._icon_cache.pop(k, None)
            except Exception:
                pass

        def _remove_file_and_sidecars(p):
            if not p:
                return
            # Never remove a shared category thumbnail during single-asset/thumbnail purge;
            # Clear Cache wipes shared_thumbs via clear_generated_previews().
            if hdri_preview.is_shared_category_preview(p, cache_root):
                return
            # Safety check: ONLY remove if inside cache_root or is_generated_preview
            if not is_generated_preview(p, cache_root) and not _is_in_cache(p):
                return
            for candidate in (p, p + '.meta', p + '.fail'):
                try:
                    if os.path.isfile(candidate):
                        os.remove(candidate)
                except OSError:
                    pass
            _evict_from_thumbnail_cache(p)

        # 1. Purge entry preview_path
        pp = getattr(entry, 'preview_path', None)
        if pp and isinstance(pp, str):
            _remove_file_and_sidecars(pp)
            _evict_from_thumbnail_cache(pp)

        # 2. Purge mirrored thumbnail
        try:
            mirrored = hdri_preview.mirrored_thumb_path(entry, cache_root)
            if mirrored:
                _remove_file_and_sidecars(mirrored)
        except Exception:
            pass

        # 3. Gather all files belonging to entry
        files = []
        md = getattr(entry, 'metadata', None) or {}
        f_main = md.get('file')
        if f_main and isinstance(f_main, str):
            files.append(f_main)
        f_src = md.get('source_path')
        if f_src and isinstance(f_src, str):
            files.append(f_src)
        lib = getattr(entry, 'library', None)
        if lib and hasattr(lib, 'get_asset_files'):
            try:
                for v in lib.get_asset_files(entry).values():
                    if v and isinstance(v, str):
                        files.append(v)
            except Exception:
                pass
        for m in md.get('members', []):
            if m and isinstance(m, str):
                files.append(m)
        for lod in md.get('lods', []):
            if isinstance(lod, dict):
                for v in lod.values():
                    if isinstance(v, str):
                        files.append(v)
        for res_map in (md.get('channels') or {}).values():
            if isinstance(res_map, dict):
                files.extend([v for v in res_map.values() if isinstance(v, str)])
            elif isinstance(res_map, str):
                files.append(res_map)
        for mat_channels in (md.get('mat_channels') or {}).values():
            if isinstance(mat_channels, dict):
                for res_map in mat_channels.values():
                    if isinstance(res_map, dict):
                        files.extend([v for v in res_map.values() if isinstance(v, str)])
                    elif isinstance(res_map, str):
                        files.append(res_map)

        lib_name = getattr(lib, 'name', '') or ''
        lib_root = getattr(lib, 'root', '') or ''

        # 4. Purge file-specific previews and thumbnail_cache entries
        for f in set(files):
            _evict_from_thumbnail_cache(f)
            for mod in (geo_preview, hdri_preview, texture_preview):
                try:
                    c = mod.cache_path_for(f, cache_root, library_name=lib_name, library_root=lib_root)
                    if c:
                        _remove_file_and_sidecars(c)
                except Exception:
                    pass
                try:
                    c_loose = mod.cache_path_for(f, cache_root)
                    if c_loose:
                        _remove_file_and_sidecars(c_loose)
                except Exception:
                    pass

            # USD Pack Prim cards
            if f.lower().endswith(('.usd', '.usda', '.usdc', '.usdz')):
                try:
                    sample = geo_preview.prim_preview_path(f, '/x', cache_root)
                    card_dir = os.path.dirname(sample) if sample else ''
                    if card_dir and os.path.isdir(card_dir) and is_generated_preview(card_dir, cache_root):
                        shutil.rmtree(card_dir, ignore_errors=True)
                except Exception:
                    pass

        # 5. Purge material preview caches (mat_previews)
        try:
            mat_key = mat_preview.cache_key_for_entry(entry)
            if mat_key:
                mat_dir = os.path.join(cache_root, 'mat_previews')
                if os.path.isdir(mat_dir):
                    for root, _dirs, fnames in os.walk(mat_dir):
                        for fname in fnames:
                            if fname.startswith(mat_key):
                                full_p = os.path.join(root, fname)
                                _remove_file_and_sidecars(full_p)
        except Exception:
            pass

        # 6. Delete USD bake directory in cache_root (if delete_bakes=True)
        if delete_bakes:
            try:
                from .fs_utils import safe_stem
                stem = None
                if f_main:
                    stem = safe_stem(f_main)
                elif getattr(entry, 'name', None):
                    stem = safe_stem(entry.name)
                if stem:
                    usd_cache_dir = os.path.join(cache_root, 'usd', stem)
                    if os.path.isdir(usd_cache_dir) and _is_in_cache(usd_cache_dir):
                        shutil.rmtree(usd_cache_dir, ignore_errors=True)
            except Exception:
                pass

    @staticmethod
    def _migrate_asset_cache(entry, asset_file_pairs, old_mirrored, old_mat_key,
                             target_folder, target_provider, cache_root):
        if not cache_root:
            return
        import shutil
        from . import geo_preview, hdri_preview, texture_preview, mat_preview, thumbnail_cache

        src_lib = entry.library
        dst_lib = target_provider or src_lib
        src_lib_name = getattr(src_lib, 'name', '') or ''
        src_lib_root = getattr(src_lib, 'root', '') or ''
        dst_lib_name = getattr(dst_lib, 'name', '') or ''
        dst_lib_root = getattr(dst_lib, 'root', '') or ''

        def _migrate(old_p, new_p, new_source='', lib_name='', lib_root=''):
            if not old_p or not new_p or os.path.normcase(os.path.normpath(old_p)) == os.path.normcase(os.path.normpath(new_p)):
                return
            if os.path.isfile(old_p):
                try:
                    os.makedirs(os.path.dirname(new_p), exist_ok=True)
                    shutil.copy2(old_p, new_p)
                    if os.path.isfile(old_p + '.meta'):
                        shutil.copy2(old_p + '.meta', new_p + '.meta')
                        if new_source:
                            try:
                                meta_data = hdri_preview.read_meta(new_p)
                                if meta_data.get('kind') == 'generated':
                                    meta_data['source'] = hdri_preview.source_identity(new_source, lib_name, lib_root)
                                    with open(new_p + '.meta', 'w', encoding='utf-8') as mf_out:
                                        json.dump(meta_data, mf_out)
                            except Exception:
                                pass
                    if os.path.isfile(new_p + '.fail'):
                        try:
                            os.remove(new_p + '.fail')
                        except Exception:
                            pass
                    try:
                        old_sc = thumbnail_cache.cache_path_for(old_p, cache_root)
                        new_sc = thumbnail_cache.cache_path_for(new_p, cache_root)
                        if os.path.isfile(old_sc):
                            os.makedirs(os.path.dirname(new_sc), exist_ok=True)
                            shutil.copy2(old_sc, new_sc)
                    except Exception:
                        pass
                except Exception:
                    pass

        # 1. Preview modules for every moved file pair
        for src, dst in asset_file_pairs:
            for mod in (geo_preview, hdri_preview, texture_preview):
                try:
                    # Keyed with library name & root
                    old_c = mod.cache_path_for(src, cache_root, library_name=src_lib_name, library_root=src_lib_root)
                    new_c = mod.cache_path_for(dst, cache_root, library_name=dst_lib_name, library_root=dst_lib_root)
                    _migrate(old_c, new_c, dst, dst_lib_name, dst_lib_root)

                    # Fallback loose variant
                    old_c_loose = mod.cache_path_for(src, cache_root)
                    if old_c_loose and os.path.isfile(old_c_loose):
                        _migrate(old_c_loose, new_c, dst, dst_lib_name, dst_lib_root)
                except Exception:
                    pass

            # thumbnail_cache for source/dest paths directly (handles on-disk images)
            try:
                old_sc = thumbnail_cache.cache_path_for(src, cache_root)
                new_sc = thumbnail_cache.cache_path_for(dst, cache_root)
                if os.path.isfile(old_sc):
                    os.makedirs(os.path.dirname(new_sc), exist_ok=True)
                    shutil.copy2(old_sc, new_sc)
            except Exception:
                pass

        # 2. Update entry folder and library to destination
        entry.folder_path = target_folder
        if dst_lib:
            entry.library = dst_lib

        # 3. Update entry metadata paths (file, thumb_file, members, channels, lods)
        old_to_new = {
            os.path.normcase(os.path.normpath(src)): dst
            for src, dst in asset_file_pairs
            if src
        }

        def _rewrite_path(val):
            if isinstance(val, str) and val:
                mapped = old_to_new.get(os.path.normcase(os.path.normpath(val)))
                if mapped:
                    return mapped
            return val

        def _rewrite_nested(obj):
            if isinstance(obj, str):
                return _rewrite_path(obj)
            if isinstance(obj, list):
                return [_rewrite_nested(x) for x in obj]
            if isinstance(obj, dict):
                return {k: _rewrite_nested(v) for k, v in obj.items()}
            return obj

        if entry.metadata:
            for meta_key in ('file', 'thumb_file'):
                if entry.metadata.get(meta_key):
                    entry.metadata[meta_key] = _rewrite_path(entry.metadata[meta_key])
            if entry.metadata.get('members'):
                entry.metadata['members'] = _rewrite_nested(entry.metadata['members'])
            if entry.metadata.get('channels'):
                entry.metadata['channels'] = _rewrite_nested(entry.metadata['channels'])
            if entry.metadata.get('lods'):
                entry.metadata['lods'] = _rewrite_nested(entry.metadata['lods'])

        scan_pp = getattr(entry, '_scan_preview_path', None)
        if scan_pp:
            entry._scan_preview_path = _rewrite_path(scan_pp)

        # 4. Migrate mirrored thumbnail cache (Generate/Set Thumbnail)
        new_mirrored = ''
        new_src = hdri_preview.thumb_source_for(entry)[0]
        try:
            new_mirrored = hdri_preview.mirrored_thumb_path(entry, cache_root)
            if old_mirrored and new_mirrored and old_mirrored != new_mirrored:
                _migrate(old_mirrored, new_mirrored, new_src, dst_lib_name, dst_lib_root)
        except Exception:
            pass

        # 5. Migrate mat_preview caches for material presets
        mat_pairs = []
        if old_mat_key and entry.asset_type in ('material', 'node_tree'):
            try:
                new_mat_key = mat_preview.cache_key_for_entry(entry)
                if old_mat_key != new_mat_key:
                    mat_dir = os.path.join(cache_root, 'mat_previews')
                    if os.path.isdir(mat_dir):
                        for v_sub in os.listdir(mat_dir):
                            v_path = os.path.join(mat_dir, v_sub)
                            if os.path.isdir(v_path):
                                for rend in os.listdir(v_path):
                                    old_m = os.path.join(v_path, rend, old_mat_key + '.jpg')
                                    new_m = os.path.join(v_path, rend, new_mat_key + '.jpg')
                                    _migrate(old_m, new_m)
                                    mat_pairs.append((old_m, new_m))
            except Exception:
                pass

        # 6. Update preview_path on entry
        cur_pp = getattr(entry, 'preview_path', None)
        if cur_pp:
            norm_cur = os.path.normcase(os.path.normpath(cur_pp))
            if old_mirrored and new_mirrored and norm_cur == os.path.normcase(os.path.normpath(old_mirrored)):
                entry.preview_path = new_mirrored
            else:
                updated_pp = old_to_new.get(norm_cur)
                if updated_pp:
                    entry.preview_path = updated_pp
                else:
                    for old_m, new_m in mat_pairs:
                        if norm_cur == os.path.normcase(os.path.normpath(old_m)) and os.path.isfile(new_m):
                            entry.preview_path = new_m
                            break
        if getattr(entry, 'preview_path', None):
            entry.preview_resolved = True
            entry._session_thumbnail_stale = None
            entry._session_preview_deferred = False

    def _on_asset_move_requested(self, payloads: list, target_folder: str):
        """Move user-library assets into *target_folder*. Reloads only the
        affected libraries (1 same-lib, 2 cross-lib). Reports any items
        skipped because they live in a read-only library (GSG/Quixel)."""
        import shutil
        import re
        import hou
        if not target_folder or not os.path.isdir(target_folder):
            return
        target_provider = self._provider_for_path(target_folder)
        if target_provider is None or not self._is_user_lib_path(target_folder):
            hou.ui.displayMessage(
                'Target must be a user-library folder.',
                severity=hou.severityType.Warning)
            return

        # Partition: movable user-lib assets vs items skipped because they
        # belong to a read-only library (GSG/Quixel) or are folder entries.
        # Drop handlers used to filter to `movable` before emit, so the user
        # got no feedback when a mixed selection silently dropped items.
        movable_payloads = []
        skipped_readonly = []
        for p in payloads:
            if p.get('library_type') == 'user' and p.get('type') != 'folder':
                movable_payloads.append(p)
            elif p.get('type') != 'folder':
                skipped_readonly.append(p.get('name', '<unknown>'))

        moved, errors = [], []
        moved_entries = []
        old_folders = {}
        identity_relocs = []
        affected_providers = set()
        # Capture for undo: snapshot favorites + accumulate succeeded
        # src→dst pairs. On per-asset failure we still record whatever pairs
        # already moved so an undo can put them back.
        favs_before = set(self._favorites)
        all_file_pairs = []
        all_sidecar_pairs = []
        disk_changed = False
        copied_references = {}
        from .libraries.base import paths_held_by_others
        from .libraries import obj_mtl
        from .project_collections import legacy_asset_key
        resolved_entries = [e for e in (self._lookup_entry(p) for p in movable_payloads) if e is not None]
        held = paths_held_by_others(self._all_entries, resolved_entries)
        watch_paths = [target_folder] + [e.folder_path for e in resolved_entries if e.folder_path]

        def _dest_for(src_path, src_folder, dst_folder):
            try:
                norm_s = os.path.normcase(os.path.normpath(os.path.abspath(src_path)))
                norm_f = os.path.normcase(os.path.normpath(os.path.abspath(src_folder)))
                if norm_s.startswith(norm_f + os.sep):
                    rel = os.path.relpath(src_path, src_folder)
                    return os.path.join(dst_folder, rel)
            except Exception:
                pass
            return os.path.join(dst_folder, os.path.basename(src_path))

        app = QApplication.instance()
        if app is not None and self.isVisible():
            app.setOverrideCursor(Qt.CursorShape.WaitCursor if _PYSIDE6 else Qt.WaitCursor)
        try:
            with self._suppress_watch(watch_paths):
                for payload in movable_payloads:
                    entry = self._lookup_entry(payload)
                    if entry is None:
                        errors.append('{}: entry not found (refresh?)'.format(
                            payload.get('name', '<unknown>')))
                        continue
                    if not entry.folder_path or not os.path.isdir(entry.folder_path):
                        errors.append('{}: source folder missing'.format(entry.name))
                        continue
                    if os.path.normpath(entry.folder_path) == os.path.normpath(target_folder):
                        continue

                    old_folder_for_fav = entry.folder_path
                    old_alias = legacy_asset_key(entry)
                    cache_root = self._cache_root()
                    old_mirrored = ''
                    old_mat_key = ''
                    if cache_root:
                        try:
                            from . import hdri_preview
                            old_mirrored = hdri_preview.mirrored_thumb_path(entry, cache_root)
                        except Exception:
                            old_mirrored = ''
                        if entry.asset_type in ('material', 'node_tree'):
                            try:
                                from . import mat_preview
                                old_mat_key = mat_preview.cache_key_for_entry(entry)
                            except Exception:
                                old_mat_key = ''

                    paths_to_move = set()
                    try:
                        files = entry.library.get_asset_files(entry) or {}
                    except Exception:
                        files = {}
                    vals = files.values() if isinstance(files, dict) else files
                    members = (entry.metadata or {}).get('members')
                    if members:
                        for p in vals:
                            if p and '<UDIM>' not in p and not _has_frame_token(p):
                                paths_to_move.add(p)
                        paths_to_move.update(p for p in members if p)
                    else:
                        paths_to_move.update(p for p in vals if p)

                    pp = getattr(entry, 'preview_path', None)
                    if pp and os.path.isfile(pp):
                        try:
                            norm_pp = os.path.normcase(os.path.normpath(os.path.abspath(pp)))
                            norm_fp = os.path.normcase(os.path.normpath(os.path.abspath(entry.folder_path)))
                            if norm_pp == norm_fp or norm_pp.startswith(norm_fp + os.sep):
                                paths_to_move.add(pp)
                        except Exception:
                            pass

                    cand_stems = set()
                    if entry.name:
                        cand_stems.add(entry.name.lower())
                    meta_file = (entry.metadata or {}).get('file')
                    if meta_file:
                        cand_stems.add(os.path.splitext(os.path.basename(meta_file))[0].lower())
                    for p in vals:
                        if p:
                            cand_stems.add(os.path.splitext(os.path.basename(p))[0].lower())

                    dirs_to_check = []
                    if entry.folder_path and os.path.isdir(entry.folder_path):
                        dirs_to_check.append(entry.folder_path)
                        try:
                            for sub in os.listdir(entry.folder_path):
                                sub_path = os.path.join(entry.folder_path, sub)
                                if os.path.isdir(sub_path) and sub.lower() in ('thumbnails', 'previews', 'thumbs', '.thumbs'):
                                    dirs_to_check.append(sub_path)
                        except OSError:
                            pass

                    for d in dirs_to_check:
                        try:
                            for fname in os.listdir(d):
                                fpath = os.path.join(d, fname)
                                if not os.path.isfile(fpath):
                                    continue
                                f_stem, f_ext = os.path.splitext(fname)
                                if f_ext.lower() in ('.png', '.jpg', '.jpeg', '.webp'):
                                    f_clean = re.sub(r'(_preview|_thumb|_thumbnail|\.thumb)$', '', f_stem, flags=re.IGNORECASE).lower()
                                    if (f_clean in cand_stems or f_stem.lower() in cand_stems
                                            or (d == entry.folder_path and fname.lower() in ('thumbnail.png', 'thumbnail.jpg', 'preview.png', 'preview.jpg'))):
                                        paths_to_move.add(fpath)
                        except OSError:
                            pass

                    if entry.folder_path and os.path.isdir(entry.folder_path):
                        try:
                            for fname in os.listdir(entry.folder_path):
                                f_stem, f_ext = os.path.splitext(fname)
                                f_low = f_stem.lower()
                                for cs in cand_stems:
                                    if f_low == cs and f_ext.lower() == '.usd':
                                        paths_to_move.add(os.path.join(entry.folder_path, fname))
                                    elif f_low.startswith(cs + '_') and fs_utils.is_usd_layer_file(fname):
                                        paths_to_move.add(os.path.join(entry.folder_path, fname))
                        except OSError:
                            pass
                    references = obj_mtl.reference_paths(entry)
                    paths_to_move -= references
                    paths_to_move = {p for p in paths_to_move
                                     if os.path.normcase(os.path.normpath(p)) not in held}

                    sidecar_dirs = []
                    meta_file = (entry.metadata or {}).get('file')
                    if meta_file:
                        from .usd_baker import safe_stem
                        stems = {safe_stem(meta_file)}
                        if (entry.metadata or {}).get('lods'):
                            stems.add(safe_stem(meta_file, strip_lod=True))
                        for s in sorted(stems):
                            cand = os.path.join(entry.folder_path, 'usd', s)
                            if os.path.isdir(cand):
                                sidecar_dirs.append(cand)

                    if not paths_to_move and not sidecar_dirs:
                        errors.append('{}: no files to move'.format(entry.name))
                        continue

                    collisions = []
                    for p in paths_to_move:
                        dst_check = _dest_for(p, entry.folder_path, target_folder)
                        if os.path.exists(dst_check):
                            collisions.append(os.path.basename(p))
                    for d in sidecar_dirs:
                        if os.path.exists(os.path.join(target_folder, 'usd',
                                                       os.path.basename(d))):
                            collisions.append('usd/' + os.path.basename(d))
                    if collisions:
                        tail = '…' if len(collisions) > 3 else ''
                        errors.append('{}: conflicts in target: {}{}'.format(
                            entry.name, ', '.join(collisions[:3]), tail))
                        continue

                    asset_file_pairs = []
                    asset_sidecar_pairs = []
                    asset_destinations = [_dest_for(path, entry.folder_path, target_folder) for path in paths_to_move]
                    asset_destinations.extend(os.path.join(target_folder, 'usd', os.path.basename(path)) for path in sidecar_dirs)
                    references_before = set(copied_references)
                    try:
                        obj_mtl.copy_references(entry, target_folder, copied_references)
                        for src in paths_to_move:
                            if os.path.exists(src):
                                dst = _dest_for(src, entry.folder_path, target_folder)
                                os.makedirs(os.path.dirname(dst), exist_ok=True)
                                shutil.move(src, dst)
                                asset_file_pairs.append((src, dst))
                                usd_catalog.move_cap_saves(src, dst)
                                session_snapshot.invalidate_paths(_USER_LIBS_FILE, [src, dst])
                        for d in sidecar_dirs:
                            os.makedirs(os.path.join(target_folder, 'usd'),
                                        exist_ok=True)
                            dst = os.path.join(
                                target_folder, 'usd', os.path.basename(d))
                            shutil.move(d, dst)
                            asset_sidecar_pairs.append((d, dst))
                            usd_catalog.move_cap_saves(d, dst)
                            session_snapshot.invalidate_paths(_USER_LIBS_FILE, [d, dst])

                        # Migrate cached thumbnails so new path immediately retains preview
                        cache_root = self._cache_root()
                        if cache_root:
                            self._migrate_asset_cache(
                                entry, asset_file_pairs, old_mirrored, old_mat_key,
                                target_folder, target_provider, cache_root)
                        else:
                            entry.folder_path = target_folder
                            if target_provider:
                                entry.library = target_provider
                            if getattr(entry, 'preview_path', None):
                                for src, dst in asset_file_pairs:
                                    if os.path.normcase(os.path.normpath(entry.preview_path)) == os.path.normcase(os.path.normpath(src)):
                                        entry.preview_path = dst
                                        break

                        entry._norm_folder = os.path.normcase(os.path.normpath(target_folder))
                        entry._search_key = None
                        moved.append(entry.name)
                        moved_entries.append(entry)
                        old_folders[id(entry)] = old_folder_for_fav
                        identity_relocs.append((entry, old_alias, legacy_asset_key(entry)))
                        if entry.library is not None:
                            affected_providers.add(entry.library)
                        affected_providers.add(target_provider)
                        if entry.library is not None:
                            from .favorites import normalize_folder
                            old_key = (entry.library.name,
                                       normalize_folder(old_folder_for_fav or ''),
                                       entry.name)
                            if old_key in self._favorites:
                                self._favorites.discard(old_key)
                                self._favorites.add((entry.library.name,
                                                     normalize_folder(target_folder),
                                                     entry.name))
                    except Exception as e:
                        errors.append('{}: {}'.format(entry.name, e))
                        if (not asset_file_pairs and not asset_sidecar_pairs
                                and not any(os.path.exists(path) for path in asset_destinations)):
                            try:
                                obj_mtl.rollback_references(copied_references, references_before)
                            except OSError as cleanup_error:
                                errors.append('{}: {}'.format(entry.name, cleanup_error))
                    all_file_pairs.extend(asset_file_pairs)
                    all_sidecar_pairs.extend(asset_sidecar_pairs)
                    if asset_file_pairs or asset_sidecar_pairs or any(os.path.exists(path) for path in asset_destinations):
                        disk_changed = True
                        if entry.library is not None:
                            affected_providers.add(entry.library)
                        affected_providers.add(target_provider)

            if identity_relocs:
                try:
                    from .asset_identity import IdentityStore
                    IdentityStore().relocate_entries(identity_relocs)
                except Exception:
                    pass
        finally:
            if app is not None and app.overrideCursor() is not None:
                app.restoreOverrideCursor()

        if errors:
            hou.ui.displayMessage(
                'Some moves failed:\n' + '\n'.join(errors[:10]),
                severity=hou.severityType.Warning)

        if skipped_readonly:
            n = len(skipped_readonly)
            preview = ', '.join(skipped_readonly[:3])
            tail = '…' if n > 3 else ''
            moved_count = len(moved)
            if moved_count:
                msg = ('Moved {} item{}. Skipped {} item{} from a read-only '
                       'library (GSG/Quixel): {}{}').format(
                    moved_count, '' if moved_count == 1 else 's',
                    n, '' if n == 1 else 's', preview, tail)
            else:
                msg = ('Skipped {} item{} from a read-only library '
                       '(GSG/Quixel): {}{}').format(
                    n, '' if n == 1 else 's', preview, tail)
            hou.ui.displayMessage(msg, severity=hou.severityType.Message)

        if moved or disk_changed:
            self._save_favorites_state()
            if moved_entries:
                # In-place manifest & UI delta update (no full-library rescan).
                self._nav_tree.update_moved_entries(moved_entries, old_folders, target_folder)
                if self._flat_mode:
                    self._grid.reload_thumbnails_for(moved_entries)
                else:
                    cur_folder = self._browse_path or self._nav_tree.selected_folder_path()
                    if cur_folder and os.path.normcase(os.path.normpath(cur_folder)) != os.path.normcase(os.path.normpath(target_folder)):
                        self._grid.remove_entries(moved_entries)
            elif affected_providers:
                for prov in affected_providers:
                    self._reload_library(prov, force=True)
            else:
                self._load_libraries(force=True)

        if all_file_pairs or all_sidecar_pairs:
            from .undo_commands import MoveAssetsCommand
            self._undo_stack.push(MoveAssetsCommand(
                self, all_file_pairs, all_sidecar_pairs,
                favs_before, set(self._favorites)))

    def _on_grid_folder_op_requested(self, folder: str, op: str):
        if not folder or not os.path.isdir(folder):
            return
        # blockSignals so set_current_item doesn't fire filter_changed and
        # descend Browse mode into the right-clicked folder mid-op.
        self._nav_tree.blockSignals(True)
        try:
            self._nav_tree.select_folder_path(folder)
        finally:
            self._nav_tree.blockSignals(False)

        parent_path = os.path.dirname(os.path.normpath(folder))

        if op == 'new_subdir':
            self._on_new_directory_requested([], 0)
            self._select_folder_after_reload(folder)
        elif op == 'new_sibling':
            self._on_new_directory_requested([], 1)
            self._select_folder_after_reload(parent_path)
        elif op == 'rename':
            self._on_rename_directory_requested(folder)
            self._select_folder_after_reload(parent_path)
        elif op == 'delete':
            self._on_delete_directory_requested(folder)
            self._select_folder_after_reload(parent_path)

    def _on_folder_move_requested(self, src_folder: str, target_parent: str):
        """Move a user-library folder into target_parent. Reloads affected libs
        and re-selects the moved folder at its new path."""
        import shutil
        import hou
        if not src_folder or not os.path.isdir(src_folder):
            return
        if not target_parent or not os.path.isdir(target_parent):
            return

        src_provider = self._provider_for_path(src_folder)
        tgt_provider = self._provider_for_path(target_parent)
        # Defense in depth — drag handlers in asset_tree.py already gate these.
        if src_provider is None or not self._is_user_lib_path(src_folder):
            return
        if tgt_provider is None or not self._is_user_lib_path(target_parent):
            return
        if (self._is_under_readonly_lib(src_folder)
                or self._is_under_readonly_lib(target_parent)):
            return

        norm_src = os.path.normcase(os.path.normpath(src_folder))
        # Same-parent no-op — dst would equal src.
        if (os.path.normcase(os.path.normpath(target_parent))
                == os.path.normcase(os.path.normpath(os.path.dirname(src_folder)))):
            return

        # Don't allow moving a configured library root — those have config
        # semantics (env-var-prefix preservation) handled by the rename path.
        for lib in self._user_libs:
            raw = lib.get('path', '')
            if not raw:
                continue
            if (os.path.normcase(os.path.normpath(self._expand_path(raw)))
                    == norm_src):
                return

        # Cycle check (defense in depth).
        n_tgt = os.path.normcase(os.path.normpath(target_parent))
        if _path_under(n_tgt, norm_src):
            return

        src_basename = os.path.basename(os.path.normpath(src_folder))
        dst = os.path.join(target_parent, src_basename)
        if os.path.exists(dst):
            hou.ui.displayMessage(
                "A folder named '{}' already exists at the target.".format(
                    src_basename),
                severity=hou.severityType.Warning)
            return

        favs_before = set(self._favorites)
        try:
            shutil.move(src_folder, dst)
            usd_catalog.move_cap_saves(src_folder, dst)
            session_snapshot.invalidate_paths(_USER_LIBS_FILE, [src_folder, dst])
        except Exception as e:
            hou.ui.displayMessage('Move failed: {}'.format(e),
                                  severity=hou.severityType.Warning)
            return

        # Reset _browse_path if it pointed at the moved folder or any
        # descendant — Browse mode (and the Browse-off aggregated-descendants
        # view) use _browse_path as an absolute-path filter, and a stale path
        # would silently empty the grid.
        bp = getattr(self, '_browse_path', '')
        if bp:
            n_bp = os.path.normcase(os.path.normpath(bp))
            if _path_under(n_bp, norm_src):
                self._browse_path = ''

        if self._rewrite_favorite_folder(src_folder, dst):
            self._save_favorites_state()
        if self._rewrite_numbered_override(src_folder, dst):
            self._save_user_libs_config()

        # Scoped reload of source + target providers (deduped if same).
        for prov in {src_provider, tgt_provider}:
            self._reload_library(prov, force=True)

        self._select_folder_after_reload(dst)

        from .undo_commands import MoveDirectoryCommand
        self._undo_stack.push(MoveDirectoryCommand(
            self, src_folder, dst, favs_before, set(self._favorites)))

    def _on_new_directory_requested(self, assets_to_move, mode: int = 0):
        """Create a new directory, optionally moving *assets_to_move* into it.
        mode: 0 = sub-directory, 1 = sibling (same-level)."""
        import shutil
        import hou
        if assets_to_move:
            parents = {e.folder_path for e in assets_to_move if e.folder_path}
            if len(parents) != 1:
                hou.ui.displayMessage(
                    "Selected assets are in different folders — pick a single folder's worth.",
                    severity=hou.severityType.Warning)
                return
            base_folder = parents.pop()
        else:
            base_folder = self._nav_tree.selected_folder_path()
            if not base_folder or not os.path.isdir(base_folder):
                hou.ui.displayMessage(
                    'Select a folder in the navigation tree first.',
                    severity=hou.severityType.Warning)
                return

        if mode == 1:
            parent = os.path.dirname(os.path.normpath(base_folder))
            if not parent or not os.path.isdir(parent) \
                    or not self._is_user_lib_path(parent):
                hou.ui.displayMessage(
                    "Can't create a directory at the same level — that "
                    "would be outside the user library.",
                    severity=hou.severityType.Warning)
                return
        else:
            parent = base_folder

        from .ui_helpers import prompt_text
        name, ok = prompt_text(self, 'New Directory', 'Name:')
        if not ok:
            return
        name = name.strip()
        if not name or any(c in name for c in r'\/:*?"<>|'):
            hou.ui.displayMessage(
                'Invalid name. Names cannot be empty or contain \\ / : * ? " < > |',
                severity=hou.severityType.Warning)
            return

        target = os.path.join(parent, name)
        try:
            os.makedirs(target, exist_ok=False)
            session_snapshot.invalidate_paths(_USER_LIBS_FILE, [target])
        except FileExistsError:
            hou.ui.displayMessage(
                "'{}' already exists.".format(name),
                severity=hou.severityType.Warning)
            return
        except OSError as e:
            hou.ui.displayMessage(
                'Could not create folder:\n{}'.format(e),
                severity=hou.severityType.Error)
            return

        favs_before = set(self._favorites)
        move_pairs = []
        move_errors = []
        copied_references = {}
        identity_relocs = []
        from .libraries.base import paths_held_by_others
        from .libraries import obj_mtl
        from .project_collections import legacy_asset_key
        held = paths_held_by_others(self._all_entries, assets_to_move)
        provider = self._provider_for_path(parent)
        cache_root = self._cache_root()
        watch_paths = [parent, target] + [e.folder_path for e in assets_to_move if e.folder_path]
        _watch_guard = self._suppress_watch(watch_paths)
        _watch_guard.__enter__()
        try:
         for entry in assets_to_move:
            old_alias = legacy_asset_key(entry)
            old_mirrored = ''
            old_mat_key = ''
            if cache_root:
                try:
                    from . import hdri_preview
                    old_mirrored = hdri_preview.mirrored_thumb_path(entry, cache_root)
                except Exception:
                    old_mirrored = ''
                if entry.asset_type in ('material', 'node_tree'):
                    try:
                        from . import mat_preview
                        old_mat_key = mat_preview.cache_key_for_entry(entry)
                    except Exception:
                        old_mat_key = ''

            paths_to_move = set()
            try:
                files = entry.library.get_asset_files(entry) or {}
            except Exception as exc:
                move_errors.append('{}: {}'.format(entry.name, exc))
                files = {}
            vals = files.values() if isinstance(files, dict) else files
            members = (entry.metadata or {}).get('members')
            if members:
                # A collapsed entry reports a $F/<UDIM> template that never exists
                # on disk — skip the template values and move the concrete members
                # so the whole sequence/UDIM set goes.
                for p in vals:
                    if p and '<UDIM>' not in p and not _has_frame_token(p):
                        paths_to_move.add(p)
                paths_to_move.update(p for p in members if p)
            else:
                paths_to_move.update(p for p in vals if p)
            pp = getattr(entry, 'preview_path', None)
            if pp and os.path.isfile(pp):
                try:
                    norm_pp = os.path.normcase(os.path.normpath(os.path.abspath(pp)))
                    norm_fp = os.path.normcase(os.path.normpath(os.path.abspath(entry.folder_path)))
                    if norm_pp == norm_fp or norm_pp.startswith(norm_fp + os.sep):
                        paths_to_move.add(pp)
                except Exception:
                    pass

            # Move companion thumbnail and preview files in entry.folder_path and thumbnail subdirs
            cand_stems = set()
            if entry.name:
                cand_stems.add(entry.name.lower())
            meta_file = (entry.metadata or {}).get('file')
            if meta_file:
                cand_stems.add(os.path.splitext(os.path.basename(meta_file))[0].lower())
            for p in vals:
                if p:
                    cand_stems.add(os.path.splitext(os.path.basename(p))[0].lower())

            dirs_to_check = []
            if entry.folder_path and os.path.isdir(entry.folder_path):
                dirs_to_check.append(entry.folder_path)
                try:
                    for sub in os.listdir(entry.folder_path):
                        sub_path = os.path.join(entry.folder_path, sub)
                        if os.path.isdir(sub_path) and sub.lower() in ('thumbnails', 'previews', 'thumbs', '.thumbs'):
                            dirs_to_check.append(sub_path)
                except OSError:
                    pass

            for d in dirs_to_check:
                try:
                    for fname in os.listdir(d):
                        fpath = os.path.join(d, fname)
                        if not os.path.isfile(fpath):
                            continue
                        f_stem, f_ext = os.path.splitext(fname)
                        if f_ext.lower() in ('.png', '.jpg', '.jpeg', '.webp'):
                            f_clean = re.sub(r'(_preview|_thumb|_thumbnail|\.thumb)$', '', f_stem, flags=re.IGNORECASE).lower()
                            if (f_clean in cand_stems or f_stem.lower() in cand_stems
                                    or (d == entry.folder_path and fname.lower() in ('thumbnail.png', 'thumbnail.jpg', 'preview.png', 'preview.jpg'))):
                                paths_to_move.add(fpath)
                except OSError:
                    pass

            if entry.folder_path and os.path.isdir(entry.folder_path):
                try:
                    for fname in os.listdir(entry.folder_path):
                        f_stem, f_ext = os.path.splitext(fname)
                        f_low = f_stem.lower()
                        for cs in cand_stems:
                            if f_low == cs and f_ext.lower() == '.usd':
                                paths_to_move.add(os.path.join(entry.folder_path, fname))
                            elif f_low.startswith(cs + '_') and fs_utils.is_usd_layer_file(fname):
                                paths_to_move.add(os.path.join(entry.folder_path, fname))
                except OSError:
                    pass
            paths_to_move -= obj_mtl.reference_paths(entry)
            paths_to_move = {p for p in paths_to_move
                             if os.path.normcase(os.path.normpath(p)) not in held}

            def _dest_in_target(src_path):
                try:
                    norm_s = os.path.normcase(os.path.normpath(os.path.abspath(src_path)))
                    norm_f = os.path.normcase(os.path.normpath(os.path.abspath(entry.folder_path)))
                    if norm_s.startswith(norm_f + os.sep):
                        rel = os.path.relpath(src_path, entry.folder_path)
                        return os.path.join(target, rel)
                except Exception:
                    pass
                return os.path.join(target, os.path.basename(src_path))

            references_before = set(copied_references)
            moved_before = len(move_pairs)
            attempted_destinations = []
            entry_file_pairs = []
            try:
                obj_mtl.copy_references(entry, target, copied_references)
            except OSError as exc:
                move_errors.append('{}: {}'.format(entry.name, exc))
                continue
            for src in paths_to_move:
                if not os.path.exists(src):
                    continue
                dst = _dest_in_target(src)
                if os.path.exists(dst):
                    move_errors.append(
                        '{}: destination exists'.format(os.path.basename(src)))
                    continue
                try:
                    attempted_destinations.append(dst)
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    shutil.move(src, dst)
                    move_pairs.append((src, dst))
                    entry_file_pairs.append((src, dst))
                    usd_catalog.move_cap_saves(src, dst)
                    session_snapshot.invalidate_paths(_USER_LIBS_FILE, [src, dst])
                except Exception as exc:
                    move_errors.append(
                        '{}: {}'.format(os.path.basename(src), exc))
            if len(move_pairs) == moved_before and not any(os.path.exists(path) for path in attempted_destinations):
                try:
                    obj_mtl.rollback_references(copied_references, references_before)
                except OSError as exc:
                    move_errors.append('{}: {}'.format(entry.name, exc))
            elif entry_file_pairs:
                if cache_root:
                    self._migrate_asset_cache(
                        entry, entry_file_pairs, old_mirrored, old_mat_key,
                        target, provider, cache_root)
                else:
                    entry.folder_path = target
                    if provider:
                        entry.library = provider
                    if getattr(entry, 'preview_path', None):
                        for src, dst in entry_file_pairs:
                            if os.path.normcase(os.path.normpath(entry.preview_path)) == os.path.normcase(os.path.normpath(src)):
                                entry.preview_path = dst
                                break
                identity_relocs.append((entry, old_alias, legacy_asset_key(entry)))
        finally:
            _watch_guard.__exit__(None, None, None)
        if identity_relocs:
            try:
                from .asset_identity import IdentityStore
                IdentityStore().relocate_entries(identity_relocs)
            except Exception:
                pass
        if move_errors:
            hou.ui.displayMessage(
                'Some files could not be moved:\n' + '\n'.join(move_errors[:10]),
                severity=hou.severityType.Warning)

        # Restore selection to the new folder AFTER the rescan — both reload
        # calls clobber a pre-set _saved_scan_path (documented contract).
        new_labels = self._nav_tree.selected_path() + [name]
        provider = self._provider_for_path(parent)
        if provider is not None:
            self._reload_library(provider, force=True)
            self._select_folder_after_reload(target)
        else:
            self._load_libraries(force=True)
            self._saved_scan_path = new_labels

        from .undo_commands import CreateDirectoryCommand
        self._undo_stack.push(CreateDirectoryCommand(
            self, target, move_pairs, favs_before, set(self._favorites)))

    def _on_delete_directory_requested(self, folder: str):
        """Send a user-library sub-directory to the OS recycle bin after confirmation."""
        import hou
        from .fs_utils import move_to_trash
        if not self._folder_is_destroyable(folder):
            return
        # Tally contents so the warning shows what's at risk.
        file_count = 0
        dir_count = 0
        for _root, dirs, files in os.walk(folder):
            file_count += len(files)
            dir_count += len(dirs)
        if file_count or dir_count:
            scope = '{} file{}'.format(file_count, '' if file_count == 1 else 's')
            if dir_count:
                scope += ' and {} sub-folder{}'.format(
                    dir_count, '' if dir_count == 1 else 's')
            msg = ('Move this folder to the Recycle Bin?\n\n'
                   '{}\n\nContains {}.\n\n'
                   'You can restore it from the Recycle Bin.').format(folder, scope)
        else:
            msg = ('Move this empty folder to the Recycle Bin?\n\n'
                   '{}\n\nYou can restore it from the Recycle Bin.').format(folder)
        btn = hou.ui.displayMessage(
            msg,
            buttons=('Delete', 'Cancel'),
            severity=hou.severityType.Warning,
            title='Delete Directory [Soul]',
            default_choice=1,
            close_choice=1,
        )
        if btn != 0:
            return
        provider = self._provider_for_path(folder)
        try:
            move_to_trash(folder)
            session_snapshot.invalidate_paths(_USER_LIBS_FILE, [folder])
        except OSError as e:
            hou.ui.displayMessage(
                'Could not move folder to Recycle Bin:\n{}'.format(e),
                severity=hou.severityType.Error)
            return
        cache_root = self._cache_root()
        if cache_root and getattr(self, '_all_entries', None):
            norm_folder = os.path.normcase(os.path.normpath(folder))
            for e in self._all_entries:
                fp = getattr(e, 'folder_path', None)
                if fp:
                    n_fp = os.path.normcase(os.path.normpath(fp))
                    if n_fp == norm_folder or n_fp.startswith(norm_folder + os.sep):
                        self._purge_asset_cache(e, cache_root, delete_bakes=True)
        if self._drop_favorites_under(folder):
            self._save_favorites_state()
        if self._prune_numbered_override(folder):
            self._save_user_libs_config()
        labels = self._nav_tree.selected_path()
        if labels:
            labels = labels[:-1]
        self._saved_scan_path = labels
        if provider is not None:
            self._reload_library(provider, force=True)
        else:
            self._load_libraries(force=True)

        # _reload_library clobbers _saved_scan_path (line 3069), so when the
        # deleted folder was the active selection, restore_selection silently
        # fails and the grid lingers on stale tiles. Re-anchor to the parent.
        if not self._nav_tree.selectedItems():
            parent = os.path.dirname(os.path.normpath(folder))
            if not (parent and self._nav_tree.select_folder_path(parent)):
                self._nav_entries = []
                self._apply_filter()

    def _on_rename_directory_requested(self, folder: str):
        """Rename a user-library directory (or library root)."""
        import hou
        if not folder or not os.path.isdir(folder):
            return
        current_name = os.path.basename(os.path.normpath(folder))
        parent = os.path.dirname(os.path.normpath(folder))
        from .ui_helpers import prompt_text
        new_name, ok = prompt_text(
            self, 'Rename Directory', 'New name:', text=current_name)
        if not ok:
            return
        new_name = new_name.strip()
        if not new_name or new_name == current_name:
            return
        if any(c in new_name for c in r'\/:*?"<>|'):
            hou.ui.displayMessage(
                'Invalid name. Names cannot contain \\ / : * ? " < > |',
                severity=hou.severityType.Warning)
            return
        target = os.path.join(parent, new_name)
        if os.path.exists(target):
            hou.ui.displayMessage(
                "'{}' already exists.".format(new_name),
                severity=hou.severityType.Warning)
            return
        # Snapshot for undo before any mutation. _user_libs entries are
        # dicts that get edited in-place below.
        libs_before = [dict(e) for e in self._user_libs]
        favs_before = set(self._favorites)
        # Lib-root match: must expand env vars on the config side (raw path
        # may be '$STUDIO/...') and normcase for Windows case differences.
        norm_src = os.path.normcase(os.path.normpath(folder))
        is_library_root = False
        new_lib_label = None
        matched_entry = None
        matched_idx = -1
        entry_snapshot = None
        for _i, entry in enumerate(self._user_libs):
            raw = entry.get('path', '')
            if not raw:
                continue
            expanded = self._expand_path(raw)
            if not expanded:
                continue
            if os.path.normcase(os.path.normpath(expanded)) != norm_src:
                continue
            is_library_root = True
            entry_snapshot = dict(entry)
            # Preserve env-var prefix when the rename is just a basename swap.
            raw_norm = raw.replace('\\', '/').rstrip('/')
            if raw_norm == current_name or raw_norm.endswith('/' + current_name):
                entry['path'] = raw_norm[:-len(current_name)] + new_name
            else:
                entry['path'] = target
            # name migrates AFTER the os.rename succeeds — see below
            new_lib_label = entry.get('name', '')
            matched_entry = entry
            matched_idx = _i
            break
        try:
            os.rename(folder, target)
            usd_catalog.move_cap_saves(folder, target)
            session_snapshot.invalidate_paths(_USER_LIBS_FILE, [folder, target])
        except OSError as e:
            if matched_entry is not None and entry_snapshot is not None:
                matched_entry.clear()
                matched_entry.update(entry_snapshot)
            hou.ui.displayMessage(
                'Could not rename folder:\n{}'.format(e),
                severity=hou.severityType.Error)
            return
        if is_library_root:
            if matched_entry.get('name', '') == current_name:
                # Library named after its folder — rename it through the shared
                # choke point (unique-name check + favorites/disabled/cache re-key).
                matched_entry['name'] = self._migrate_lib_name(
                    current_name, new_name, exclude_row=matched_idx)
                new_lib_label = matched_entry['name']
            self._save_user_libs_config()
            # _user_libs changed — rebuild the libraries-tab table so the
            # path/name cells reflect the new value.
            if hasattr(self, '_lib_table') and self._lib_table is not None:
                self._refresh_lib_table()
        if self._rewrite_favorite_folder(folder, target):
            self._save_favorites_state()
        if self._rewrite_numbered_override(folder, target):
            self._save_user_libs_config()
        labels = self._nav_tree.selected_path()
        if labels:
            replacement = new_lib_label if is_library_root else new_name
            labels = labels[:-1] + [replacement]
        # Selection restore AFTER the reload — both reload calls clobber a
        # pre-set _saved_scan_path (documented contract).
        # Lib-root rename: provider.root is now stale — must rebuild from config.
        if is_library_root:
            self._load_libraries(force=True)
            self._saved_scan_path = labels
        else:
            provider = self._provider_for_path(target)
            if provider is not None:
                self._reload_library(provider, force=True)
                self._select_folder_after_reload(target)
            else:
                self._load_libraries(force=True)
                self._saved_scan_path = labels

        from .undo_commands import RenameDirectoryCommand
        self._undo_stack.push(RenameDirectoryCommand(
            self, folder, target,
            libs_before, [dict(e) for e in self._user_libs],
            favs_before, set(self._favorites)))

    def _confirm_overwrite(self, save_path: str) -> bool:
        key = os.path.normpath(save_path)
        if not os.path.exists(save_path) or key in self._overwrite_ok_session:
            return True
        name = os.path.splitext(os.path.basename(save_path))[0]
        box = QMessageBox(self)
        box.setWindowTitle('Save Asset [Soul]')
        box.setIcon(QMessageBox.Warning)
        box.setText('"{}" already exists in this folder.'.format(name))
        box.setInformativeText('Overwrite it?')
        remember = QCheckBox("Don't ask again for this asset this session")
        box.setCheckBox(remember)
        overwrite_btn = box.addButton('Overwrite', QMessageBox.AcceptRole)
        cancel_btn = box.addButton('Cancel', QMessageBox.RejectRole)
        box.setDefaultButton(cancel_btn)
        box.exec() if _PYSIDE6 else box.exec_()
        if box.clickedButton() is overwrite_btn:
            if remember.isChecked():
                self._overwrite_ok_session.add(key)
            return True
        return False

    def _cap_counted_count(self) -> int:
        """What the Free cap counts toward capacity: every configured library, disabled ones
        included, so a save cannot slip in behind a library this machine has switched off."""
        return usd_catalog.cap_count(self._all_entries, is_countable_entry)

    def _cap_blocks_save(self, n_new: int = 1) -> bool:
        """No quota scan is needed when saving into an unrestricted library."""
        return False

    def _reserve_cap_saves(self, paths) -> bool:
        reason = usd_catalog.reserve_cap_saves_result(paths, self._all_entries, is_countable_entry)
        if not reason:
            return True
        if reason == 'limit':
            self._show_cap_blocked_message()
        else:
            import hou
            message = ('A save to this file is already in progress.' if reason == 'pending'
                       else 'This folder is not in an enabled, writable library. Choose another folder.')
            hou.ui.displayMessage(message, severity=hou.severityType.Warning, title='SoulAssetLib')
        return False

    def _show_cap_blocked_message(self):
        # Compatibility for older callbacks; this edition has no cap prompt.
        return

    def _show_project_vars(self, tab_index: int = 0):
        try:
            for i in range(self._tabs.count()):
                if 'Variable' in self._tabs.tabText(i):
                    self._tabs.setCurrentIndex(i)
                    if hasattr(self, '_project_vars_widget'):
                        self._project_vars_widget.tabs.setCurrentIndex(tab_index)
                        self._project_vars_widget.refresh_variables()
                    return
            from soul_tools.project_vars_ui import show
            show(tab_index=tab_index)
        except Exception as exc:
            import hou
            hou.ui.displayMessage(f'Project Variables: {exc}', severity=hou.severityType.Error)

    def _on_material_presets_requested(self, entry):
        import hou
        from soul_pipeline.material_presets_ui import show
        nodes = hou.selectedNodes()
        folder = getattr(entry, 'folder_path', '') or ''
        if not folder and getattr(entry, 'metadata', None):
            f = entry.metadata.get('file', '')
            if f:
                folder = os.path.dirname(f)
        if not folder:
            folder = self._get_nav_folder()
        if not folder:
            hou.ui.displayMessage('No folder found for material presets.', severity=hou.severityType.Warning)
            return
        node = nodes[0] if len(nodes) == 1 else None
        read_only = not self._is_user_lib_path(folder) or self._is_under_readonly_lib(folder) if folder else False
        try:
            show(folder, node, self, read_only=read_only)
        except Exception as exc:
            hou.ui.displayMessage('Material presets: ' + str(exc))

    def _show_material_presets(self):
        import hou
        from soul_pipeline.material_presets_ui import show
        nodes = hou.selectedNodes()
        folder = self._get_nav_folder()
        if not folder:
            hou.ui.displayMessage('Select a folder in the asset browser first.')
            return
        node = nodes[0] if len(nodes) == 1 else None
        try:
            show(folder, node, self, read_only=not self._is_user_lib_path(folder) or self._is_under_readonly_lib(folder))
        except Exception as exc:
            hou.ui.displayMessage('Material presets: ' + str(exc))

    def _show_material_revisions(self):
        import hou
        from soul_pipeline.revisions import show
        entries = self._grid.selected_entries()
        if len(entries) != 1 or entries[0].asset_type != 'node_tree':
            hou.ui.displayMessage('Select one saved material/network asset card first.')
            return
        entry = entries[0]
        path = entry.metadata.get('file', '')
        show(path, lambda: self._network_asset_changed(entry),
             read_only=not self._is_user_lib_path(path) or self._is_under_readonly_lib(path))

    def _network_asset_changed(self, entry):
        path = entry.metadata.get('file', '')
        session_snapshot.invalidate_paths(_USER_LIBS_FILE, [path])
        if self._auto_thumbnails:
            self._pending_auto_thumb_files.add(os.path.normpath(path))
        provider = self._provider_for_path(path)
        if provider is not None:
            self._reload_library(provider, force=True, changed_paths=[path])

    def _update_selected_material_asset(self):
        import hou
        entries = self._grid.selected_entries()
        if len(entries) != 1:
            hou.ui.displayMessage('Select exactly one saved material asset card to update.')
            return
        self._update_material_asset(list(hou.selectedNodes()), entries[0])

    def _update_material_asset(self, nodes, entry):
        """Existing card-drop action; supports networks, presets and HDA files."""
        import hou
        from . import asset_updates
        path = entry.metadata.get('file', '')
        if entry.asset_type != 'node_tree':
            hou.ui.displayMessage('Drop onto a saved node-network or HDA card to update it. Drop onto empty space to create a new asset.')
            return
        if not self._is_user_lib_path(path) or self._is_under_readonly_lib(path):
            hou.ui.displayMessage('This library is read-only. Save the edited asset to a writable library.')
            return
        try:
            kind = asset_updates.validate(nodes, path)
        except (ValueError, OSError, hou.OperationFailed) as exc:
            hou.ui.displayMessage(str(exc), severity=hou.severityType.Warning)
            return
        detail = ('Houdini may refresh locked instances of this HDA definition.' if kind == 'hda'
                  else 'Existing scene copies are unchanged.')
        if hou.ui.displayMessage('Update "{}" from the dragged nodes?\nThe previous asset will be backed up. {}'.format(entry.name, detail),
                buttons=('Update', 'Cancel'), default_choice=1, close_choice=1, title='Update library asset') != 0:
            return
        if not self._reserve_cap_saves([path]):
            return
        try:
            result = asset_updates.update(nodes, path)
            refresh_errors = {}
            if result['kind'] == 'hda':
                from . import hda_registry
                refresh_errors = hda_registry.install_paths([path], force_reload=True)
                if not refresh_errors:
                    category, name = result['definition']
                    for definition in hou.hda.definitionsInFile(path):
                        if definition.nodeTypeCategory().name() == category and definition.nodeTypeName() == name:
                            definition.setIsPreferred(True)
                            break
            self._network_asset_changed(entry)
            revision = ' (revision {})'.format(result['revision']) if 'revision' in result else ''
            hou.ui.setStatusMessage('Updated {}{}. Previous asset: {}'.format(entry.name, revision, result['backup']))
            if refresh_errors:
                hou.ui.displayMessage('The asset was saved, but Houdini could not refresh its definition:\n' + '\n'.join(refresh_errors.values()), severity=hou.severityType.Warning)
        except Exception as exc:
            hou.ui.displayMessage('Could not update library asset:\n' + str(exc), severity=hou.severityType.Error)
        finally:
            usd_catalog.release_failed_cap_saves([path])


    def _save_selected_material_network(self):
        import hou
        from soul_pipeline.material_networks import is_material_selection
        nodes = list(hou.selectedNodes())
        if not is_material_selection(nodes):
            hou.ui.displayMessage('Select material builders, Material Library nodes, or shader nodes first.')
            return
        self._on_ne_grid_drop(nodes)

    def _save_native_material_network(self, nodes, target_folder):
        import hou
        from soul_pipeline import material_networks
        button, name = hou.ui.readInput(
            'Save this selection as an editable material network.\nAll parameter strings and expressions are preserved.\nAsset name:',
            buttons=('Save', 'Cancel'), title='SoulAssetLib - Save Material Network',
            initial_contents=nodes[0].name() if len(nodes) == 1 else 'material_network')
        if button != 0:
            return
        name = name.strip()
        if not name or name in ('.', '..') or name.endswith('.') or any(c in name for c in '\\/:*?"<>|'):
            hou.ui.displayMessage('Enter a valid filename without path separators.')
            return
        path = os.path.join(target_folder, name + '.json')
        is_update = os.path.exists(path)
        if not is_update and self._cap_blocks_save():
            self._show_cap_blocked_message()
            return
        if not self._confirm_overwrite(path) or not self._reserve_cap_saves([path]):
            return
        try:
            if is_update:
                try:
                    data, _ = material_networks.update(nodes, path)
                except Exception:
                    data = material_networks.save(nodes, path)
            else:
                data = material_networks.save(nodes, path)
            session_snapshot.invalidate_paths(_USER_LIBS_FILE, [path])
            if data.get('external_input_nodes'):
                hou.ui.displayMessage('Saved. Some selected nodes have inputs outside the selection. Include those source nodes when saving if you need their connections.')
        except Exception as exc:
            hou.ui.displayMessage('Material network save failed:\n' + str(exc), severity=hou.severityType.Error)
        finally:
            usd_catalog.release_failed_cap_saves([path])

    def save_network(self, node=None):
        """Save selected network into the networks directory. Returns saved file path or None."""
        import hou
        from soul_pipeline import material_networks
        if node is not None:
            if isinstance(node, (list, tuple, set)):
                nodes = [n for n in node if n is not None]
            else:
                nodes = [node]
        else:
            nodes = list(hou.selectedNodes())
        if not nodes:
            hou.ui.displayMessage('Select a node or network first.', severity=hou.severityType.Warning)
            return None

        target_folder = self._expand_library_var(getattr(self, '_materials_save_dir', '')).strip()
        if not target_folder:
            nav_folder = self._get_nav_folder()
            if nav_folder and self._is_user_lib_path(nav_folder) and not self._is_under_readonly_lib(nav_folder):
                target_folder = nav_folder
            else:
                from .library_folder_dialog import pick_library_folder
                chosen = pick_library_folder(
                    self,
                    self._user_libs,
                    title='Select Folder for Networks',
                    prompt='Choose a library folder to store saved networks:'
                )
                if not chosen:
                    return None
                target_folder = self._expand_library_var(chosen).strip()
                self._materials_save_dir = chosen
                if hasattr(self, '_pref_materials_dir'):
                    self._pref_materials_dir.setText(chosen)
                self._save_user_libs_config()

        try:
            os.makedirs(target_folder, exist_ok=True)
        except OSError as exc:
            hou.ui.displayMessage(f'Could not create folder:\n{exc}', severity=hou.severityType.Error)
            return None

        button, name = hou.ui.readInput(
            'Save this selection as a reusable network.\nAsset name:',
            buttons=('Save', 'Cancel'),
            title='Save Network [Soul]',
            initial_contents=nodes[0].name() if len(nodes) == 1 else 'network'
        )
        if button != 0:
            return None
        name = name.strip()
        if not name or name in ('.', '..') or name.endswith('.') or any(c in name for c in '\\/:*?"<>|'):
            hou.ui.displayMessage('Enter a valid filename without path separators.', severity=hou.severityType.Warning)
            return None

        path = os.path.join(target_folder, name + '.json')
        is_update = os.path.exists(path)
        if not is_update and self._cap_blocks_save():
            self._show_cap_blocked_message()
            return None
        if not self._reserve_cap_saves([path]):
            return None
        try:
            is_mat = material_networks.is_material_selection(nodes)
            if is_update:
                try:
                    data, _ = material_networks.update(nodes, path, material_only=is_mat)
                except Exception:
                    data = material_networks.save(nodes, path, material_only=is_mat)
                msg = f"Updated network '{name}'."
            else:
                data = material_networks.save(nodes, path, material_only=is_mat)
                msg = f"Saved network '{name}'."
            resolved_path = os.path.normpath(path)
            for n in nodes:
                with contextlib.suppress(Exception):
                    n.setUserData('soul_asset_path', resolved_path)
            session_snapshot.invalidate_paths(_USER_LIBS_FILE, [path])
            if self._auto_thumbnails:
                self._pending_auto_thumb_files.add(resolved_path)
            hou.ui.setStatusMessage(msg, severity=hou.severityType.Message)
            if data.get('external_input_nodes'):
                hou.ui.displayMessage('Saved. Some selected nodes have inputs outside the selection. Include those source nodes when saving if you need their connections.')
            prov = self._provider_for_path(target_folder)
            if prov is not None:
                self._reload_library(prov, force=True)
            else:
                self._load_libraries(force=True)
            return resolved_path
        except Exception as exc:
            hou.ui.displayMessage(f'Network save failed:\n{exc}', severity=hou.severityType.Error)
            return None
        finally:
            usd_catalog.release_failed_cap_saves([path])

    save_material = save_network

    def _resolve_asset_for_preset(self, nodes: list):
        """Return (asset_path, capture_nodes) for *nodes*, or ('', nodes) if not yet saved in library."""
        import re as _re
        from .asset_loader import preset_key_path

        def _strip_digits(s: str) -> str:
            return _re.sub(r'[_\-\s]*\d+$', '', s or '').lower()

        # 1. Check soul_asset_path userData on selected nodes or their enclosing containers
        for n in nodes:
            cur = n
            while cur is not None:
                try:
                    ud = cur.userData('soul_asset_path')
                except Exception:
                    ud = None
                if ud and (os.path.exists(ud) or os.path.exists(os.path.dirname(ud))):
                    if cur is not n:
                        return os.path.normpath(ud), [cur]
                    return os.path.normpath(ud), nodes
                try:
                    cur = cur.parent()
                except Exception:
                    break

        # 2. Check if node (or ancestor) is a Digital Asset (HDA)
        for n in nodes:
            cur = n
            while cur is not None:
                try:
                    defn = cur.type().definition()
                    lib_path = defn.libraryFilePath() if defn is not None else ''
                except Exception:
                    lib_path = ''
                if lib_path and lib_path != 'Embedded' and os.path.isfile(lib_path):
                    norm_hda = os.path.normpath(lib_path)
                    # Check if HDA matches a library entry or sits inside a user lib
                    for entry in getattr(self, '_all_entries', ()):
                        ef = (entry.metadata or {}).get('file', '')
                        if ef and os.path.normpath(ef).lower() == norm_hda.lower():
                            return norm_hda, ([cur] if cur is not n else nodes)
                    if self._is_user_lib_path(norm_hda):
                        return norm_hda, ([cur] if cur is not n else nodes)
                try:
                    cur = cur.parent()
                except Exception:
                    break

        # 3. Match against currently loaded library entries by name / node type
        primary = nodes[0]
        try:
            node_name = primary.name()
            node_type = primary.type().name()
        except Exception:
            node_name, node_type = '', ''
        base_name = _strip_digits(node_name)

        for entry in getattr(self, '_all_entries', ()):
            if entry.asset_type not in ('node_tree', 'material', 'model', 'plant', 'atlas'):
                continue
            entry_base = _strip_digits(entry.name)
            if not entry_base or entry_base != base_name:
                continue
            if entry.asset_type == 'node_tree':
                nt_meta = (entry.metadata or {}).get('node_tree_meta', {})
                r_type = nt_meta.get('root_network_type', '')
                if r_type and node_type and r_type != node_type and not node_type.startswith(r_type):
                    continue
            kpath = preset_key_path(entry)
            if kpath:
                return kpath, nodes

        return '', nodes

    def save_preset(self, node=None):
        """Save a parameter preset under the library asset associated with the selected node/network."""
        import hou
        from soul_pipeline import material_presets
        if node is not None:
            if isinstance(node, (list, tuple, set)):
                nodes = [n for n in node if n is not None]
            else:
                nodes = [node]
        else:
            nodes = list(hou.selectedNodes())
        if not nodes:
            hou.ui.displayMessage('Select a node or network first to save a preset.', severity=hou.severityType.Warning)
            return

        asset_path, capture_nodes = self._resolve_asset_for_preset(nodes)
        if not asset_path:
            choice = hou.ui.displayMessage(
                'This node/network is not saved in your library yet.\n\n'
                'Save it to your library first so presets can be stored under it?',
                buttons=('Save Network & Preset', 'Cancel'),
                severity=hou.severityType.Message,
                default_choice=0,
                close_choice=1,
                title='Save Preset [Soul]',
            )
            if choice != 0:
                return
            asset_path = self.save_network(nodes)
            if not asset_path:
                return
            capture_nodes = nodes

        existing_presets = material_presets.list_asset_presets(asset_path)
        default_preset_name = f'Preset {len(existing_presets) + 1}'
        button, name = hou.ui.readInput(
            'Preset version name:',
            buttons=('Save', 'Cancel'),
            title='Save Preset [Soul]',
            initial_contents=default_preset_name,
        )
        if button != 0:
            return
        name = name.strip()
        if not name or name.lower() == 'default':
            hou.ui.displayMessage("Enter a valid preset name (cannot be empty or 'Default').", severity=hou.severityType.Warning)
            return

        try:
            is_update = any(str(p.get('name', '')).strip().lower() == name.lower() for p in existing_presets)
            preset_data = material_presets.capture_for_asset(capture_nodes, name)
            material_presets.save_asset_preset(asset_path, preset_data)
            msg = f"Updated preset '{name}'." if is_update else f"Saved preset '{name}'."
            hou.ui.setStatusMessage(msg, severity=hou.severityType.Message)
            if hasattr(self, '_preview') and self._preview is not None:
                # If the saved asset matches an entry in the library, select its new preset and refresh the side panel
                from .asset_loader import preset_key_path
                cur_entry = getattr(self._preview, '_current_entry', None)
                if cur_entry is not None and preset_key_path(cur_entry).lower() == os.path.normpath(asset_path).lower():
                    cur_entry.metadata['selected_preset'] = name
                self._preview.refresh_presets()
        except Exception as exc:
            hou.ui.displayMessage(f'Failed to save preset:\n{exc}', severity=hou.severityType.Error)

    save_material_preset = save_preset

    def _save_dragged_networks(self, nodes: list, target_folder: str):
        """
        Shared handler for NE → browser drops.

        Behaviour:
          - Every dragged node is a Color SOP or a supported ramp holder:
            write ONE ``.ase`` swatch file (a palette card, not a node asset).
          - Every dragged node is a container (has children): save each one
            individually via ``save_node_tree``.  A single prompt asks the
            user to confirm; each file is named after its node.
          - Anything else (loose nodes, mixed): save the whole selection as
            ONE flat-group asset via ``save_nodes``.
        """
        import hou
        from . import node_serializer

        if not self._is_user_lib_path(target_folder) or self._is_under_readonly_lib(target_folder):    # read-only vendor trees (GSG/Quixel/Fab) must never be written
            hou.ui.displayMessage(
                'This library is read-only — assets can only be saved into your own libraries.',
                severity=hou.severityType.Warning)
            return
        if not nodes:
            hou.ui.displayMessage(
                'Could not determine which nodes were dragged.\n'
                'Select nodes in the NE and try again.',
                severity=hou.severityType.Warning)
            return

        from soul_pipeline.material_networks import is_material_selection
        palette = self._loader.palette_from_nodes(nodes)
        if is_material_selection(nodes):
            self._save_native_material_network(nodes, target_folder)
        elif palette is not None and not any(self._loader._ramp_parm_for(n) for n in nodes):
            self._save_palette(nodes, palette, target_folder)
        elif all(n.children() for n in nodes):
            self._save_containers_individually(nodes, target_folder,
                                               node_serializer)
        else:
            self._save_flat_group(nodes, target_folder, node_serializer)

        prov = self._provider_for_path(target_folder)
        if prov is not None:
            self._reload_library(prov, force=True)
        else:
            self._load_libraries(force=True)

    def _save_containers_individually(self, nodes, target_folder,
                                      node_serializer):
        import hou
        if len(nodes) == 1:
            node = nodes[0]
            btn, name = hou.ui.readInput(
                'Asset name:',
                buttons=('Save', 'Cancel'),
                title='Save Asset [Soul]',
                initial_contents=node.name(),
            )
            if btn != 0 or not name.strip():
                return
            names = [name.strip()]
        else:
            listing = '\n'.join('  • ' + n.name() for n in nodes)
            btn, _ = hou.ui.readInput(
                'Save {} assets individually?\n\n{}'.format(
                    len(nodes), listing),
                buttons=('Save All', 'Cancel'),
                title='Save Assets [Soul]',
            )
            if btn != 0:
                return
            names = [n.name() for n in nodes]

        # Cap-guard only NET-NEW files — overwriting an existing asset at cap must stay allowed.
        n_new = sum(1 for name in names
                    if not os.path.exists(os.path.join(target_folder, name + '.json')))
        if self._cap_blocks_save(n_new):
            self._show_cap_blocked_message()
            return

        failed = []
        for node, name in zip(nodes, names):
            try:
                save_path = os.path.join(target_folder, name + '.json')
                if not self._confirm_overwrite(save_path):
                    continue
                if not self._reserve_cap_saves([save_path]):
                    break
                node_serializer.save_node_tree(node, save_path)
                session_snapshot.invalidate_paths(_USER_LIBS_FILE, [save_path])
                if self._auto_thumbnails:
                    self._pending_auto_thumb_files.add(
                        os.path.normpath(save_path))
            except Exception as e:
                failed.append('{}: {}'.format(name, e))
            finally:
                usd_catalog.release_failed_cap_saves([save_path])

        if failed:
            import hou
            hou.ui.displayMessage(
                'Some saves failed:\n' + '\n'.join(failed),
                severity=hou.severityType.Warning,
            )

    def _save_palette(self, nodes, palette, target_folder):
        import hou
        from .ase_parser import write_ase
        default_name = nodes[0].name() if len(nodes) == 1 else 'palette'
        btn, name = hou.ui.readInput(
            'Palette name ({} colors):'.format(len(palette)),
            buttons=('Save', 'Cancel'),
            title='Save Palette [Soul]',
            initial_contents=default_name,
        )
        if btn != 0 or not name.strip():
            return
        save_path = os.path.join(target_folder, name.strip() + '.ase')
        if not os.path.exists(save_path) and self._cap_blocks_save():
            self._show_cap_blocked_message()
            return
        if not self._confirm_overwrite(save_path):
            return
        if not self._reserve_cap_saves([save_path]):
            return
        try:
            write_ase(save_path, palette)
            session_snapshot.invalidate_paths(_USER_LIBS_FILE, [save_path])
        except Exception as e:
            hou.ui.displayMessage(
                'Save failed:\n{}'.format(e),
                severity=hou.severityType.Error,
            )
            return
        finally:
            usd_catalog.release_failed_cap_saves([save_path])
        hou.ui.setStatusMessage(
            'Saved {} colors to {}.'.format(len(palette), os.path.basename(save_path)),
            severity=hou.severityType.Message)

    def _save_flat_group(self, nodes, target_folder, node_serializer):
        import hou
        parents = {n.parent() for n in nodes}
        if len(parents) > 1:
            hou.ui.displayMessage(
                'Flat-group save requires all selected nodes to share the '
                'same parent network.',
                severity=hou.severityType.Warning)
            return
        default_name = nodes[0].name() if len(nodes) == 1 else 'network'
        btn, name = hou.ui.readInput(
            'Asset name ({} nodes):'.format(len(nodes)),
            buttons=('Save', 'Cancel'),
            title='Save Asset [Soul]',
            initial_contents=default_name,
        )
        if btn != 0 or not name.strip():
            return
        save_path = os.path.join(target_folder, name.strip() + '.json')
        if not os.path.exists(save_path) and self._cap_blocks_save():
            self._show_cap_blocked_message()
            return
        if not self._confirm_overwrite(save_path):
            return
        if not self._reserve_cap_saves([save_path]):
            return
        try:
            node_serializer.save_nodes(nodes, save_path)
            session_snapshot.invalidate_paths(_USER_LIBS_FILE, [save_path])
            if self._auto_thumbnails:
                self._pending_auto_thumb_files.add(
                    os.path.normpath(save_path))
        except Exception as e:
            hou.ui.displayMessage(
                'Save failed:\n{}'.format(e),
                severity=hou.severityType.Error,
            )
        finally:
            usd_catalog.release_failed_cap_saves([save_path])

    def _relativize_to_library_var(self, path: str) -> str:
        from .library_folder_dialog import relativize_path_to_library_var
        return relativize_path_to_library_var(path, self._user_libs)

    def _expand_library_var(self, path: str) -> str:
        from .library_folder_dialog import expand_library_var_path
        return expand_library_var_path(path, self._user_libs)

    def _browse_shader_networks_dir(self):
        from .library_folder_dialog import pick_library_folder
        cur = getattr(self, '_pref_shader_networks_dir', None)
        cur_text = cur.text().strip() if cur else ''
        chosen = pick_library_folder(
            self,
            self._user_libs,
            current_path=cur_text,
            title='Select Shader Networks Save Directory',
            prompt='Choose an existing folder or create a new folder inside your asset libraries for saved shader networks:',
        )
        if chosen:
            if cur:
                cur.setText(chosen)
            if hasattr(self, '_pref_materials_dir') and self._pref_materials_dir and self._pref_materials_dir is not cur:
                self._pref_materials_dir.setText(chosen)
            self._apply_import_settings()

    def _browse_obj_networks_dir(self):
        from .library_folder_dialog import pick_library_folder
        cur = getattr(self, '_pref_obj_networks_dir', None)
        cur_text = cur.text().strip() if cur else ''
        chosen = pick_library_folder(
            self,
            self._user_libs,
            current_path=cur_text,
            title='Select OBJ Networks Save Directory',
            prompt='Choose an existing folder or create a new folder inside your asset libraries for saved OBJ networks:',
        )
        if chosen and cur:
            cur.setText(chosen)
            self._apply_import_settings()

    def _browse_general_networks_dir(self):
        from .library_folder_dialog import pick_library_folder
        cur = getattr(self, '_pref_general_networks_dir', None)
        cur_text = cur.text().strip() if cur else ''
        chosen = pick_library_folder(
            self,
            self._user_libs,
            current_path=cur_text,
            title='Select General Networks Save Directory',
            prompt='Choose an existing folder or create a new folder inside your asset libraries for saved general networks:',
        )
        if chosen and cur:
            cur.setText(chosen)
            self._apply_import_settings()

    def _browse_materials_dir(self):
        self._browse_shader_networks_dir()

    def _browse_material_presets_dir(self):
        from .library_folder_dialog import pick_library_folder
        chosen = pick_library_folder(
            self,
            self._user_libs,
            current_path=self._pref_material_presets_dir.text().strip(),
            title='Select Material Presets Save Directory',
            prompt='Choose an existing folder or create a new folder inside your asset libraries for material parameter presets:',
        )
        if chosen:
            self._pref_material_presets_dir.setText(chosen)
            self._apply_import_settings()

    def _browse_substance_watch_dir(self):
        from .substance_watcher import resolve_downloads_dir
        cur = getattr(self, '_pref_sub_watch_dir', None)
        cur_text = cur.text().strip() if cur else ''
        start = self._expand_path(cur_text) if cur_text else resolve_downloads_dir('')
        chosen = QFileDialog.getExistingDirectory(
            self,
            'Select Substance Downloads Watch Folder',
            start if os.path.isdir(start) else '',
        )
        if chosen and cur:
            cur.setText(os.path.normpath(chosen))
            self._apply_import_settings()

    def _browse_substance_lib_dir(self, attr_name: str, title: str, prompt: str):
        from .library_folder_dialog import pick_library_folder
        cur = getattr(self, attr_name, None)
        cur_text = cur.text().strip() if cur else ''
        chosen = pick_library_folder(
            self,
            self._user_libs,
            current_path=cur_text,
            title=title,
            prompt=prompt,
        )
        if chosen and cur:
            cur.setText(chosen)
            self._apply_import_settings()

    def _browse_substance_models_dir(self):
        self._browse_substance_lib_dir(
            '_pref_sub_models_dir',
            'Select Substance Models Folder',
            'Choose or create a library folder where downloaded Substance models will be extracted:',
        )

    def _browse_substance_textures_dir(self):
        self._browse_substance_lib_dir(
            '_pref_sub_textures_dir',
            'Select Substance Substances Folder',
            'Choose or create a library folder where imported Substance materials/decals/atlases will be stored:',
        )

    def _browse_substance_hdris_dir(self):
        self._browse_substance_lib_dir(
            '_pref_sub_hdris_dir',
            'Select Substance HDRIs Folder',
            'Choose or create a library folder where downloaded Substance HDRIs will be extracted:',
        )

    def _browse_cache(self):
        path = QFileDialog.getExistingDirectory(self, 'Select Thumbnail Cache Folder')
        if path:
            self._pref_cache.setText(path)
            self._apply_prefs()

    def _update_hdri_path_enabled(self):
        enabled = self._pref_preview_use_hdri.isChecked()
        self._pref_preview_hdri_path.setEnabled(enabled)
        self._btn_hdri_browse.setEnabled(enabled)

    def _browse_preview_hdri(self):
        path, _ = QFileDialog.getOpenFileName(
            self, 'Select HDRI File', '',
            'HDRI Files (*.hdr *.exr *.hdri);;All Files (*)')
        if path:
            self._pref_preview_hdri_path.setText(path)
            self._apply_import_settings()

    @staticmethod
    def _migrate_lib_entry(lib):
        """Typeless migration: derive read_only from the legacy `type` field
        (gsg/quixel/fab were the read-only vendors; user/atlas become writable)
        and drop `type`. Idempotent — a config already carrying read_only just
        loses any stale type field."""
        if 'read_only' not in lib:
            lib['read_only'] = (lib.get('type') or 'user').lower() in ('gsg', 'quixel', 'fab')
        lib.pop('type', None)
        return lib

    def _load_user_libs_config(self):
        """Load named preferences while preserving legacy config recovery."""
        cfg = {key: deepcopy(default) for _, key, default in _PREFERENCE_BINDINGS}
        self._config_read_failed = False
        # Fresh machine: seed user_libraries.json from the committed clean-slate
        # template (copy-if-absent only — never overwrites an existing config).
        # The first-run welcome is the sole populator.
        if not os.path.isfile(_USER_LIBS_FILE) and os.path.isfile(_USER_LIBS_TEMPLATE):
            try:
                shutil.copy2(_USER_LIBS_TEMPLATE, _USER_LIBS_FILE)
                self._first_run = True
            except Exception:
                pass
        try:
            if os.path.isfile(_USER_LIBS_FILE):
                with open(_USER_LIBS_FILE, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                if isinstance(data, list):
                    data = {'libraries': data}
                cfg['show_asset_counter'] = bool(data.get('show_asset_counter', cfg['show_asset_counter']))
                libs = list(data.get('libraries', cfg['libraries']))

                # --- migrate old top-level keys ---
                existing_paths = {e.get('path', '') for e in libs}
                gsg_root = data.get('gsg_root', '')
                if gsg_root and gsg_root not in existing_paths:
                    libs.insert(0, {'read_only': True, 'name': 'Greyscalegorilla',
                                    'path': gsg_root, 'notes': ''})
                quixel_root = data.get('quixel_root', '')
                if quixel_root and quixel_root not in existing_paths:
                    libs.insert(0, {'read_only': True, 'name': 'Quixel Bridge',
                                    'path': quixel_root, 'notes': ''})
                for lib in libs:
                    self._migrate_lib_entry(lib)

                # 0.2.0: force Current-Network once onto pre-bump configs; later explicit choices re-save with the flag and are then respected.
                matnet_placement = (data.get('matnet_placement', cfg['matnet_placement'])
                                    if data.get('matnet_default_bumped')
                                    else cfg['matnet_placement'])

                proxy_reduce_pct = int(data.get('proxy_reduce_pct', cfg['proxy_reduce_pct']))
                loaded = {key: data.get(key, cfg[key]) for _, key, _ in _PREFERENCE_BINDINGS}
                loaded.update(
                    libraries=libs,
                    matnet_placement=matnet_placement,
                    proxy_reduce_pct=proxy_reduce_pct,
                    show_asset_counter=cfg['show_asset_counter'],
                )
                return loaded
        except OSError as exc:
            # Transient I/O (NAS hiccup, lock): the file is intact, so run on defaults and never write over it this session.
            self._config_read_failed = True
            try:
                import hou
                hou.ui.displayMessage(
                    'user_libraries.json could not be read ({}). Running with default settings; changes are not saved this session.'.format(exc),
                    severity=hou.severityType.Warning)
            except Exception:
                pass
        except Exception:
            # Every unreadable shape, not just bad JSON: silent defaults here are written over the user's file on the next save.
            with contextlib.suppress(Exception):
                shutil.copy2(_USER_LIBS_FILE, _USER_LIBS_FILE + '.bak')
            # Reset the corrupt config to the clean-slate template and re-run
            # setup so the user can re-point SoulAssetLib at their assets.
            try:
                if os.path.isfile(_USER_LIBS_TEMPLATE):
                    shutil.copy2(_USER_LIBS_TEMPLATE, _USER_LIBS_FILE)
            except Exception:
                pass
            self._first_run = True
            try:
                import hou
                hou.ui.displayMessage(
                    'user_libraries.json could not be read — a backup was saved as .bak and the config was reset. Re-run setup to point SoulAssetLib at your assets.',
                    severity=hou.severityType.Warning)
            except Exception:
                pass
        # No config and no template (e.g. an incomplete export): clean slate —
        # the first-run welcome populates the libraries.
        return cfg

    def _init_preferences(self, cfg):
        for attr, key, _ in _PREFERENCE_BINDINGS:
            setattr(self, attr, cfg[key])
        if self._startup_collection_path in (['@polyhaven-online'], ['Poly Haven'], ['@polyhaven']):
            self._startup_collection_path = []
        if self._default_instance_method not in INSTANCE_METHOD_VALUES:
            self._default_instance_method = DEFAULT_INSTANCE_METHOD
        if self._instancing_sop_mode not in SOP_MODE_VALUES:
            self._instancing_sop_mode = DEFAULT_SOP_MODE

    def _prefs_dict(self) -> dict:
        cfg = {key: getattr(self, attr) for attr, key, _ in _PREFERENCE_BINDINGS}
        cfg['matnet_default_bumped'] = True
        return cfg

    def _save_user_libs_config(self):
        if self._config_read_failed:
            return False
        try:
            data = {}
            with contextlib.suppress(Exception):
                with open(_USER_LIBS_FILE, 'r', encoding='utf-8') as f:
                    data = json.load(f)
            if not isinstance(data, dict):
                data = {}
            for legacy in ('gsg_root', 'quixel_root'):   # folded into libraries on load
                data.pop(legacy, None)
            data.update(self._prefs_dict())
            from .fs_utils import atomic_write_json
            atomic_write_json(_USER_LIBS_FILE, data, indent=2)
            from .library_paths import reconcile
            reconcile(self._user_libs)
            return True
        except Exception:
            return False

    def _discover_themes(self) -> List[str]:
        """List theme bundle names discovered in `_THEMES_DIR`. A theme bundle is
        a subdirectory containing `theme.json`. 'default' is always first;
        returns ['default'] as a built-in fallback if the folder is missing or
        empty so the picker is never empty."""
        names = []
        if os.path.isdir(_THEMES_DIR):
            for entry in os.listdir(_THEMES_DIR):
                bundle_dir = os.path.join(_THEMES_DIR, entry)
                if os.path.isdir(bundle_dir) and os.path.isfile(os.path.join(bundle_dir, 'theme.json')):
                    names.append(entry)
        if 'default' not in names:
            names.append('default')
        names.sort()
        names.remove('default')
        return ['default'] + names

    def _load_theme_only(self, name: str):
        """Mutate the theme singleton + module caches to match the named theme.
        Stashes the bundle's theme.qss path on `self._theme_qss_path` for
        `_apply_theme` to use. Does NOT touch existing widgets."""
        theme.reset_to_defaults(derive_native=(name == 'default'))
        bundle_dir = os.path.join(_THEMES_DIR, name)
        json_path = os.path.join(bundle_dir, 'theme.json')
        if os.path.isfile(json_path):
            theme.load(json_path)
        qss_path = os.path.join(bundle_dir, 'theme.qss')
        self._theme_qss_path = qss_path if os.path.isfile(qss_path) else None
        from . import asset_grid, renderer_icons
        asset_grid._refresh_theme()
        renderer_icons._refresh_theme()
        _refresh_theme()

    def _substitute_theme_tokens(self, qss: str) -> str:
        """Replace `{{token_name}}` placeholders in QSS with current Theme values.
        Unknown placeholders are left intact; Qt parses them as invalid CSS and
        silently drops the affected rule (typo-tolerant)."""
        from dataclasses import fields
        for f in fields(theme):
            qss = qss.replace('{{' + f.name + '}}', str(getattr(theme, f.name)))
        return qss

    def _build_theme_qss(self) -> str:
        """Active theme's panel-root QSS with tokens + bundle_dir substituted,
        or '' for a theme that ships none. Shared by _apply_theme and top-level
        child dialogs (the setup wizard) that must inherit the skin — they're
        separate windows the panel QSS can't cascade into."""
        if not self._theme_qss_path:
            return ''
        try:
            with open(self._theme_qss_path, 'r', encoding='utf-8') as f:
                qss = self._substitute_theme_tokens(f.read())
            bundle_dir = os.path.dirname(self._theme_qss_path).replace('\\', '/')
            return qss.replace('{{bundle_dir}}', bundle_dir)
        except Exception:
            debug_log.exc('theme_qss_load', always=True, path=self._theme_qss_path)
            return ''

    def _register_theme_restyle(self, name: str, callback):
        """Register a restyle step replayed on every theme switch. A widget that
        bakes theme tokens at construction (setStyleSheet, painter pixmaps)
        registers here so _apply_theme need not hand-maintain a list; the
        registry is per-instance so refs don't leak across a panel reopen."""
        self._theme_restyle_steps.append((name, callback))

    def _restyle_widget(self, widget, css: str):
        if widget is not None and widget.styleSheet() != css:
            widget.setStyleSheet(css)
            widget.update()

    def _restyle_collection_search(self):
        if getattr(self, '_collection_field', None) is not None and getattr(self, '_collection_completer', None) is not None:
            self._collection_completer.popup().setStyleSheet(_hou_styled(theme.collection_search_popup_style()))
            self._collection_field._arrow_pm_key = None
            self._collection_field._refresh_arrow_pixmaps()

    def _restyle_combos(self):
        # combo_style bakes the menu tokens at construction — without this
        # a theme switch leaves every dropdown on the previous palette.
        for combo in self.findChildren(_FitComboBox):
            combo._refresh_style()

    def _restyle_lib_table(self):
        _apply_table_style(self._lib_table, theme)
        self._recolor_lib_status_column()

    def _restyle_lib_buttons(self):
        if hasattr(self, '_lib_btn_add') and self._lib_btn_add:
            self._lib_btn_add.setStyleSheet(theme.primary_btn_style())
        for btn in (getattr(self, '_lib_btn_remove', None),
                    getattr(self, '_lib_btn_up', None),
                    getattr(self, '_lib_btn_down', None),
                    getattr(self, '_insp_relative_btn', None),
                    getattr(self, '_insp_slash_btn', None),
                    getattr(self, '_insp_measure_btn', None),
                    getattr(self, '_insp_evict_btn', None)):
            if btn is not None:
                btn.setStyleSheet(theme.secondary_btn_style())

    def _restyle_tag_popup(self):
        self._tag_completer.popup().setStyleSheet(
            _hou_styled(theme.tag_completer_popup_style(self.fontMetrics().height())))

    def _apply_theme(self, name: str):
        """Full live-reload: load tokens, apply panel-root QSS (if the bundle
        ships one), re-style per-widget setStyleSheet sites, repaint painters.

        Qt caches polished styles on widgets — setStyleSheet alone does not
        always invalidate that cache (esp. for backgrounds). After applying
        each stylesheet we toggle a property + unpolish/polish/repaint to
        force re-evaluation."""
        self._load_theme_only(name)

        # Panel-root QSS with theme variables for encapsulation
        base_css = (
            f'QWidget#SoulAssetBrowserPanel, QWidget#SoulBrowserContent {{'
            f' background-color: {theme.window_bg};'
            f' color: {theme.text_primary};'
            f'}}'
        )
        qss = self._build_theme_qss()
        from .theme import set_active_theme_qss
        set_active_theme_qss(qss)  # standalone soul_tools dialogs (Relink/Collect) read this
        full_qss = f"{base_css}\n{qss}" if qss else base_css
        outer = self.parent()
        target = outer if outer is not None else self
        if target.styleSheet() != full_qss:
            target.setStyleSheet(full_qss)
        if outer is not None and self.styleSheet():
            self.setStyleSheet('')

        for step_name, step in self._theme_restyle_steps:
            try:
                step()
            except Exception as e:
                debug_log.exc('theme_restyle_step', always=True, step=step_name)
        for w in (self._grid, self._nav_tree, self):
            try:
                (w.viewport() if hasattr(w, 'viewport') and callable(getattr(w, 'viewport')) else w).update()
            except Exception as e:
                debug_log.exc('theme_repaint', always=True)
        if getattr(self, '_sbsar_editor', None) is not None:
            try:
                self._sbsar_editor.restyle_theme()
            except Exception:
                pass

    def _on_theme_changed(self, index: int):
        name = self._pref_theme.itemData(index) or 'default'
        self._theme_name = name
        self._save_user_libs_config()
        self._apply_theme(name)

    def _build_project_vars_tab(self) -> QWidget:
        tab = QWidget()
        layout = self._tab_root_layout(tab)
        from soul_tools.project_vars_ui import ProjectVarsWidget
        self._project_vars_widget = ProjectVarsWidget(tab)
        self._register_theme_restyle('project_vars', self._project_vars_widget.restyle_theme)
        layout.addWidget(self._project_vars_widget)
        return tab

    def _on_main_tab_changed(self, index: int) -> None:
        self._sync_preview_instance_method(index)
        self._sync_preview_single_usd_node(index)
        if hasattr(self, '_project_vars_widget') and self._tabs.widget(index) == self._project_vars_widget.parent():
            self._project_vars_widget.refresh_variables()

    def _build_prefs_tab(self) -> QWidget:
        from functools import partial
        from .preferences_layout import (
            PreferenceActions, PreferenceColumns, PreferenceForm,
            PreferencePath, SingleLineHint, WrappingCheckBox, disclosure,
        )
        from .ui_helpers import pref_check
        _pref_check = partial(pref_check, checkbox_class=WrappingCheckBox)
        _form = PreferenceForm
        _path_row_layout = PreferencePath
        # label widths scale inside _lbl(); combo caps must scale here too or
        # they clamp the font-scaled FitComboBox content at 2.0 UI scale
        _hs           = self._houdini_ui_scale()
        _LW_TAB       = theme.prefs_geometry_label_w
        _LABEL_W_COL  = theme.prefs_reading_label_w
        _LABEL_W_PAIR = _LABEL_W_COL
        _RG           = theme.prefs_row_gap
        _CW_MAJOR     = int(round(theme.prefs_combo_w_major * _hs))
        _CW_UTIL      = int(round(theme.prefs_combo_w_util * _hs))
        _SP_EXP = (QSizePolicy.Policy.Expanding if _PYSIDE6 else QSizePolicy.Expanding)
        _SP_FXD = (QSizePolicy.Policy.Fixed     if _PYSIDE6 else QSizePolicy.Fixed)

        content = QWidget()
        content.setObjectName('prefs_content')
        content.setAutoFillBackground(False)
        _cl = QVBoxLayout(content)
        _cl.setContentsMargins(theme.gap_xl, theme.gap_xl, theme.gap_xl, theme.gap_xl)
        _cl.setSpacing(0)

        outer_card = QWidget()
        outer_card.setAutoFillBackground(False)
        layout = QVBoxLayout(outer_card)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        _cl.setAlignment(Qt.AlignTop)
        _cl.addWidget(outer_card)

        # Headless theme setting — single modern theme enforced
        self._pref_theme = _FitComboBox()
        self._pref_theme.addItem('Default', 'default')

        # Headless import & USD preferences (settings driven by defaults and asset lib behaviors)
        _MATNET_NET_ITEMS = [
            ('Current Network', 'current'),
            ('Global',      'global'),
            ('OBJ Context', 'obj'),
            ('SOP Context', 'sop'),
        ]
        self._matnet_net_val = {label: val for label, val in _MATNET_NET_ITEMS}
        current_matnet_lbl = {
            'global': 'Global', 'obj': 'OBJ Context', 'sop': 'SOP Context',
        }.get(self._matnet_placement, 'Current Network')
        self._pref_matnet_network = _FitComboBox()
        for label, _ in _MATNET_NET_ITEMS:
            self._pref_matnet_network.addItem(label)
        self._pref_matnet_network.setCurrentText(current_matnet_lbl)

        _ASSIGN_ATTR_ITEMS = [
            ('shop_materialpath', 'shop_materialpath'),
            ('Name Attribute',    'name'),
        ]
        self._assign_attr_val = {label: val for label, val in _ASSIGN_ATTR_ITEMS}
        current_assign_lbl = 'Name Attribute' if self._material_assign_attr == 'name' else 'shop_materialpath'
        self._pref_assign_attr = _FitComboBox()
        for label, _ in _ASSIGN_ATTR_ITEMS:
            self._pref_assign_attr.addItem(label)
        self._pref_assign_attr.setCurrentText(current_assign_lbl)

        self._material_type_val = {label: val for label, val in _MATERIAL_TYPES}
        self._pref_default_material_type = _FitComboBox()
        for label, _ in _MATERIAL_TYPES:
            self._pref_default_material_type.addItem(label)
        self._pref_default_material_type.setCurrentText('Open PBR Material')

        _BUMP_MODE_ITEMS = [
            ('Normal Map',   'normal_substitute'),
            ('Bump Map',     'prefer_bump'),
            ('Displacement', 'displacement'),
        ]
        self._bump_mode_val = {label: val for label, val in _BUMP_MODE_ITEMS}
        self._pref_bump_mode = _FitComboBox()
        for label, _ in _BUMP_MODE_ITEMS:
            self._pref_bump_mode.addItem(label)
        self._pref_bump_mode.setCurrentText({'prefer_bump': 'Bump Map', 'displacement': 'Displacement'}.get(self._bump_mode, 'Normal Map'))

        _USD_MODE_ITEMS = [
            ('Auto',              'auto'),
            ('SOP Create',        'sopcreate'),
            ('Component Builder', 'component_builder'),
            ('Bake .usd',         'bake'),
        ]
        self._usd_mode_val   = {label: val for label, val in _USD_MODE_ITEMS}
        self._usd_mode_label = {val: label for label, val in _USD_MODE_ITEMS}
        self._pref_usd_mode = _FitComboBox()
        for label, _ in _USD_MODE_ITEMS:
            self._pref_usd_mode.addItem(label)
        self._pref_usd_mode.setCurrentText(self._usd_mode_label.get(self._usd_import_mode, 'Auto'))

        _LOD_ITEMS = [
            ('LOD 0 (highest detail)', 'lod0'),
            ('Lowest Detail',          'lowest'),
            ('High / Source Mesh',     'high'),
        ]
        self._default_lod_val   = {label: val for label, val in _LOD_ITEMS}
        self._default_lod_label = {val: label for label, val in _LOD_ITEMS}
        self._pref_default_lod = _FitComboBox()
        for label, _ in _LOD_ITEMS:
            self._pref_default_lod.addItem(label)
        self._pref_default_lod.setCurrentText(self._default_lod_label.get(self._default_lod, 'LOD 0 (highest detail)'))

        _UV_MODE_ITEMS = [('UV', 'uv'), ('Triplanar', 'triplanar')]
        self._uv_mode_val = {label: val for label, val in _UV_MODE_ITEMS}
        self._pref_uv_mode = _FitComboBox()
        for label, _ in _UV_MODE_ITEMS:
            self._pref_uv_mode.addItem(label)
        self._pref_uv_mode.setCurrentText('Triplanar' if self._uv_mode == 'triplanar' else 'UV')

        _USD_COMPOSE_ITEMS  = [('Reference', 'reference'), ('Sublayer', 'sublayer')]
        self._usd_compose_val   = {label: val for label, val in _USD_COMPOSE_ITEMS}
        self._usd_compose_label = {val: label for label, val in _USD_COMPOSE_ITEMS}
        self._pref_usd_compose = _FitComboBox()
        for label, _ in _USD_COMPOSE_ITEMS:
            self._pref_usd_compose.addItem(label)
        self._pref_usd_compose.setCurrentText(self._usd_compose_label.get(self._usd_compose_mode, 'Reference'))

        self._pref_prefer_cached = QCheckBox('Use Baked Cache')
        self._pref_prefer_cached.setChecked(self._prefer_cached_usd)

        self._pref_proxy_reduce = QDoubleSpinBox()
        self._pref_proxy_reduce.setValue(self._proxy_reduce_pct)

        self._pref_prefer_mtlx_builder = QCheckBox('Prefer Mtlx Builder')
        self._pref_prefer_mtlx_builder.setChecked(False)

        self._pref_combine_crowd_refs = QCheckBox('Single USD Node')
        self._pref_combine_crowd_refs.setChecked(self._combine_crowd_references)

        self._pref_active_geo = QCheckBox('Import Into Active Network')
        self._pref_active_geo.setChecked(self._import_into_active_geo)

        self._pref_default_create_instances = QCheckBox('Default Create Instances')
        self._pref_default_create_instances.setChecked(self._default_create_instances)

        self._pref_instance_method = _FitComboBox()
        for label, value in INSTANCE_METHOD_ITEMS:
            self._pref_instance_method.addItem(label, value)
        method_index = self._pref_instance_method.findData(self._default_instance_method)
        self._pref_instance_method.setCurrentIndex(max(0, method_index))

        self._pref_instancing_sop_mode = _FitComboBox()
        for label, value in SOP_MODE_ITEMS:
            self._pref_instancing_sop_mode.addItem(label, value)
        sop_mode_index = self._pref_instancing_sop_mode.findData(self._instancing_sop_mode)
        self._pref_instancing_sop_mode.setCurrentIndex(max(0, sop_mode_index))

        self._pref_ask_scatter_pieces = QCheckBox('Ask Multi-Piece Scatter')
        self._pref_ask_scatter_pieces.setChecked(self._ask_scatter_pieces)

        self._pref_use_absolute_paths = QCheckBox('Force Absolute File Paths')
        self._pref_use_absolute_paths.setChecked(self._use_absolute_paths)

        self._pref_mat_path_relative = QCheckBox('Relative Material Node Path')
        self._pref_mat_path_relative.setChecked(self._mat_path_relative)

        self._pref_usd_cache_to_hip = QCheckBox('Cache to $HIP')
        self._pref_usd_cache_to_hip.setChecked(self._usd_cache_to_hip)

        self._pref_usd_renderer_suffix = QCheckBox('Add Renderer Suffix')
        self._pref_usd_renderer_suffix.setChecked(self._usd_renderer_suffix)

        self._pref_cleanup_after_bake = QCheckBox('Clean Up After Bake')
        self._pref_cleanup_after_bake.setChecked(self._cleanup_after_bake)

        self._pref_show_nav_counts = QCheckBox('Show Asset Counts')
        self._pref_show_nav_counts.setChecked(self._show_nav_counts)

        self._pref_show_skipped = QCheckBox('Show Unscanned Folders')
        self._pref_show_skipped.setChecked(machine_config.show_skipped_dirs())

        self._pref_show_counter = QCheckBox('Show Asset Count Footer')
        self._pref_show_counter.setChecked(self._show_asset_counter)

        self._pref_prefer_16bit = QCheckBox('Prefer 16-bit Textures')
        self._pref_prefer_16bit.setChecked(self._prefer_16bit)

        self._pref_tex_name_from_file = QCheckBox('Name Texture Nodes After File')
        self._pref_tex_name_from_file.setChecked(self._tex_name_from_file)

        self._pref_viewport_drop_component = QCheckBox('Viewport Drop Targets Hit Component')
        self._pref_viewport_drop_component.setChecked(self._viewport_drop_component)

        try:
            from soul_dragdrop.service import _load_enabled
            _ext_drops_on = _load_enabled()
        except Exception:
            _ext_drops_on = True
        self._pref_external_drops = QCheckBox('Handle External File Drops')
        self._pref_external_drops.setChecked(_ext_drops_on)

        self._pref_debug_logging = QCheckBox('Debug Logging')
        self._pref_debug_logging.setChecked(self._debug_logging)

        self._pref_numbered_files = _FitComboBox()
        for label in ('Auto-detect', 'Group as Sequences', 'Keep Files Separate'):
            self._pref_numbered_files.addItem(label)
        self._pref_numbered_files.setCurrentText(
            {'auto': 'Auto-detect', 'frames': 'Group as Sequences', 'files': 'Keep Files Separate'}.get(self._numbered_files_default, 'Auto-detect')
        )
        self._pref_on_top = QCheckBox('Keep Window Above Other Apps')
        self._pref_display_toggle = None

        # ─── Networks ─────────────────────────────────────────────────────────
        mat_sec = _section(layout, 'Networks', first=True)
        mat_form = _form()

        self._pref_obj_networks_dir = QLineEdit()
        self._pref_obj_networks_dir.setText(getattr(self, '_obj_networks_save_dir', '') or '')
        self._pref_obj_networks_dir.setPlaceholderText('Default folder for OBJ networks ($SAL/Networks/OBJ)...')
        self._pref_obj_networks_dir.setToolTip('Directory where OBJ level networks (.json) will be saved.')
        self._pref_obj_networks_dir.editingFinished.connect(self._apply_import_settings)

        btn_browse_obj = QPushButton('...')
        btn_browse_obj.setFixedWidth(int(round(30 * _hs)))
        btn_browse_obj.setStyleSheet(theme.secondary_btn_style())
        btn_browse_obj.clicked.connect(self._browse_obj_networks_dir)

        self._pref_shader_networks_dir = QLineEdit()
        self._pref_shader_networks_dir.setText(getattr(self, '_shader_networks_save_dir', '') or getattr(self, '_materials_save_dir', '') or '')
        self._pref_shader_networks_dir.setPlaceholderText('Default folder for Shader networks ($SAL/Networks/Shaders)...')
        self._pref_shader_networks_dir.setToolTip('Directory where Shader / Material networks (.json) will be saved.')
        self._pref_shader_networks_dir.editingFinished.connect(self._apply_import_settings)

        btn_browse_shader = QPushButton('...')
        btn_browse_shader.setFixedWidth(int(round(30 * _hs)))
        btn_browse_shader.setStyleSheet(theme.secondary_btn_style())
        btn_browse_shader.clicked.connect(self._browse_shader_networks_dir)

        self._pref_general_networks_dir = QLineEdit()
        self._pref_general_networks_dir.setText(getattr(self, '_general_networks_save_dir', '') or '')
        self._pref_general_networks_dir.setPlaceholderText('Default folder for General networks ($SAL/Networks)...')
        self._pref_general_networks_dir.setToolTip('Directory where general / unclassified networks (.json) will be saved.')
        self._pref_general_networks_dir.editingFinished.connect(self._apply_import_settings)

        btn_browse_general = QPushButton('...')
        btn_browse_general.setFixedWidth(int(round(30 * _hs)))
        btn_browse_general.setStyleSheet(theme.secondary_btn_style())
        btn_browse_general.clicked.connect(self._browse_general_networks_dir)

        self._pref_materials_dir = self._pref_shader_networks_dir
        self._pref_material_presets_dir = QLineEdit()
        self._pref_material_presets_dir.setText(getattr(self, '_material_presets_save_dir', '') or '')
        self._pref_material_presets_dir.setVisible(False)

        mat_form.addRow(_lbl('OBJ Networks:', _LW_TAB), _path_row_layout(self._pref_obj_networks_dir, btn_browse_obj))
        mat_form.addRow(_lbl('Shader Networks:', _LW_TAB), _path_row_layout(self._pref_shader_networks_dir, btn_browse_shader))
        mat_form.addRow(_lbl('General Networks:', _LW_TAB), _path_row_layout(self._pref_general_networks_dir, btn_browse_general))
        mat_sec.addWidget(_form_col(mat_form))

        self._import_widgets = {}
        self._geo_format_cards = {}
        self._pref_simple_import = None
        self._pref_split_pieces = None

        # ─── Caching ─────────────────────────────────────────────────────────
        cache_sec = _section(layout, 'Caching')
        cache_form = _form()

        # Headless compatibility controls for removed options
        self._ondemand_machine_chk = _pref_check('On-Demand', _ondemand_cache_allowed(), '', None)
        self._trust_cloud_cache_chk = _pref_check('Trust Cloud', _cloud_cache_trusted(), '', None)
        self._pref_prefetch = _pref_check('Prefetch', self._prefetch_enabled, '', None)
        self._pref_cache = QLineEdit()
        self._pref_cache.setText(self._thumbnail_cache_path)
        self._pref_label_align = _FitComboBox()
        self._pref_preview_simple_sphere = _pref_check('Simple Sphere', False, '', None)
        self._pref_preview_use_hdri = _pref_check('Use HDRI', False, '', None)
        self._pref_preview_hdri_path = QLineEdit()

        self._btn_cache = QPushButton('Generate / Cache All Thumbnails')
        self._btn_cache.setToolTip(
            'Generate missing HDRI/texture previews and cache existing images.\n'
            'Missing model/material previews use the configured renderer.\n'
            'Unavailable sources and conversion failures are reported.')
        self._btn_cache.clicked.connect(self._start_cache)
        self._btn_clear_cache = QPushButton('Clear Cache')
        self._btn_clear_cache.setToolTip('Deletes all cached and generated thumbnails.')
        self._btn_clear_cache.clicked.connect(self._clear_cache)
        self._btn_cache.setMinimumWidth(self._btn_cache.sizeHint().width())
        self._btn_clear_cache.setMinimumWidth(self._btn_clear_cache.sizeHint().width())

        self._pref_auto_thumbnails = _pref_check(
            'Auto-generate on Save', self._auto_thumbnails,
            'Automatically render a geometry thumbnail when a 3D asset is\n'
            'saved into the browser via "Save Asset…". Right-click →\n'
            'Generate Thumbnail remains available regardless of this setting.',
            self._apply_import_settings)

        cache_btns_layout = QHBoxLayout()
        cache_btns_layout.setContentsMargins(0, 0, 0, 0)
        cache_btns_layout.setSpacing(theme.gap_md)
        cache_btns_layout.addWidget(self._btn_cache)
        cache_btns_layout.addWidget(self._btn_clear_cache)
        cache_btns_layout.addStretch(1)

        cache_sec.addLayout(cache_btns_layout)
        cache_sec.addSpacing(theme.gap_sm)
        cache_sec.addWidget(self._pref_auto_thumbnails)

        self._cache_label = QLabel('')
        self._cache_label.setObjectName('cache_label')
        self._cache_label.setStyleSheet(theme.muted_label_style())
        self._register_theme_restyle('cache_label',
            lambda: self._restyle_widget(self._cache_label, theme.muted_label_style()))
        self._cache_label.setVisible(False)
        self._cache_label.setWordWrap(True)
        sp = self._cache_label.sizePolicy()
        sp.setVerticalPolicy(QSizePolicy.Policy.Preferred if _PYSIDE6 else QSizePolicy.Preferred)
        self._cache_label.setSizePolicy(sp)
        cache_sec.addWidget(self._cache_label)

        # ─── Poly Haven ──────────────────────────────────────────────────────
        from .polyhaven_paths import PREFERRED_MAP_CHOICES as _PH_MAPS
        ph_sec = _section(layout, 'Poly Haven')
        ph_form = _form()
        self._pref_ph_model_fmt = _FitComboBox()
        self._pref_ph_model_fmt.addItems(['USD', 'FBX', 'GLTF', 'BLEND'])
        self._pref_ph_model_fmt.setCurrentText(
            self._polyhaven_preferred_model_format
            if self._polyhaven_preferred_model_format in ('USD', 'FBX', 'GLTF', 'BLEND')
            else 'USD'
        )
        self._pref_ph_model_fmt.setToolTip('Default 3D format selected when inspecting Poly Haven models.')
        self._pref_ph_model_fmt.currentIndexChanged.connect(self._apply_import_settings)
        self._pref_ph_tex_res = _FitComboBox()
        self._pref_ph_tex_res.addItems(['1K', '2K', '4K', '8K'])
        self._pref_ph_tex_res.setCurrentText(
            self._polyhaven_preferred_tex_res
            if self._polyhaven_preferred_tex_res in ('1K', '2K', '4K', '8K')
            else '4K'
        )
        self._pref_ph_tex_res.setToolTip('Default texture/model resolution selected when inspecting Poly Haven assets.')
        self._pref_ph_tex_res.currentIndexChanged.connect(self._apply_import_settings)
        ph_form.addRow(_lbl('Preferred Model Format:', _LW_TAB), self._pref_ph_model_fmt)
        ph_form.addRow(_lbl('Preferred Resolution:', _LW_TAB), self._pref_ph_tex_res)
        ph_sec.addWidget(_form_col(ph_form))

        ph_maps_lbl = QLabel('Texture Maps to Download:')
        ph_maps_lbl.setStyleSheet(theme.muted_label_style())
        ph_sec.addWidget(ph_maps_lbl)
        ph_maps_grid = QGridLayout()
        ph_maps_grid.setContentsMargins(0, 0, 0, 0)
        ph_maps_grid.setHorizontalSpacing(theme.gap_lg)
        ph_maps_grid.setVerticalSpacing(theme.gap_xs)
        self._pref_ph_map_checks = {}
        pref_map_set = set(self._polyhaven_preferred_maps or ())
        for idx, (m_key, m_lbl) in enumerate(_PH_MAPS):
            chk = QCheckBox(m_lbl)
            chk.setChecked(m_key in pref_map_set)
            chk.toggled.connect(lambda _=False: self._apply_import_settings())
            ph_maps_grid.addWidget(chk, idx // 3, idx % 3)
            self._pref_ph_map_checks[m_key] = chk
        ph_sec.addLayout(ph_maps_grid)

        # ─── Substance ───────────────────────────────────────────────────────
        sub_sec = _section(layout, 'Substance')
        sub_form = _form()

        def _make_sub_path_row(attr_val: str, placeholder: str, tooltip: str, browse_slot):
            le = QLineEdit()
            le.setText(getattr(self, attr_val, '') or '')
            le.setPlaceholderText(placeholder)
            le.setToolTip(tooltip)
            le.editingFinished.connect(self._apply_import_settings)
            btn = QPushButton('...')
            btn.setFixedWidth(int(round(30 * _hs)))
            btn.setStyleSheet(theme.secondary_btn_style())
            btn.clicked.connect(browse_slot)
            return le, _path_row_layout(le, btn)

        self._pref_sub_watch_dir, sub_watch_row = _make_sub_path_row(
            '_substance_watch_dir',
            'Auto-detect Downloads folder when empty...',
            'Downloads folder to watch for new Substance assets (.sbsar, .fbx, .usd, .exr). Leave empty to use your OS Downloads folder.',
            self._browse_substance_watch_dir,
        )
        self._pref_sub_models_dir, sub_models_row = _make_sub_path_row(
            '_substance_models_dir',
            'Optional library folder for models ($SAL/Models)...',
            'Target folder for imported Substance 3D models (.fbx / .usd).',
            self._browse_substance_models_dir,
        )
        self._pref_sub_textures_dir, sub_textures_row = _make_sub_path_row(
            '_substance_textures_dir',
            'Optional library folder for substances ($SAL/Substances)...',
            'Target folder for baked texture maps exported from .sbsar materials, decals, and atlases.',
            self._browse_substance_textures_dir,
        )
        self._pref_sub_hdris_dir, sub_hdris_row = _make_sub_path_row(
            '_substance_hdris_dir',
            'Optional library folder for HDRIs ($SAL/HDRIs)...',
            'Target folder for imported Substance HDRIs (.exr).',
            self._browse_substance_hdris_dir,
        )

        sub_form.addRow(_lbl('Watch Downloads:', _LW_TAB), sub_watch_row)
        sub_form.addRow(_lbl('Models Folder:', _LW_TAB), sub_models_row)
        sub_form.addRow(_lbl('Substances Folder:', _LW_TAB), sub_textures_row)
        sub_form.addRow(_lbl('HDRIs Folder:', _LW_TAB), sub_hdris_row)
        sub_sec.addWidget(_form_col(sub_form))

        self._pref_sub_delete_archive = _pref_check(
            'Move downloaded file to Recycle Bin after import',
            bool(self._substance_delete_archive),
            'Send imported Substance asset files (.sbsar, .fbx, .usd, .exr) in Downloads to the Recycle Bin automatically.',
            self._apply_import_settings,
        )
        sub_sec.addSpacing(theme.gap_sm)
        sub_sec.addWidget(self._pref_sub_delete_archive)

        # ─── Edition (absent from beta zips together with the module) ─────────
        _resets = [
            (self._pref_obj_networks_dir,         lambda: self._pref_obj_networks_dir.setText('')),
            (self._pref_shader_networks_dir,      lambda: self._pref_shader_networks_dir.setText('')),
            (self._pref_general_networks_dir,     lambda: self._pref_general_networks_dir.setText('')),
            (self._pref_sub_watch_dir,            lambda: self._pref_sub_watch_dir.setText('')),
            (self._pref_sub_models_dir,           lambda: self._pref_sub_models_dir.setText('')),
            (self._pref_sub_textures_dir,         lambda: self._pref_sub_textures_dir.setText('')),
            (self._pref_sub_hdris_dir,            lambda: self._pref_sub_hdris_dir.setText('')),
            (self._pref_auto_thumbnails,          lambda: self._pref_auto_thumbnails.setChecked(True)),
        ]
        for w, fn in _resets:
            if w is not None:
                self._install_pref_reset(w, lambda _fn=fn: (_fn(), self._apply_import_settings()))
        for fmt in _GEO_FORMATS:
            defaults = _DEFAULT_IMPORT_SETTINGS.get(fmt, {})
            widgets  = self._import_widgets.get(fmt, {})
            for key, default_val in defaults.items():
                w = widgets.get(key)
                if w is None:
                    continue
                if isinstance(w, QCheckBox):
                    self._install_pref_reset(w, lambda _w=w, _v=default_val: (_w.setChecked(bool(_v)), self._apply_import_settings()))
                elif isinstance(w, _FitComboBox):
                    lbl = _MATCHSIZE_LBL.get(default_val, str(default_val))
                    self._install_pref_reset(w, lambda _w=w, _l=lbl: (_w.setCurrentText(_l), self._apply_import_settings()))
                elif hasattr(w, 'setValue'):
                    self._install_pref_reset(w, lambda _w=w, _v=default_val: (_w.setValue(_v), self._apply_import_settings()))

        # ─── Footer ───────────────────────────────────────────────────────────
        self._pref_diagnostics_toggle = None
        layout.addSpacing(theme.prefs_footer_gap)
        layout.addWidget(_sep())
        layout.addSpacing(theme.gap_md)
        reset_btn = QPushButton('Reset to Defaults')
        reset_btn.setToolTip(
            'Restore all preferences to factory defaults.\n'
            'Library paths are not affected.\n'
            'Tip: Ctrl+MMB on any individual setting to reset just that one.')
        reset_btn.clicked.connect(self._reset_prefs_to_defaults)
        _hint = SingleLineHint('Ctrl+MMB on any control to reset individually')
        _hint.setStyleSheet(theme.muted_label_style())
        layout.addWidget(PreferenceActions([_hint, reset_btn], gap=theme.gap_xl, center_items=True))
        layout.addStretch()

        compact_combos = {w for w in (getattr(self, '_pref_split_pieces', None),) if w is not None}
        compact_combos.update(w['matchsize'] for w in getattr(self, '_import_widgets', {}).values())
        standard_combos = (self._pref_matnet_network, self._pref_assign_attr,
                           self._pref_bump_mode,
                           self._pref_uv_mode, self._pref_default_lod, self._pref_usd_mode,
                           self._pref_usd_compose)
        standard_width = min(_CW_MAJOR, max(round(theme.prefs_combo_w_min * _hs),
                                            max(c.minimumSizeHint().width() for c in standard_combos)))
        for combo in content.findChildren(_FitComboBox):
            width = min(_CW_UTIL, round(standard_width * theme.prefs_compact_ratio)) if combo in compact_combos else standard_width
            combo.setProperty('prefs_width', width)
            combo.setProperty('prefs_min_width', round(theme.prefs_field_min_w * _hs))
            combo.setProperty('prefs_font_height', combo.fontMetrics().height())
            combo.setMaximumWidth(width)
            combo.updateGeometry()
        for label in content.findChildren(QLabel):
            label.setWordWrap(not isinstance(label, SingleLineHint))

        scroll = QScrollArea()
        scroll.setObjectName('prefs_scroll')
        scroll.setWidgetResizable(True)
        scroll.setFrameStyle(0)
        scroll.setLineWidth(0)
        scroll.setMidLineWidth(0)
        scroll.setAutoFillBackground(False)
        scroll.viewport().setAutoFillBackground(False)
        scroll.setWidget(content)

        prefs_pane = QWidget()
        prefs_pane.setAutoFillBackground(False)
        pane_l = QVBoxLayout(prefs_pane)
        pane_l.setContentsMargins(0, 0, 0, 0)
        pane_l.setSpacing(0)
        pane_l.addWidget(scroll)

        wrapper, wl = self._tab_surface()
        self._prefs_wrapper = wrapper
        self._register_theme_restyle('prefs_cards',
            lambda: self._restyle_widget(self._prefs_wrapper, _section_card_style(theme)))
        wl.addWidget(prefs_pane)

        tab = QWidget()
        tl = self._tab_root_layout(tab, top_offset=True)
        tl.addWidget(wrapper)
        return tab

    # ------------------------------------------------------------------
    # View controls
    # ------------------------------------------------------------------

    def _toggle_view(self):
        px = getattr(self, '_view_icon_px', 14)
        if self._in_grid_mode:
            self._grid.set_view_mode('list')
            self._btn_view.setIcon(_make_view_icon('grid', px))
            self._btn_view.setToolTip('Switch to grid view')
        else:
            self._grid.set_view_mode('grid')
            self._btn_view.setIcon(_make_view_icon('list', px))
            self._btn_view.setToolTip('Switch to list view')
        self._in_grid_mode = not self._in_grid_mode

    def _toggle_flat_mode(self):
        self._flat_mode = not self._flat_mode
        self._btn_flat.setChecked(self._flat_mode)
        self._btn_flat.setToolTip(
            'Showing individual texture maps — click to show grouped sets' if self._flat_mode
            else 'Show individual texture maps instead of grouped sets'
        )
        self._apply_filter()

    def _toggle_browse_mode(self):
        self._browse_mode = not self._browse_mode
        self._btn_browse.setChecked(self._browse_mode)
        self._btn_browse.setToolTip(
            'Browse mode ON — click to show all descendant assets'
            if self._browse_mode
            else 'Browse mode: show only this folder\'s contents (folders + assets at this level)'
        )
        self._apply_filter()

    def _on_thumb_size_changed(self, size: int):
        self._grid.set_thumb_size(size)

    def _toggle_nav(self):
        if self._nav_visible:
            self._nav_saved_size = self._splitter.sizes()[0] or self._nav_saved_size
            # Drop the nav's placeholder-readable min (set in _squeeze_toolbar) so
            # setSizes(0, ...) actually collapses it — mirrors the preview pane.
            self._nav_tree.setMinimumWidth(0)
            self._splitter.setSizes([0, 9999, self._splitter.sizes()[2]])
        else:
            self._splitter.setSizes([self._nav_saved_size, 9999, self._splitter.sizes()[2]])
        self._nav_visible = not self._nav_visible
        self._splitter.handle(1).update()
        self._squeeze_toolbar()

    def _toggle_preview(self):
        if self._preview_visible:
            self._preview_saved_size = self._splitter.sizes()[2] or self._preview_saved_size
            # Drop the scroll area's min width so setSizes(..., 0) actually
            # collapses it. Without this, the 290 min-width clamps the
            # splitter to 290 and the panel never collapses — leaving the
            # handle arrow out of sync with the visible state.
            self._preview_scroll.setMinimumWidth(0)
            self._splitter.setSizes([self._splitter.sizes()[0], 9999, 0])
        else:
            self._preview_scroll.setMinimumWidth(self._preview_min_width)
            self._splitter.setSizes([self._splitter.sizes()[0], 9999, self._preview_saved_size])
        self._preview_visible = not self._preview_visible
        self._splitter.handle(2).update()

    def _on_splitter_moved(self, pos: int, index: int):
        """Re-sync handle arrows when the user drags a splitter all the way
        shut or back open. Runs on every drag tick but only acts on state flips."""
        # A manual drag is the user's chosen layout — stop the provisional
        # first-show re-fit from later snapping it back to the defaults.
        self._splitter_fit_provisional = False
        sizes = self._splitter.sizes()
        nav_now_visible = sizes[0] > 0
        if nav_now_visible != self._nav_visible:
            self._nav_visible = nav_now_visible
            if nav_now_visible:
                self._nav_saved_size = sizes[0]
            self._splitter.handle(1).update()
        prev_now_visible = sizes[2] > 0
        if prev_now_visible != self._preview_visible:
            self._preview_visible = prev_now_visible
            if prev_now_visible:
                self._preview_saved_size = sizes[2]
            self._splitter.handle(2).update()
        # Keep the collections field flush with the nav pane as it's dragged.
        self._squeeze_toolbar()

    # ------------------------------------------------------------------
    # Flat / grouped entry management
    # ------------------------------------------------------------------

    @property
    def _active_entries(self) -> List[AssetEntry]:
        if self._flat_mode and not self._all_entries_flat:
            # Rebuilt HERE so every reset site (scan finish, cap flip) can just clear
            # the list; otherwise Maps mode shows an empty grid until it's toggled twice.
            self._all_entries_flat = self._build_flat_entries(self._all_entries)
        return self._all_entries_flat if self._flat_mode else self._all_entries

    def _build_flat_entries(self, entries: List[AssetEntry]) -> List[AssetEntry]:
        """Expand material entries into one texture entry per channel map."""
        _IMG_EXTS = {'.jpg', '.jpeg', '.png'}
        _cr = self._cache_root()
        flat = []
        for entry in entries:
            if entry.asset_type not in ('material', 'pbr') or not is_writable_library(entry.library):
                flat.append(entry)
                continue
            # Non-image channels fall back to the parent material's preview, so
            # resolve it now (preview backfill is lazy and may not have run yet).
            self._resolve_preview_for(entry, _cr)
            channels  = entry.metadata.get('channels', {})
            if not channels:
                # Reader-shaped materials (foreign GSG/Quixel in a writable lib)
                # resolve channels lazily at load, not in metadata — keep the
                # material itself rather than expanding to nothing.
                flat.append(entry)
                continue
            res_list  = entry.metadata.get('resolutions', ['Auto'])
            best_res  = res_list[0] if res_list else 'Auto'
            for ch, res_map in channels.items():
                if not res_map:
                    continue
                if best_res in res_map:
                    fpath = res_map[best_res]
                elif 'Auto' in res_map:
                    fpath = res_map['Auto']
                else:
                    fpath = next(iter(res_map.values()))
                ext     = os.path.splitext(fpath)[1].lower()
                preview = fpath if ext in _IMG_EXTS else entry.preview_path
                flat.append(AssetEntry(
                    name='{} \u2014 {}'.format(entry.name, ch),
                    asset_type='texture',
                    folder_path=entry.folder_path,
                    preview_path=preview,
                    metadata={
                        'tags':        'texture',
                        'library':     entry.metadata.get('library', ''),
                        'productCode': entry.metadata.get('productCode', ''),
                        'file':        fpath,
                    },
                    library=entry.library,
                    locked=entry.locked,   # a channel of a locked material is still locked
                ))
                if getattr(entry, '_session_display', False):
                    flat[-1]._session_display = True
                    flat[-1]._session_preview_deferred = True
                    if ext not in _IMG_EXTS:
                        flat[-1]._session_preview_parent = entry
        return flat

    # ------------------------------------------------------------------
    # Library loading
    # ------------------------------------------------------------------

    def _scan_cache_dir(self) -> str:
        base = self._resolve_env('SOUL_ASSET_BROWSER') or _PACKAGE_ROOT
        return os.path.join(base, 'cache', 'scan')

    def _is_user_lib_path(self, path: str) -> bool:
        """True iff *path* is under a writable user-managed library root
        (read_only=False); read-only vendor libs don't qualify (managed by
        external tools)."""
        if not path:
            return False
        np = os.path.normcase(os.path.normpath(path))
        # getattr: stub panels in the destroy/delete tests reach here without
        # the panel state, and the panel itself has no root before init
        hip_root = getattr(self, '_active_hip_local_root', None)
        if hip_root and np == os.path.normcase(os.path.normpath(hip_root[1])):
            return False
        for lib in self._user_libs:
            if lib.get('read_only'):
                continue
            raw = lib.get('path', '')
            lib_path = self._expand_path(raw) if raw else ''
            if not lib_path:
                continue
            nroot = os.path.normcase(os.path.normpath(lib_path))
            if _path_under(np, nroot):
                return True
        # The synthetic Local Library has no _user_libs row, but its anchor
        # subfolders still act as writable folder targets (move, delete, new
        # sub-directory). The anchors themselves stay protected — rename and
        # delete are off for them by design — and a real library row above
        # has already won by here.
        if hip_root:
            for folder in hip_root[2]:
                anchor = os.path.normcase(os.path.normpath(
                    os.path.join(hip_root[1], folder)))
                if np.startswith(anchor + os.sep):
                    return True
        return False

    def _is_configured_lib_root(self, path: str) -> bool:
        """True iff *path* IS a configured library root. Those carry config
        semantics (env-var-prefix preservation) — destroying one orphans the
        row in user_libraries.json instead of removing a folder."""
        if not path:
            return False
        np = os.path.normcase(os.path.normpath(path))
        for lib in self._user_libs:
            raw = lib.get('path', '')
            root = self._expand_path(raw) if raw else ''
            if root and os.path.normcase(os.path.normpath(root)) == np:
                return True
        return False

    def _folder_is_destroyable(self, folder: str) -> bool:
        """Gate for every path that trashes or rmdirs a directory. Mirrors the
        checks _on_folder_move_requested already makes — a destructive op must
        never outrank a move in what it is allowed to touch."""
        if not folder or not os.path.isdir(folder):
            return False
        if not self._is_user_lib_path(folder):
            return False
        if self._is_under_readonly_lib(folder):
            return False
        if self._is_configured_lib_root(folder):
            return False
        return True

    # Search-bar filters --------------------------------------------------

    def _show_filter_menu(self):
        # The opening click toggled the checkable button — restore the real state.
        self._sync_filter_button_state()
        self._filter_menu.popup(
            self._btn_filter.mapToGlobal(QPoint(0, self._btn_filter.height()))
        )

    def _build_filter_menu(self):
        self._filter_menu = QMenu(self)
        self._filter_menu.aboutToShow.connect(
            lambda m=self._filter_menu: self._populate_filter_menu(m)
        )

    def _populate_filter_menu(self, menu):
        menu.clear()

        container = QWidget()
        container.setStyleSheet(theme.renderer_toggle_style() + _section_card_style(theme))
        col = QVBoxLayout(container)
        col.setContentsMargins(theme.gap_lg, theme.gap_lg, theme.gap_lg, theme.gap_lg)
        col.setSpacing(theme.gap_md)

        def make_toggle(label: str, checked: bool, on_toggle, tooltip: str = ''):
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setChecked(checked)
            if tooltip:
                btn.setToolTip(tooltip)
            btn.toggled.connect(on_toggle)
            return btn

        def make_card(title: str = ''):
            card = QWidget()
            card.setProperty('role', 'section_card')
            inner = QVBoxLayout(card)
            inner.setContentsMargins(theme.gap_lg, theme.gap_md, theme.gap_lg, theme.gap_md)
            inner.setSpacing(theme.gap_sm)
            if title:
                lbl = QLabel(title)
                lbl.setStyleSheet(theme.secondary_label_style())
                inner.addWidget(lbl)
            return card, inner

        fav_card, fav_inner = make_card()
        fav_row = QHBoxLayout()
        fav_row.setSpacing(theme.gap_xs)
        fav_btn = make_toggle(
            'Favorites', self._filters.fav_only,
            lambda c: self._set_filter_bool('fav_only', c),
            'Show favorite assets in the current view')
        fav_icon_px = max(14, fav_btn.fontMetrics().height())
        fav_btn.setIcon(_make_star_icon(fav_icon_px))
        fav_btn.setIconSize(QSize(fav_icon_px, fav_icon_px))
        fav_row.addWidget(fav_btn)
        fav_row.addStretch(1)
        fav_inner.addLayout(fav_row)
        col.addWidget(fav_card)

        type_card, type_inner = make_card('Asset Type')
        type_grid = QGridLayout()
        type_grid.setHorizontalSpacing(theme.gap_xs)
        type_grid.setVerticalSpacing(theme.gap_xs)
        cols = 4
        for i, (value, label) in enumerate(_FILTER_TYPES):
            r, c = divmod(i, cols)
            type_grid.addWidget(make_toggle(
                label, value in self._filters.types,
                lambda checked, v=value: self._toggle_filter_value('types', v, checked)
            ), r, c)
        type_grid.setColumnStretch(cols, 1)
        type_inner.addLayout(type_grid)
        col.addWidget(type_card)

        format_card, format_inner = make_card('Format')
        format_row = QHBoxLayout()
        format_row.setSpacing(theme.gap_xs)
        for value in _FILTER_FORMATS:
            format_row.addWidget(make_toggle(
                value, value in self._filters.formats,
                lambda c, v=value: self._toggle_filter_value('formats', v, c)))
        format_row.addStretch(1)
        format_inner.addLayout(format_row)
        col.addWidget(format_card)

        tag_counts = self._tag_counts()
        if tag_counts:
            sel = self._filters.tags
            ordered = sorted(tag_counts, key=lambda t: (t not in sel, -tag_counts[t], t))[:_MAX_POPUP_TAGS]
            title = 'Tags' if len(tag_counts) <= _MAX_POPUP_TAGS else 'Common Tags'
            tag_card, tag_inner = make_card(title)
            tag_host = QWidget()
            tag_grid = QGridLayout(tag_host)
            tag_grid.setHorizontalSpacing(theme.gap_xs)
            tag_grid.setVerticalSpacing(theme.gap_xs)
            tag_grid.setContentsMargins(0, 0, 0, 0)
            tcols = 4
            for i, tag in enumerate(ordered):
                r, c = divmod(i, tcols)
                tag_grid.addWidget(make_toggle(
                    tag, tag in sel,
                    lambda checked, v=tag: self._toggle_filter_value('tags', v, checked)
                ), r, c)
            tag_grid.setColumnStretch(tcols, 1)
            tag_scroll = QScrollArea()
            tag_scroll.setWidgetResizable(True)
            tag_scroll.setFrameStyle(0)
            tag_scroll.setHorizontalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAlwaysOff if _PYSIDE6 else Qt.ScrollBarAlwaysOff)
            tag_scroll.setWidget(tag_host)
            tag_scroll.setMaximumHeight((self.fontMetrics().height() + theme.gap_lg) * 6)
            tag_inner.addWidget(tag_scroll)
            col.addWidget(tag_card)

        scope_card, scope_inner = make_card('Filter Range')
        scope_row = QHBoxLayout()
        scope_row.setSpacing(theme.gap_xs)
        scope_row.addWidget(make_toggle(
            'All Libraries', self._filter_all_libs,
            lambda c: self._set_scope_all_libs(c),
            'Apply search and filters across every library instead of only the current view'))
        scope_row.addStretch(1)
        clear = QPushButton('Clear all')
        clear.clicked.connect(self._clear_all_filters)
        scope_row.addWidget(clear)
        scope_inner.addLayout(scope_row)
        col.addWidget(scope_card)

        wa = QWidgetAction(menu)
        wa.setDefaultWidget(container)
        menu.addAction(wa)

    def _toggle_filter_value(self, attr: str, value: str, checked: bool):
        target = getattr(self._filters, attr)
        if checked:
            target.add(value)
        else:
            target.discard(value)
        self._apply_filters_changed()

    def _on_tag_clicked(self, tag: str):
        self._toggle_filter_value('tags', tag, tag not in self._filters.tags)

    def _set_filter_bool(self, attr: str, checked: bool):
        setattr(self._filters, attr, bool(checked))
        self._apply_filters_changed()

    def _set_scope_all_libs(self, checked: bool):
        self._filter_all_libs = bool(checked)
        if checked:
            self._favorites_under_here = False
        self._apply_filters_changed()

    def _set_favorites_under_here(self, checked: bool):
        self._favorites_under_here = bool(checked)
        if checked:
            self._filter_all_libs = False
        self._apply_filters_changed()

    def _current_library(self, sel_folder: str):
        lib = self._provider_for_path(sel_folder) if sel_folder else None
        if lib is None:
            # GSG/Quixel aggregator nodes carry no folder path → fall back to the selected entries' library.
            lib = next((e.library for e in self._nav_entries if e.library is not None), None)
        return lib

    def _clear_all_filters(self):
        if hasattr(self, '_tag_input'):
            self._tag_input.clear()
        self._filters.clear()
        self._favorites_under_here = False
        self._filter_all_libs = False
        self._apply_filters_changed()
        # Close the popup so its toggle buttons aren't left visually checked
        # — they were built from the pre-clear state and the popup
        # repopulates fresh on next open.
        m = getattr(self, '_filter_menu', None)
        if m is not None:
            m.close()

    def _apply_filters_changed(self):
        self._rebuild_filter_chips()
        self._sync_favorites_filter_button()
        self._sync_filter_button_state()
        self._apply_filter()

    def _active_filter_count(self) -> int:
        """Number of active filters — matches the chips emitted by
        _rebuild_filter_chips, so the button count and the chip count agree."""
        f = self._filters
        return (len(f.types) + len(f.renderers) + len(f.formats) + len(f.tags)
                + int(f.usd_only) + int(f.fav_only)
                + int(self._favorites_under_here) + int(self._filter_all_libs))

    def _sync_filter_button_state(self):
        """Filters appended → the Filter button shows the native checked state and
        a `Filter · N` count summary (legible at a glance even when chips elide)."""
        btn = getattr(self, '_btn_filter', None)
        if btn is None:
            return
        n = self._active_filter_count()
        was_blocked = btn.blockSignals(True)
        btn.setChecked(n > 0)
        btn.setText('Filter · {}'.format(n) if n else 'Filter')
        btn.blockSignals(was_blocked)

    def _sync_favorites_filter_button(self):
        btn = getattr(self, '_btn_favorites', None)
        if btn is None:
            return
        was_blocked = btn.blockSignals(True)
        btn.setChecked(self._favorites_under_here)
        btn.blockSignals(was_blocked)

    def _rebuild_filter_chips(self):
        layout = self._filter_chips_row.layout()
        # Drop everything; rebuild fresh.
        while layout.count():
            child = layout.takeAt(0)
            w = child.widget()
            if w is not None:
                w.deleteLater()

        def add_chip(label: str, on_remove):
            btn = QPushButton('{}  ×'.format(label))
            btn.setToolTip('Remove this filter')
            btn.setCursor(Qt.CursorShape.PointingHandCursor
                          if _PYSIDE6 else Qt.PointingHandCursor)
            btn.setStyleSheet(theme.chip_style())
            btn.clicked.connect(on_remove)
            layout.addWidget(btn)

        for v in sorted(self._filters.types):
            add_chip(_TYPE_LABEL.get(v, v.title()),
                     lambda _=False, val=v: self._toggle_filter_value('types', val, False))
        for v in sorted(self._filters.renderers):
            add_chip(_RENDERER_LABEL.get(v, v.title()),
                     lambda _=False, val=v: self._toggle_filter_value('renderers', val, False))
        for v in sorted(self._filters.formats):
            add_chip(v, lambda _=False, val=v: self._toggle_filter_value('formats', val, False))
        for v in sorted(self._filters.tags):
            add_chip(f'# {v}', lambda _=False, val=v: self._toggle_filter_value('tags', val, False))
        if self._filters.usd_only:
            add_chip('USD Materials', lambda _=False: self._set_filter_bool('usd_only', False))
        if self._filters.fav_only:
            add_chip('★ Favorites', lambda _=False: self._set_filter_bool('fav_only', False))
        if self._favorites_under_here:
            add_chip('★ Favorites Here', lambda _=False: self._set_favorites_under_here(False))
        if self._filter_all_libs:
            add_chip('All Libraries', lambda _=False: self._set_scope_all_libs(False))

        layout.addStretch(1)
        # Far-right one-tap clear-all (quiet accent text-link, UI_SYSTEM §22) —
        # reuses _clear_all_filters (the same reset the menu's Clear runs).
        clear = QPushButton('Clear all')
        clear.setToolTip('Clear all active filters')
        clear.setCursor(Qt.CursorShape.PointingHandCursor
                        if _PYSIDE6 else Qt.PointingHandCursor)
        clear.setStyleSheet(theme.link_btn_style())
        clear.clicked.connect(lambda _=False: self._clear_all_filters())
        layout.addWidget(clear)
        self._filter_chips_row.setVisible(self._active_filter_count() > 0)

    def _fav_key(self, entry) -> tuple:
        from .favorites import entry_key
        return entry_key(entry)

    def _save_favorites_state(self) -> None:
        from .favorites import save_favorites
        try:
            save_favorites(_FAVORITES_FILE, self._favorites)
        except Exception as e:
            try:
                import hou
                hou.ui.displayMessage(
                    'Could not save favorites:\n{}'.format(e),
                    severity=hou.severityType.Warning)
            except Exception:
                pass

    def _stamp_favorites_on_entries(self, entries) -> None:
        favs = self._favorites
        # Tag vocabularies repeat heavily across a library — memoizing the
        # regex normalize per raw value is most of the 13k-entry stamp cost.
        tag_memo: dict = {}
        for e in entries or []:
            try:
                e._is_favorite = (self._fav_key(e) in favs) if e.library else False
            except Exception:
                e._is_favorite = False
            # Pre-extract filter flags so the per-toggle hot path skips
            # repeated metadata['node_tree_meta'] dict allocation.
            ntm = (e.metadata or {}).get('node_tree_meta') or {}
            e._filter_renderer = ntm.get('renderer', '')
            e._filter_is_usd = bool(ntm.get('is_usd'))
            e._filter_format = _geo_label(e) if e.asset_type in ('model', 'plant') else ''
            if not hasattr(e, '_scan_preview_path'):
                e._scan_preview_path = e.preview_path
                e._scan_preview_is_remote = e.preview_is_remote
            # Saved material networks scan as asset_type 'node_tree' but belong
            # under the Material filter, not Node Tree. The material flag is
            # Houdini's own designation; fall back to a renderer-shader heuristic
            # for files saved before the flag was recorded.
            at = getattr(e, 'asset_type', None)
            if at == 'node_tree' and (
                    ntm.get('material_flag')
                    or (e._filter_renderer and not ntm.get('rig_type')
                        and not ntm.get('has_geo'))):
                e._filter_type = 'material'
            else:
                e._filter_type = at
            raw_tags = (e.metadata or {}).get('tags')
            memo_key = tuple(raw_tags) if isinstance(raw_tags, list) else raw_tags
            try:
                tags = tag_memo.get(memo_key)
                if tags is None:
                    tags = _normalize_tags(raw_tags)
                    tag_memo[memo_key] = tags
            except TypeError:
                tags = _normalize_tags(raw_tags)
            e._filter_tags = tags
            e._soul_base_tags = tags
        self._tags_reindex(entries or [])

    def _tag_counts(self) -> dict:
        """Global tag → entry-count map across all libraries (built once, cached)."""
        if self._tag_counts_cache is None:
            counts = {}
            for e in self._all_entries:
                for t in getattr(e, '_filter_tags', _normalize_tags((e.metadata or {}).get('tags'))):
                    counts[t] = counts.get(t, 0) + 1
            self._tag_counts_cache = counts
        return self._tag_counts_cache

    def _tag_query_region(self):
        """(region_start, cursor_pos, text) when the cursor sits inside the tag: clause, else None."""
        text = self._search.toPlainText()
        m = re.search(r'\btag:\s*', text, re.IGNORECASE)
        if not m:
            return None
        pos = self._search.textCursor().position()
        if pos < m.end():
            return None
        return m.end(), pos, text

    def _ensure_tag_completer_model(self):
        counts = self._tag_counts()
        if counts is self._tag_completer_counts:
            return
        self._tag_completer_counts = counts
        self._tag_completer_model.clear()
        for t in sorted(counts, key=lambda t: (-counts[t], t)):
            self._tag_completer_model.appendRow(QStandardItem(t))

    def _update_tag_completion(self):
        if self._tag_completing:
            return
        popup = self._tag_completer.popup()
        region = self._tag_query_region()
        if region is None:
            popup.hide()
            return
        start, pos, text = region
        partial = text[start:pos].rsplit(',', 1)[-1].strip().lower()
        self._ensure_tag_completer_model()
        self._tag_completer.setCompletionPrefix(partial)
        if self._tag_completer.completionCount() == 0:
            popup.hide()
            return
        cr = self._search.cursorRect()
        cr.setWidth(popup.sizeHintForColumn(0)
                    + popup.verticalScrollBar().sizeHint().width())
        self._tag_completer.complete(cr)

    def _insert_tag_completion(self, tag: str):
        region = self._tag_query_region()
        if region is None:
            return
        start, pos, text = region
        left = text.rfind(',', start, pos)
        seg_start = left + 1 if left >= 0 else start
        while seg_start < len(text) and text[seg_start] == ' ':
            seg_start += 1
        right = text.find(',', pos)
        seg_end = right if right >= 0 else len(text)
        _keep = QTextCursor.MoveMode.KeepAnchor if _PYSIDE6 else QTextCursor.KeepAnchor
        self._tag_completing = True
        try:
            tc = self._search.textCursor()
            tc.setPosition(seg_start)
            tc.setPosition(max(seg_start, seg_end), _keep)
            tc.insertText(tag)
            self._search.setTextCursor(tc)
        finally:
            self._tag_completing = False
        self._tag_completer.popup().hide()

    def _on_favorite_toggle_requested(self, entries) -> None:
        if not entries:
            return
        keys = []
        for e in entries:
            if e is None or getattr(e, 'asset_type', None) == 'folder':
                continue
            if e.library is None:
                continue
            keys.append(self._fav_key(e))
        if not keys:
            return

        all_already = all(k in self._favorites for k in keys)
        if all_already:
            self._favorites.difference_update(keys)
        else:
            self._favorites.update(keys)
        self._save_favorites_state()

        grid_scroll = self._grid.scroll_position()
        self._restamp_favorite_flags(keys)
        if self._all_entries:
            sel = self._nav_tree.selectedItems()
            fav_selected = bool(sel) and sel[0] is self._nav_tree.favorites_item()
            fav_entries = self._nav_tree.update_favorites(
                self._all_entries, self._favorites)
            if fav_selected:
                self._nav_entries = fav_entries or []
            if not self._nav_tree.selectedItems():
                self._nav_entries = []
        self._apply_filter()
        self._grid.restore_scroll_position(grid_scroll)

    def _restamp_favorite_flags(self, keys) -> None:
        # Name prefilter: only entries that can share a toggled key pay the
        # normpath-heavy _fav_key — the full restamp was the 60ms/toggle lag.
        favs = self._favorites
        names = {k[2] for k in keys}
        for e in (self._all_entries or []) + (self._all_entries_flat or []):
            if e.name not in names:
                continue
            try:
                e._is_favorite = (self._fav_key(e) in favs) if e.library else False
            except Exception:
                e._is_favorite = False

    def _prune_orphan_favorites(self, entries, skipped_libs=()) -> bool:
        if not self._favorites:
            return False
        present = {self._fav_key(e) for e in entries
                   if e.library is not None
                   and getattr(e, 'asset_type', None) != 'folder'}
        # unscanned ≠ deleted — never prune an offline lib's favorites; $HIP favorites belong to other hips
        spared = set(self._disabled_libs) | set(skipped_libs) | {_HIP_TEX_LIB_NAME}
        before = len(self._favorites)
        self._favorites = {f for f in self._favorites
                           if f in present or f[0] in spared}
        return len(self._favorites) != before

    def _rewrite_favorite_folder(self, src_folder: str, dst_folder: str) -> bool:
        from .favorites import normalize_folder
        if not self._favorites or not src_folder or not dst_folder:
            return False
        n_src = normalize_folder(src_folder)
        n_dst = normalize_folder(dst_folder)
        sep_prefix = n_src + os.sep
        new_set = set()
        changed = False
        for (lib, folder, name) in self._favorites:
            if folder == n_src:
                new_set.add((lib, n_dst, name))
                changed = True
            elif folder.startswith(sep_prefix):
                new_folder = n_dst + folder[len(n_src):]
                new_set.add((lib, new_folder, name))
                changed = True
            else:
                new_set.add((lib, folder, name))
        if changed:
            self._favorites = new_set
        return changed

    def _drop_favorites_under(self, folder: str) -> bool:
        from .favorites import normalize_folder
        if not self._favorites or not folder:
            return False
        n_folder = normalize_folder(folder)
        sep_prefix = n_folder + os.sep
        before = len(self._favorites)
        self._favorites = {
            (lib, f, name) for (lib, f, name) in self._favorites
            if f != n_folder and not f.startswith(sep_prefix)
        }
        return len(self._favorites) != before

    def _drop_favorites_for_library(self, library_name: str) -> bool:
        if not self._favorites or not library_name:
            return False
        before = len(self._favorites)
        self._favorites = {
            (lib, f, name) for (lib, f, name) in self._favorites
            if lib != library_name
        }
        return len(self._favorites) != before

    def _is_under_readonly_lib(self, path: str) -> bool:
        """True iff *path* is at or under a configured read-only library root.
        These trees are managed by external installers — even a user-typed
        library nested inside one should be treated as read-only."""
        if not path:
            return False
        norm = os.path.normcase(os.path.normpath(path))
        for lib in self._user_libs:
            if not lib.get('read_only'):
                continue
            raw = lib.get('path', '')
            root = self._expand_path(raw) if raw else ''
            if not root:
                continue
            nroot = os.path.normcase(os.path.normpath(root))
            if _path_under(norm, nroot):
                return True
        return False

    def _immediate_assets(self, parent_abs: str) -> list:
        """Filter _nav_entries to non-folder entries that live exactly at
        *parent_abs* (no descendants). Used by Browse mode."""
        if not parent_abs:
            return []
        norm = os.path.normcase(os.path.normpath(parent_abs))
        out = []
        source = self._nav_entries if self._nav_entries else self._all_entries
        for e in source:
            if e.asset_type == 'folder':
                continue
            fp_norm = e._norm_folder
            if fp_norm is None:
                e._norm_folder = fp_norm = os.path.normcase(os.path.normpath(e.folder_path or ''))
            if fp_norm == norm:
                out.append(e)
        if not out and self._all_entries and source is not self._all_entries:
            for e in self._all_entries:
                if e.asset_type == 'folder':
                    continue
                fp_norm = e._norm_folder
                if fp_norm is None:
                    e._norm_folder = fp_norm = os.path.normcase(os.path.normpath(e.folder_path or ''))
                if fp_norm == norm:
                    out.append(e)
        return out

    def _descendant_assets(self, parent_abs: str) -> list:
        """Filter _nav_entries to non-folder entries at or below *parent_abs*.
        Used when Browse is off but _browse_path is set — the user drilled
        into a sub-folder of a non-user lib (GSG/Quixel) and toggled Browse
        off; they expect the aggregated descendant view of that sub-folder,
        not a snap-back to the lib root."""
        if not parent_abs:
            return []
        norm = os.path.normcase(os.path.normpath(parent_abs))
        sep_prefix = norm + os.sep
        out = []
        for e in self._nav_entries:
            if e.asset_type == 'folder':
                continue
            fp_norm = e._norm_folder
            if fp_norm is None:
                fp_norm = os.path.normcase(os.path.normpath(e.folder_path or ''))
            if fp_norm == norm or fp_norm.startswith(sep_prefix):
                out.append(e)
        return out

    def _dominant_asset_type_under(self, abs_path: str) -> Optional[str]:
        """Most common asset_type among entries whose folder_path is at-or-under
        *abs_path*. Used to sync the nav-tree aggregator highlight when grid
        drills into a non-user-lib subfolder. Returns None if no entries match."""
        if not abs_path:
            return None
        norm = os.path.normcase(os.path.normpath(abs_path))
        sep_prefix = norm + os.sep
        counts: Dict[str, int] = {}
        for e in self._all_entries:
            if e.asset_type == 'folder':
                continue
            fp_norm = e._norm_folder
            if fp_norm is None:
                fp_norm = os.path.normcase(os.path.normpath(e.folder_path or ''))
            if fp_norm == norm or fp_norm.startswith(sep_prefix):
                counts[e.asset_type] = counts.get(e.asset_type, 0) + 1
        if not counts:
            return None
        return max(counts.items(), key=lambda kv: kv[1])[0]

    def _common_parent_folder(self, entries: list, lib_root: str) -> str:
        """Deepest folder that contains every entry's folder_path AND lives
        within *lib_root*. Used as the Browse anchor when the nav-tree node
        carries no `_FOLDER_PATH_ROLE` (GSG/Quixel asset-type aggregators
        and sub-collections). Returns '' if entries span the whole library
        or live outside lib_root."""
        if not entries or not lib_root:
            return ''
        paths = [e.folder_path for e in entries
                 if e.folder_path and getattr(e, 'asset_type', None) != 'folder']
        if not paths:
            return ''
        try:
            common = paths[0] if len(paths) == 1 else os.path.commonpath(paths)
        except ValueError:
            return ''  # paths on different drives (Windows) — no common root
        norm_root = os.path.normcase(os.path.normpath(lib_root))
        norm_common = os.path.normcase(os.path.normpath(common))
        if _path_under(norm_common, norm_root):
            return common
        return ''

    def _is_lib_root(self, path: str) -> bool:
        """True iff *path* is exactly the root of any configured library."""
        if not path:
            return False
        norm = os.path.normcase(os.path.normpath(path))
        for lib in self._user_libs:
            raw = lib.get('path', '')
            lib_path = self._expand_path(raw) if raw else ''
            if lib_path and os.path.normcase(os.path.normpath(lib_path)) == norm:
                return True
        return False

    def _immediate_subfolders(self, parent_abs: str) -> list:
        """Folder AssetEntry objects for every immediate sub-folder of
        *parent_abs*. Adds a leading '..' entry when not at a library root.
        Each placeholder carries `library` so downstream isinstance checks
        can derive provider type (drop-side rejection reads library_type
        from the drag-MIME payload, not from these entries' metadata)."""
        if not parent_abs:
            return []
        library = self._provider_for_path(parent_abs)
        if library is None:
            return []
        override = self._session_folder_override
        if override is not None and (override[0] != parent_abs or override[1] is not library):
            override = None
        if not self._session_restored and override is None and not os.path.isdir(parent_abs):
            return []
        out = []
        children = []
        if self._session_restored or override is not None:
            paths = set(override[2]) if override is not None else set()
            if override is None:
                self._request_session_folders(parent_abs, library)
                parent_norm = os.path.normcase(os.path.normpath(parent_abs))
                for entry in self._all_entries:
                    path = entry.folder_path
                    if not path:
                        continue
                    norm = os.path.normcase(os.path.normpath(path))
                    if norm == parent_norm or not _path_under(norm, parent_norm):
                        continue
                    relative = os.path.relpath(path, parent_abs)
                    name = relative.split(os.sep)[0]
                    if not name.startswith('.'):
                        paths.add(os.path.join(parent_abs, name))
            for path in paths:
                if not _folder_in_library_view(library, parent_abs, os.path.basename(path)):
                    continue
                norm = os.path.normcase(os.path.normpath(path))
                children.append(AssetEntry(
                    name=os.path.basename(path), asset_type='folder', folder_path=path,
                    metadata={'tags': 'folder',
                              'item_count': self._folder_asset_count.get(norm, 0)},
                    library=library))
            return sorted(children, key=lambda entry: entry.name.lower())
        try:
            for de in os.scandir(parent_abs):
                if (not de.is_dir() or de.name.startswith('.')
                        or not _folder_in_library_view(library, parent_abs, de.name)):
                    continue
                norm = os.path.normcase(os.path.normpath(de.path))
                children.append(AssetEntry(
                    name=de.name,
                    asset_type='folder',
                    folder_path=de.path,
                    preview_path=None,
                    metadata={'tags': 'folder',
                              'item_count': self._folder_asset_count.get(norm, 0)},
                    library=library,
                ))
        except OSError:
            return out
        children.sort(key=lambda x: x.name.lower())
        return children

    def _request_session_folders(self, path, library):
        if self._workers_stopped:
            return
        self._cancel_session_folders(wait=False)
        worker = _SessionFolderWorker(path, library, self._folder_view_serial,
                                      tuple(self._nav_tree.selected_path()), parent=self)
        self._session_folder_worker = worker
        queued = Qt.ConnectionType.QueuedConnection if _PYSIDE6 else Qt.QueuedConnection
        worker.ready.connect(self._on_session_folders_ready, queued)
        worker.start()

    def _on_session_folders_ready(self, paths):
        worker = self.sender()
        if worker is None or worker is not self._session_folder_worker:
            return
        worker.wait()
        self._session_folder_worker = None
        self._pending_folder_publication = (worker.path, worker.provider, worker.serial,
                                            worker.selection, paths)
        worker.deleteLater()
        self._publish_session_folders()

    def _publish_session_folders(self):
        pending = self._pending_folder_publication
        if pending is None:
            return
        if (QApplication.mouseButtons() or QApplication.activePopupWidget() is not None
                or QApplication.activeModalWidget() is not None):
            self._scan_publish_timer.start()
            return
        self._pending_folder_publication = None
        path, library, serial, selection, paths = pending
        if (paths is None or serial != self._folder_view_serial or path != self._folder_view_path
                or selection != tuple(self._nav_tree.selected_path())
                or self._provider_for_path(path) is not library):
            return
        if paths is False:
            parent = os.path.dirname(path)
            if parent == path or self._provider_for_path(parent) is not library:
                return
            self._browse_path = parent
            self._session_folder_override = (parent, library, [])
            try:
                self._apply_filter()
            finally:
                self._session_folder_override = None
            self._request_session_folders(parent, library)
            return
        shown = {os.path.normcase(os.path.normpath(entry.folder_path))
                 for entry in self._grid.displayed_entries()
                 if entry.asset_type == 'folder' and entry.name != '..'}
        actual = {os.path.normcase(os.path.normpath(folder)) for folder in paths}
        if actual == shown:
            return
        state = self._grid.capture_view_state()
        self._session_folder_override = (path, library, paths)
        try:
            self._apply_filter()
            self._grid.restore_view_state(state)
        finally:
            self._session_folder_override = None

    def _cancel_session_folders(self, wait=True):
        if not hasattr(self, '_session_folder_worker'):
            return
        self._pending_folder_publication = None
        worker = self._session_folder_worker
        self._session_folder_worker = None
        if worker is not None:
            _safe_disconnect(worker.ready)
            worker.cancel()
            if wait:
                worker.wait()
                worker.deleteLater()
            else:
                self._orphan_worker(worker)

    def _lookup_entry(self, payload: dict):
        """Find a live AssetEntry by (library_name, folder_path, name)."""
        target_lib = payload.get('library_name') if payload else None
        target_folder = payload.get('folder_path') if payload else None
        target_name = payload.get('name') if payload else None
        if not target_folder or not target_name:
            return None
        nfolder = os.path.normpath(target_folder)
        for e in self._all_entries:
            if e.name != target_name:
                continue
            if os.path.normpath(e.folder_path or '') != nfolder:
                continue
            if target_lib and getattr(e.library, 'name', '') != target_lib:
                continue
            return e
        return None

    def _rebuild_provider_index(self):
        """Collect the distinct providers from the entry set and configured user_libs,
        sorted by descending root length so the deepest (most specific) root wins."""
        self._provider_path_cache = {}
        seen = set()
        index = []
        for e in self._all_entries:
            lib = e.library
            if lib is None or id(lib) in seen:
                continue
            seen.add(id(lib))
            root = getattr(lib, 'root', None)
            if not root:
                continue
            index.append((os.path.normcase(os.path.normpath(root)), lib))

        # Ensure every configured user library is indexed even before scan or with empty folders
        for ulib in getattr(self, '_user_libs', []):
            raw = ulib.get('path', '')
            exp = self._expand_path(raw) if raw else ''
            if not exp:
                continue
            nroot = os.path.normcase(os.path.normpath(exp))
            if any(n == nroot for n, _ in index):
                continue
            lib_name = ulib.get('name', '') or os.path.basename(exp)
            provider = GenericLibraryProvider(lib_name, exp, read_only=bool(ulib.get('read_only', False)))
            index.append((nroot, provider))

        index.sort(key=lambda pair: len(pair[0]), reverse=True)
        self._provider_index = index

    def _provider_for_path(self, path: str):
        """Return the live provider whose root contains *path*, or None.
        O(num_libraries) against the pre-built index, falling back to configured user_libs."""
        if not path:
            return None
        cache = getattr(self, '_provider_path_cache', None)
        if cache is None:
            self._provider_path_cache = cache = {}
        if path in cache:
            return cache[path]
        np = os.path.normcase(os.path.normpath(path))
        for nroot, lib in getattr(self, '_provider_index', []):
            if _path_under(np, nroot):
                cache[path] = lib
                return lib

        # Fallback check against configured user_libs directly
        for ulib in getattr(self, '_user_libs', []):
            raw = ulib.get('path', '')
            exp = self._expand_path(raw) if raw else ''
            if not exp:
                continue
            nroot = os.path.normcase(os.path.normpath(exp))
            if _path_under(np, nroot):
                lib_name = ulib.get('name', '') or os.path.basename(exp)
                provider = GenericLibraryProvider(lib_name, exp, read_only=bool(ulib.get('read_only', False)))
                if not hasattr(self, '_provider_index'):
                    self._provider_index = []
                self._provider_index.append((nroot, provider))
                self._provider_index.sort(key=lambda pair: len(pair[0]), reverse=True)
                cache[path] = provider
                return provider
        cache[path] = None
        return None

    def _stamp_sync_state(self, e) -> None:
        """Stamp the tri-state availability dot — cache-opt-in machines only.
        e._cache_synced is LOCAL stats only; only when NOT synced do we read
        e._library_reachable (online ☁ vs offline ⚠) from remote_reachable's
        memoized, no-hang probe — at most one NAS touch per library per 10s, never
        per-entry."""
        if getattr(e, '_session_display', False):
            self._queue_session_display(e, self._cache_root())
            return
        if getattr(e, '_sync_checked', False):
            return
        lib = e.library
        if lib is None or e.asset_type == 'folder' or not self._lib_on_demand(lib):
            return
        e._sync_checked = True
        e._cache_synced = _compute_entry_synced(e)
        if not e._cache_synced:
            e._library_reachable = self._library_reachable(lib, cached=True)

    def _resolve_preview_for(self, e, cache_root: str):
        if getattr(e, '_session_display', False):
            self._queue_session_display(e, cache_root)
            return
        renderer = 'karma' if e.asset_type == 'material' else ''
        _resolve_entry_preview(e, cache_root, renderer)

    def _queue_session_display(self, entry, cache_root):
        if self._workers_stopped:
            return
        if entry.asset_type == 'folder' or getattr(entry, '_session_display_token', None):
            return
        stamp_sync = (_ondemand_cache_allowed() or self._any_cloud_backed) and self._lib_on_demand(entry.library)
        if entry.preview_resolved and (not stamp_sync or getattr(entry, '_sync_checked', False)):
            return
        token = object()
        detached = copy(entry)
        detached.metadata = deepcopy(entry.metadata)
        if entry.asset_type == 'model':
            from .asset_loader import candidate_cache_roots
            source_dir = os.path.dirname(entry.metadata.get('file', '')) or entry.folder_path
            detached._usd_preview_roots = candidate_cache_roots(
                source_dir, self._loader._usd_cache_to_hip)
        lib = entry.library
        if lib is not None:
            detached_lib = self._session_display_providers.get(id(lib))
            if detached_lib is None:
                detached_lib = copy(lib)
                detached_lib._abort_scan = None
                detached_lib._progress_cb = None
                remote_root = self._expand_path(getattr(lib, 'remote_root', ''))
                detached_lib._remote_root_expanded = lambda root=remote_root: root
                self._session_display_providers[id(lib)] = detached_lib
            detached.library = detached_lib
        preview_parent = getattr(entry, '_session_preview_parent', None)
        if preview_parent is not None:
            detached_parent = copy(preview_parent)
            detached_parent.metadata = deepcopy(preview_parent.metadata)
            detached_parent.library = detached.library
            detached._session_preview_parent = detached_parent
        self._session_display_jobs[token] = (entry, deepcopy(entry.metadata),
                                            entry.preview_path, entry.folder_path, lib)
        entry._session_display_token = token
        self._session_display_queue.append((token, detached))
        if self._session_display_worker is None:
            self._session_display_timer.start(0)

    def _start_session_display(self):
        if self._workers_stopped or self._session_display_worker is not None or not self._session_display_queue:
            return
        jobs = self._session_display_queue
        self._session_display_queue = []
        worker = _SessionDisplayWorker(
            jobs, self._cache_root(), 'karma',
            _ondemand_cache_allowed() or self._any_cloud_backed, parent=self)
        self._session_display_worker = worker
        queued = Qt.ConnectionType.QueuedConnection if _PYSIDE6 else Qt.QueuedConnection
        worker.ready.connect(self._on_session_display_ready, queued)
        worker.start()

    def _on_session_display_ready(self, results):
        worker = self.sender()
        if worker is None or worker is not self._session_display_worker:
            return
        worker.wait()
        self._session_display_worker = None
        live = {id(entry) for entry in self._all_entries + self._all_entries_flat
                + self._grid.displayed_entries()}
        image_targets = {id(entry) for entry in self._grid.displayed_entries()}
        image_targets.add(id(getattr(self._preview, '_current_entry', None)))
        updated = []
        for token, prepared in results:
            pending = self._session_display_jobs.pop(token, None)
            if pending is None:
                continue
            entry, metadata, preview, folder, lib = pending
            if getattr(entry, '_session_display_token', None) is not token:
                continue
            entry._session_display_token = None
            if (prepared is None or id(entry) not in live
                    or entry.preview_path != preview or entry.folder_path != folder
                    or entry.library is not lib):
                continue
            if entry.metadata != metadata:
                self._queue_session_display(entry, self._cache_root())
                continue
            entry.preview_path = prepared.preview_path
            entry.preview_resolved = prepared.preview_resolved
            entry.preview_is_remote = prepared.preview_is_remote
            entry._session_preview_deferred = False
            for name in ('_sync_checked', '_cache_synced', '_library_reachable',
                         '_session_preview_image', '_session_thumbnail_stale'):
                if hasattr(prepared, name):
                    if name == '_session_preview_image' and id(entry) not in image_targets:
                        entry.preview_resolved = False
                        continue
                    setattr(entry, name, getattr(prepared, name))
            updated.append(entry)
        if updated:
            self._grid.apply_cached_icons(updated, request_cache=True)
            self._grid.refresh_entries(updated)
            self._preview.refresh_thumbnail_if_current(updated)
            self._preview.refresh_sync_state()
        worker.deleteLater()
        if not self._session_display_jobs:
            self._session_display_providers.clear()
        self._session_display_timer.start(0)

    def _cancel_session_display(self):
        self._cancel_session_folders()
        if not hasattr(self, '_session_display_timer'):
            return
        self._session_display_timer.stop()
        worker = self._session_display_worker
        if worker is not None:
            _safe_disconnect(worker.ready)
            worker.cancel()
            worker.wait()
            self._session_display_worker = None
            worker.deleteLater()
        for token, pending in self._session_display_jobs.items():
            if getattr(pending[0], '_session_display_token', None) is token:
                pending[0]._session_display_token = None
        self._session_display_jobs.clear()
        self._session_display_queue.clear()
        self._session_display_providers.clear()

    def _on_reload_clicked(self):
        shift = (Qt.KeyboardModifier.ShiftModifier if _PYSIDE6 else Qt.ShiftModifier)
        ctrl = (Qt.KeyboardModifier.ControlModifier if _PYSIDE6 else Qt.ControlModifier)
        force = bool(QApplication.keyboardModifiers() & (shift | ctrl))
        self._load_libraries(force=force, smart=not force)

    def _on_reload_library_requested(self, lib_name: str):
        provider = next((e.library for e in self._all_entries
                         if getattr(e.library, 'name', None) == lib_name), None)
        if provider is not None:
            self._reload_library(provider, force=True, changed_paths=[provider.root])
        else:
            # Empty lib has no entry to resolve its provider from; a smart reload still picks up files it just gained (root mtime moved) without force-walking every lib.
            self._load_libraries(smart=True)

    def _on_trust_cache_reload_toggled(self, lib_name: str, trusted: bool) -> None:
        for row, lib in enumerate(self._user_libs):
            if lib.get('name', '') == lib_name:
                self._mutate_lib_field(row, 'trust_cache_on_reload', trusted)
                return

    def _refresh_skipped_dirs(self) -> None:
        """name → [(root-relative path or glob, label)] from machine.json (see machine_config.skipped_dir_items)."""
        cfg = machine_config.load()
        table = cfg.get('skipped_dirs') if isinstance(cfg.get('skipped_dirs'), dict) else {}
        self._skipped_dirs = {name: items for name in table
                              if (items := machine_config.skipped_dir_items(name, cfg))}

    def _skip_paths(self, name: str) -> list:
        return [path for path, _label in self._skipped_dirs.get(name, [])]

    def _tree_skipped_dirs(self) -> dict:
        return self._skipped_dirs if machine_config.show_skipped_dirs() else {}

    def _on_folder_scan_toggled(self, folder: str, scan: bool, label: str = '') -> None:
        """Nav-tree 'Scan on This Machine'. *folder* is absolute and may end in a glob
        segment (a vendor collection spread over sibling folders). Machine-local
        (machine.json); the skip list keys the scan cache, so the scoped reload below is
        a real rescan."""
        from .libraries.user import numbered_key, norm_skip_dirs
        lib = self._lib_row_for_path(folder)
        if lib is None:
            return
        key = numbered_key(self._expand_path(lib.get('path', '')), folder)
        if not key:
            return
        name = lib.get('name', '')
        machine_config.set_dir_skipped(name, key, not scan, label)
        self._refresh_skipped_dirs()
        provider = next((e.library for e in self._all_entries
                         if getattr(e.library, 'name', None) == name), None)
        if provider is not None:
            # _reload_library rescans THIS instance, so restamp it — fresh providers are only built by _load_libraries
            provider.skip_dirs = norm_skip_dirs(self._skip_paths(name))
        self._on_reload_library_requested(name)

    def _on_show_skipped_toggled(self, *args):
        cfg = machine_config.load()
        cfg['show_skipped_dirs'] = self._pref_show_skipped.isChecked()
        machine_config.save(cfg)
        sel = self._nav_tree.selected_path()
        self._apply_expand_map()
        self._nav_tree.restore_selection(sel)

    def _lib_row_for_path(self, path: str):
        """The configured library row owning *path* — innermost root wins, so a
        library nested inside another gets its own override, not its parent's."""
        if not path:
            return None
        np = os.path.normcase(os.path.normpath(path))
        best, best_len = None, -1
        for lib in self._user_libs:
            raw = lib.get('path', '')
            root = self._expand_path(raw) if raw else ''
            if not root:
                continue
            nroot = os.path.normcase(os.path.normpath(root))
            if _path_under(np, nroot) and len(nroot) > best_len:
                best, best_len = lib, len(nroot)
        return best

    def _prune_numbered_override(self, folder: str) -> bool:
        """Drop the overrides for a DELETED folder and its subtree. Mirrors
        _drop_favorites_under — a key left behind outlives the folder and would
        silently apply to whatever is created at that path next."""
        from .libraries.user import numbered_key
        lib = self._lib_row_for_path(folder)
        if lib is None:
            return False
        overrides = dict(lib.get('numbered_files') or {})
        if not overrides:
            return False
        key = numbered_key(self._expand_path(lib.get('path', '')), folder)
        if not key:
            return False
        low = key.lower()
        kept = {k: v for k, v in overrides.items()
                if not _numbered_key_at_or_under(k, low)}
        if kept == overrides:
            return False
        self._set_numbered_map(lib, kept)
        return True

    def _set_numbered_map(self, lib: dict, mapping: dict) -> None:
        """Write a library row's numbered_files map (key dropped when empty) and
        push it onto the live provider, which predates the config write."""
        if mapping:
            lib['numbered_files'] = mapping
        else:
            lib.pop('numbered_files', None)
        for e in self._all_entries:
            prov = getattr(e, 'library', None)
            if getattr(prov, 'name', None) == lib.get('name'):
                prov.numbered_files = dict(mapping)
                return

    def _rewrite_numbered_override(self, src_folder: str, dst_folder: str) -> bool:
        """Carry per-directory numbered-files overrides across a folder rename or
        move, including a cross-library move. A library ROOT rename needs none —
        the keys are relative to that root, so they survive it unchanged."""
        from .libraries.user import numbered_key
        src_lib = self._lib_row_for_path(src_folder)
        dst_lib = self._lib_row_for_path(dst_folder)
        if src_lib is None or dst_lib is None:
            return False
        overrides = dict(src_lib.get('numbered_files') or {})
        if not overrides:
            return False
        src_key = numbered_key(self._expand_path(src_lib.get('path', '')), src_folder)
        dst_key = numbered_key(self._expand_path(dst_lib.get('path', '')), dst_folder)
        if not src_key or dst_key is None:
            return False
        low = src_key.lower()
        moved, kept = {}, {}
        for k, v in overrides.items():
            if _numbered_key_at_or_under(k, low):
                moved[dst_key + k[len(src_key):]] = v
            else:
                kept[k] = v
        if not moved:
            return False
        if src_lib is dst_lib:
            kept.update(moved)
            self._set_numbered_map(src_lib, kept)
        else:
            self._set_numbered_map(src_lib, kept)
            target = dict(dst_lib.get('numbered_files') or {})
            target.update(moved)
            self._set_numbered_map(dst_lib, target)
        return True

    def _on_numbered_files_mode_changed(self, folder: str, mode: str):
        """Nav-tree 'Numbered Files' override. Stored root-relative on the library
        row; the provider's scan identity includes it, so the cache re-keys itself."""
        from .libraries.user import numbered_key
        hip_root = self._active_hip_local_root
        if hip_root and os.path.normcase(os.path.normpath(folder)) == os.path.normcase(os.path.normpath(hip_root[1])):
            if mode != self._hip_numbered_mode:
                self._hip_numbered_mode = mode
                self._save_user_libs_config()
                self._load_libraries(smart=True)
            return
        lib = self._lib_row_for_path(folder)
        if lib is None:
            return
        key = numbered_key(self._expand_path(lib.get('path', '')), folder)
        if key is None:
            return
        current = dict(lib.get('numbered_files') or {})
        low = key.replace(os.sep, '/').strip('/').lower()
        updated = {k: v for k, v in current.items()
                   if k.replace(os.sep, '/').strip('/').lower() != low}
        if mode != 'auto':
            updated[key] = mode
        if updated == current:
            return
        self._set_numbered_map(lib, updated)
        self._save_user_libs_config()
        provider = next((e.library for e in self._all_entries
                         if getattr(e.library, 'name', None) == lib.get('name')), None)
        if provider is None:
            self._load_libraries(smart=True)
            return
        self._reload_library(provider, force=True)

    def _drain_one_scoped_reload(self):
        if not self._pending_scoped_reloads or self._scan_worker is not None:
            return   # empty, or a new full scan owns the refresh — its finish re-schedules
        name = self._pending_scoped_reloads.pop()
        # re-resolves the LIVE provider by name (post-scan instances differ); its nested _on_scan_finished re-schedules the next drain
        self._on_reload_library_requested(name)
        if self._scan_worker is None:   # ran sync — apply the parked selection an async finish would have handled
            self._apply_pending_scoped_select()

    def _current_path_roots(self) -> list:
        from . import library_paths
        library_paths.install(self._user_libs)
        path_roots = library_paths.path_roots(self._user_libs)
        if self._active_hip_local_root:
            path_roots.append(self._active_hip_local_root[:2])
        return path_roots

    def _reload_library(self, provider, force: bool = True, changed_paths=None):
        """Rescan one library and refresh UI in place; leave other libs alone.

        Sync — single-lib scan is fast enough that bypassing _ScanWorker
        avoids the multi-second full-rescan stall. If a worker scan is
        already in flight, the request queues behind it instead.
        """
        session_snapshot.invalidate(_USER_LIBS_FILE, {provider.name})
        getattr(self, '_session_digests', {}).pop(provider.name, None)
        if self._scan_worker is not None:
            # queue by NAME — _load_libraries builds fresh provider instances, and merging against a stale object would duplicate the library
            self._pending_scoped_reloads.add(provider.name)
            return
        if getattr(provider, '_session_identity', None) is not None:
            provider._session_identity = session_snapshot.identity(provider, self._expand_path(
                getattr(provider, 'remote_root', '')), self._scan_cache_dir())
        _ab = getattr(provider, '_abort_scan', None)
        if _ab is not None and _ab():
            # Defence-in-depth, unreachable today: a cancelled worker's flag stays installed so its
            # abandoned threads stay pollable, and scan() below now RAISES on a live flag rather
            # than returning a partial list — which out of this Qt slot would be an uncaught
            # exception. Today every provider reaching here has been cleared by the clean-unwind
            # branch (both cancel sites disconnect `finished` then rebuild fresh providers), so the
            # branch never fires; it exists so a future caller holding a provider from outside
            # _all_entries fails safe. Queue rather than drop, so the request is not lost.
            self._pending_scoped_reloads.add(provider.name)
            return

        if changed_paths:
            from .incremental import scoped_provider
            previous = [e for e in self._all_entries if e.library is provider]
            scoped = scoped_provider(provider, previous, changed_paths)
            if scoped is not None:
                self._reload_library_async(scoped, True)
                self._scan_worker._scoped_provider = provider
                return
            # Live edits in flat libraries still require a full scan, but that
            # scan must not block the UI while the user is importing assets.
            self._reload_library_async(provider, force)
            return
        if getattr(provider, '_remote_backed', lambda: False)():
            self._reload_library_async(provider, force)   # a NAS/cloud walk must not run on the main thread
            return

        from .scan_cache import (begin_scan_cache_generation,
                                 load_scan_cache, save_scan_cache)

        self._scan_notice_yielded = False
        self._saved_scan_path = self._nav_tree.selected_path()

        scan_dir = self._scan_cache_dir()
        begin_scan_cache_generation(provider, scan_dir)
        _cache_on = bool(getattr(provider, '_cache_enabled', lambda: False)())
        offline_synced = (_cache_on and not provider.remote_reachable())
        skipped = set(self._last_skipped_libs)
        skipped.discard(provider.name)               # re-judge the reloaded lib on THIS scan's outcome
        _mis_var = provider.remote_misconfigured() if offline_synced else ''
        if _mis_var:
            # Remote var unset on this machine → live LOCAL scan (new downloads
            # appear), never saved; skipped spares favorites (quiet — no warning).
            from .scan_cache import _record_miss
            _record_miss(provider.name,
                         "remote_root '{}' — ${} is not set on this machine; "
                         'serving a live local scan (not cached)'.format(
                             getattr(provider, 'remote_root', ''), _mis_var))
            new_entries = list(provider.scan())
            skipped.add(provider.name)
        elif offline_synced:
            # Remote offline — keep the last-good cache; don't rescan the partial
            # local tree or overwrite the cache.
            from .scan_cache import load_offline_scan_cache
            cached = load_offline_scan_cache(provider, scan_dir)
            if cached is None:
                # no cache under either identity: keep what the user already sees (B2)
                cached = [e for e in self._all_entries if e.library is provider]
                skipped.add(provider.name)
            new_entries = cached
        elif not _cache_on and not os.path.isdir(getattr(provider, 'root', '')):
            new_entries = []                         # root unreachable — mirror the worker's skip, keep the cache
            skipped.add(provider.name)
        else:
            if force:
                new_entries = list(provider.scan())
            else:
                cached = load_scan_cache(provider, scan_dir)
                new_entries = cached if cached is not None else list(provider.scan())
            if getattr(provider, '_scan_errors', 0):
                skipped.add(provider.name)           # degraded walk — spare favorites, don't cache the partial tree
            else:
                with contextlib.suppress(Exception):
                    save_scan_cache(provider, scan_dir, new_entries)

        if provider.name not in skipped and not offline_synced:
            self._publish_session_provider(provider, new_entries)
        elif provider.name in skipped and not (_mis_var and not getattr(provider, '_scan_errors', 0)):
            previous = [e for e in self._all_entries if e.library is provider]
            if previous:
                new_entries = previous
        self._on_scan_finished(_merge_provider_entries(self._all_entries, provider, new_entries),
                               self._current_path_roots(), sorted(skipped),
                               _protected_names={provider.name} if offline_synced else ())

    def _reload_library_async(self, provider, force: bool):
        """One-library rescan on the scan worker; the worker owns the offline /
        misconfigured / cache branching, so this stays a thin dispatch."""
        self._scan_notice_yielded = False
        self._saved_scan_path = self._nav_tree.selected_path()
        self._btn_reload.setEnabled(False)
        self._btn_reload.setToolTip('Scanning…')
        self._clear_scan_footer()
        self._scan_cancelled = False
        worker = _ScanWorker([(provider, self._scan_cache_dir(), force)],
                             self._current_path_roots(), parent=self)
        worker._scoped_provider = provider   # read back in the slot: a lambda slot would lose sender()
        worker.finished.connect(self._on_scoped_scan_finished)
        worker.progress.connect(self._on_scan_progress)
        worker.sub_progress.connect(self._on_scan_sub_progress)
        self._scan_worker = worker
        worker.start()

    def _select_folder_after_reload(self, path: str) -> bool:
        """select_folder_path for a path the reload may not have surfaced yet — after
        _reload_library_async the tree is still the OLD one, so park the target and
        apply it as each scoped reload (running or queued) finishes."""
        w = self._scan_worker
        if ((w is not None and getattr(w, '_scoped_provider', None) is not None)
                or self._pending_scoped_reloads):
            self._pending_scoped_select = path
            return True
        return self._nav_tree.select_folder_path(path)

    def _apply_pending_scoped_select(self) -> bool:
        """True while the parked target is selected or still owed to a queued scan."""
        target = self._pending_scoped_select
        if not target:
            return False
        if self._nav_tree.select_folder_path(target):
            self._pending_scoped_select = ''
            return True
        if self._pending_scoped_reloads:
            return True
        self._pending_scoped_select = ''
        return False

    def _on_scoped_scan_finished(self, new_entries: list, path_roots: list, skipped_names: list):
        w = self.sender()
        if w is None or w is not self._scan_worker:
            return
        provider = w._scoped_provider
        if provider.name in skipped_names and not new_entries:
            # B2: unreachable and nothing cached — keep what the user already sees (the sync path's contract)
            new_entries = [e for e in self._all_entries if e.library is provider]
        skipped = set(self._last_skipped_libs)
        skipped.discard(provider.name)
        skipped.update(skipped_names)
        saved = list(self._saved_scan_path or [])
        self._on_scan_finished(_merge_provider_entries(self._all_entries, provider, new_entries),
                               path_roots, sorted(skipped))
        if self._apply_pending_scoped_select():
            return
        # The sync path's callers re-anchor right after it returns (delete folder, undo); here the
        # tree is rebuilt only now, so climb to the nearest surviving ancestor of the old selection.
        for depth in range(len(saved) - 1, 0, -1):
            if self._nav_tree.selectedItems():
                break
            self._nav_tree.restore_selection(saved[:depth])

    def _hip_local_root(self):
        # main thread only — _expand_path routes through hou.text.expandString
        if not self._show_hip_tex_library:
            return None
        if self._loader._is_untitled_scene():
            return None
        if any(l.get('name', '') == _HIP_TEX_LIB_NAME for l in self._user_libs):
            return None
        expanded = self._expand_path('$HIP')
        if not expanded:
            return None
        folders = tuple(folder for folder in ('tex', 'geo')
                        if os.path.isdir(os.path.join(expanded, folder)))
        return ('$HIP', expanded, folders) if folders else None

    def _on_hip_file_event(self, event_type):
        import hou
        if event_type in (hou.hipFileEventType.BeforeClear,
                          hou.hipFileEventType.BeforeLoad):
            # Scene is being replaced — a queued wire-up must never land in a
            # scene its gesture didn't target. Pulled bytes stay cached.
            self._cancel_pull_queue()
            return
        if event_type not in (hou.hipFileEventType.AfterLoad,
                              hou.hipFileEventType.AfterSave,
                              hou.hipFileEventType.AfterClear):
            return
        if not self._show_hip_tex_library:
            return
        try:
            # AfterSave fires on every Ctrl+S — only rescan when the root actually changed
            if self._hip_local_root() != self._active_hip_local_root:
                self._load_libraries()
        except RuntimeError:
            pass

    def _on_debug_logging_toggled(self, checked):
        self._debug_logging = bool(checked)
        debug_log.set_enabled(self._debug_logging)
        self._save_user_libs_config()
        if self._debug_logging:
            self._print_diagnostic_header()

    def _print_diagnostic_header(self):
        print('\n'.join(['=== SoulAssetLib diagnostics ==='] + debug_log.environment_lines()
                        + self._diagnostic_session_lines()))

    def _diagnostic_session_lines(self) -> list:
        lines = ['renderer: Karma',
                 'thumbnail_cache: {}'.format(debug_log.quote(self._thumbnail_cache_path or machine_config._env_get(_CACHE_ENV))),
                 'user_libraries_json: {}'.format(debug_log.quote(_USER_LIBS_FILE))]
        for lib in self._user_libs:
            name = lib.get('name', '')
            lines.append('library: ' + debug_log.kv(dict(
                name=name, root=self._expand_path(lib.get('path', '')),
                read_only=bool(lib.get('read_only')), disabled=name in self._disabled_libs,
                synced_cache=bool(lib.get('synced_cache_mode')), remote_root=lib.get('remote_root', '') or '',
                trust_cache=bool(lib.get('trust_cache_on_reload')),
                skip_dirs=len(machine_config.skipped_dirs(name)))))
        return lines

    def _copy_diagnostics(self):
        import hou
        QApplication.clipboard().setText(debug_log.diagnostics(self._diagnostic_session_lines()))
        hou.ui.setStatusMessage('SoulAssetLib: diagnostics copied to the clipboard.', hou.severityType.Message)

    def _clean_preview_hdas(self):
        """Remove any leftover Soul preview HDAs or subnets from /obj."""
        try:
            import hou
            obj = hou.node('/obj')
            if obj:
                for child in list(obj.children()):
                    c_name = child.name().lower()
                    c_type = child.type().name().lower()
                    if any(p in c_type or p in c_name for p in ('karma_preview', 'mat_preview')):
                        if 'soul_' in c_type or 'soul_' in c_name:
                            child.destroy()
        except Exception:
            pass

    def _load_libraries(self, force: bool = False, smart: bool = False):
        from . import library_paths
        library_paths.install(self._user_libs)
        # smart: fingerprint-validate local libs; only effective-synced (cache_on) libs force-walk, since a remote tree has no local fingerprint.
        self._refresh_skipped_dirs()
        self._scan_publish_timer.stop()
        self._pending_scan_publication = None
        self._session_restored = False
        self._cancel_session_display()
        self._scan_notice_yielded = False
        if force:
            self._session_digests.clear()
        # Cancel any in-flight scan; disconnect its signal so stale results
        # don't overwrite whatever the new worker produces.
        self._cancel_prefetch()
        self._pending_scoped_reloads.clear()   # a full reload supersedes queued scoped ones
        self._pending_scoped_select = ''
        if self._scan_worker is not None:
            self._scan_worker.finished.disconnect()
            _safe_disconnect(self._scan_worker.progress)   # a queued progress emit would show the dead scan's status
            _safe_disconnect(self._scan_worker.sub_progress)
            self._scan_worker.cancel()
            self._orphan_worker(self._scan_worker)
            self._scan_worker = None
        if self._geo_thumb_worker is not None:
            self._geo_thumb_worker.finished.disconnect()
            _safe_disconnect(self._geo_thumb_worker.progress)
            self._geo_thumb_worker.cancel()
            self._orphan_worker(self._geo_thumb_worker)
            self._geo_thumb_worker = None
            self._geo_thumb_source_to_entry = {}
            self._pending_thumb_after_geo = None
            if self._geo_thumb_progress is not None:
                self._geo_thumb_progress.close()
                self._geo_thumb_progress = None
        if self._hdri_thumb_worker is not None:
            self._hdri_thumb_worker.finished.disconnect()
            _safe_disconnect(self._hdri_thumb_worker.progress)
            self._hdri_thumb_worker.cancel()
            self._orphan_worker(self._hdri_thumb_worker)
            self._hdri_thumb_worker = None
            self._hdri_thumb_source_to_entry = {}
            self._pending_thumb_after_hdri = None
            if self._hdri_thumb_progress is not None:
                self._hdri_thumb_progress.close()
                self._hdri_thumb_progress = None
        if self._texture_thumb_worker is not None:
            self._texture_thumb_worker.finished.disconnect()
            _safe_disconnect(self._texture_thumb_worker.progress)
            self._texture_thumb_worker.cancel()
            self._orphan_worker(self._texture_thumb_worker)
            self._texture_thumb_worker = None
            self._texture_thumb_source_to_entry = {}
            if self._texture_thumb_progress is not None:
                self._texture_thumb_progress.close()
                self._texture_thumb_progress = None
        self._btn_reload.setEnabled(False)
        self._btn_reload.setToolTip('Scanning…')
        self._saved_scan_path = self._nav_tree.selected_path()

        # Resolve all paths on the main thread — hou.text.expandString is not
        # thread-safe and must not be called from the worker.
        scan_dir = self._scan_cache_dir()
        jobs: list = []
        path_roots: list = []

        self._prescan_skipped = []
        for lib in self._user_libs:
            raw_path = lib.get('path', '')
            lib_path = library_paths.root(lib)
            # On-demand caching works for any library (it may live on a NAS).
            # We only read the remote and write the local cache. cache_on is the
            # EFFECTIVE state — it also requires this machine to have opted in
            # (SOULASSETLIB_ONDEMAND_CACHE=1); otherwise treat the lib as local-only.
            remote = self._lib_effective_remote(lib)
            cache_on = (_ondemand_cache_allowed()
                        and bool(lib.get('synced_cache_mode', False))
                        and bool(remote))
            lib_name = lib.get('name', '') or os.path.basename(lib_path or raw_path)
            if not lib_path:
                if lib_name:
                    self._prescan_skipped.append(lib_name)
                continue
            if lib.get('name', '') in self._disabled_libs:
                continue                     # deliberate disable — spared by _disabled_libs, not an "unavailable" warning
            provider = GenericLibraryProvider(
                lib_name, lib_path,
                read_only=bool(lib.get('read_only', False)),
                ignore_patterns=lib.get('ignore', ''),
                ignore_dir_patterns=lib.get('ignore_dirs', ''),
                prefer_16bit=self._prefer_16bit,
                numbered_files=lib.get('numbered_files') or {},
                default_numbered_mode=self._numbered_files_default,
                skip_dirs=self._skip_paths(lib_name),
            )
            # Stamp the CONFIGURED values; _cache_enabled() applies the per-machine
            # opt-in, so the effective state is consistent everywhere it's checked.
            provider.synced_cache_mode = bool(lib.get('synced_cache_mode', False))
            provider.remote_root = remote
            # cloud placeholders make a lib on-demand without a NAS remote_root
            provider._cloud_backed = self._is_under_cloud_root(lib_path)
            provider.trust_cache_on_reload = bool(lib.get('trust_cache_on_reload', False))
            conflict = self._lib_cache_conflict(lib) if cache_on else ''
            if conflict:
                # Overlapping roots would scan the cache as remote content; run as a plain local library instead.
                from .scan_cache import _record_miss
                _record_miss(lib_name, 'cache roots conflict: {} — running as a local library'.format(conflict))
                provider.remote_root = ''
                cache_on = False
            job_force = _reload_job_force(lib, force, smart, cache_on)
            provider._session_identity = session_snapshot.identity(
                provider, self._expand_path(provider.remote_root), self._scan_cache_dir())
            jobs.append((provider, scan_dir, job_force))
            if raw_path:
                path_roots.extend(library_paths.path_roots([lib]))

        self._active_hip_local_root = self._hip_local_root()
        if self._active_hip_local_root:
            raw, expanded, _ = self._active_hip_local_root
            provider = _HipLocalProvider(_HIP_TEX_LIB_NAME, expanded,
                                         prefer_16bit=self._prefer_16bit,
                                         numbered_files={'': self._hip_numbered_mode},
                                         default_numbered_mode=self._numbered_files_default)
            provider.cache_disabled = True
            provider.numbered_override_root_only = True
            jobs.insert(0, (provider, scan_dir, force))
            path_roots.append((raw, expanded))

        # cloud libs drive the availability UX without the SOULASSETLIB_ONDEMAND_CACHE opt-in
        self._any_cloud_backed = any(getattr(j[0], '_cloud_backed', False) for j in jobs)
        self._loader.set_path_roots(path_roots)

        # Tell the nav tree which paths are read-only so folder drag-to-move
        # refuses to initiate or accept drops there.
        self._nav_tree.set_readonly_root_paths([
            self._expand_path(lib.get('path', ''))
            for lib in self._user_libs
            if lib.get('read_only') and lib.get('path')
            and lib.get('name', '') not in self._disabled_libs
        ])

        # Start immediately. The 1.5 s "let Houdini finish startup I/O" guard
        # is now applied INSIDE the worker, only before the first live scan
        # (cache miss). A warm cache reads its JSON right away — no delay — so
        # the browser shows in a few hundred ms instead of 1.5 s+ on restart.
        # Force-reload (Reload button) keeps zero delay.
        # Start scanning immediately without artificial delay
        scan_delay = 0.0
        self._grid.hide_scanning()   # clears a previous scan's 'Cancelling…' button state
        # Same reason: a superseded worker's finished is disconnected, so its
        # line would sit there naming a dead scan until this one's first emit.
        self._clear_scan_footer()
        self._scan_cancelled = False
        if not self._lib_scan_done and not force and not smart:
            self._restore_session_entries(jobs, path_roots)
        self._scan_worker = _ScanWorker(jobs, path_roots, parent=self, scan_delay=scan_delay)
        self._scan_worker.finished.connect(self._on_scan_finished)
        self._scan_worker.progress.connect(self._on_scan_progress)
        self._scan_worker.sub_progress.connect(self._on_scan_sub_progress)
        self._scan_worker.start()

    def _restore_session_entries(self, jobs, path_roots):
        entries = []
        restored = False
        for provider, _scan_dir, _force in jobs:
            key = getattr(provider, '_session_identity', None)
            if key is None:
                continue
            payload = session_snapshot.lookup(_USER_LIBS_FILE, provider.name, key)
            if payload is not None:
                entries.extend(session_snapshot.decode(payload, deepcopy(provider)))
                self._session_digests[provider.name] = (key, session_snapshot.digest(payload))
                restored = True
        if restored:
            self._session_restored = True
            self._loader.set_path_roots(path_roots)
            startup_path = self._saved_scan_path or self._startup_collection_path
            self._present_entries(entries)
            if startup_path and self._nav_tree.selected_path() != startup_path:
                self._pending_startup_path = list(startup_path)

    def _on_scan_progress(self, done: int, total: int, name: str):
        msg = f'SoulAssetLib: scanning {name}… ({done}/{total})'
        self._btn_reload.setToolTip(msg)
        try:
            import hou
            if not self._session_restored:
                hou.ui.setStatusMessage(msg, hou.severityType.Message)
        except Exception:
            pass
        self._scan_lib_progress = (done, total)
        self._set_scan_footer(name, done, total)
        # Cold-cache scans can leave the grid blank for a while — the status
        # bar alone reads as nothing-is-happening. Only while the grid has
        # nothing to show yet; never interrupts an already-populated grid.
        if self._grid.is_empty() and not self._session_restored:
            self._grid.show_scanning(name, done, total)

    def _on_scan_cancel_requested(self):
        """Cancel the running scan. The worker still emits finished (with the
        libraries it got through), so the grid populates from the partial set
        and unscanned libraries count as skipped — favourites survive."""
        if self._scan_worker is not None:
            self._scan_cancelled = True
            self._scan_worker.cancel()

    def _on_scan_sub_progress(self, dirs: int, entries: int, est_total: int, name: str):
        # Heartbeat WITHIN one library's scan — the library-level tick above
        # only advances once per library, so a single big one (e.g. GSG) reads
        # as fully stalled for its whole duration without this.
        done, total = getattr(self, '_scan_lib_progress', (1, 1))
        self._set_scan_footer(name, done, total, dirs, entries, est_total)
        # The overlay is the empty-grid surface only — it must never cover a
        # populated grid. The footer line above carries the same heartbeat there.
        if self._grid.is_empty() and not self._session_restored:
            self._grid.show_scanning(name, done, total, dirs, entries, est_total)

    def _set_scan_footer(self, name: str, done: int, total: int,
                         dirs: int = -1, entries: int = -1, est_total: int = -1) -> None:
        """Live scan progress in the footer's reserved status slot — the surface
        for a rescan, where the grid is already populated so the overlay can't
        show. Counts are for the CURRENT library, like the overlay's detail line.

        est_total is a FOLDER estimate from the previous scan's cache (not an
        asset one, and not live) — it qualifies the folder count only, and is
        dropped once the live count passes it rather than showing '842 of ~9'."""
        if getattr(self, '_session_restored', False) or getattr(self, '_scan_notice_yielded', False):
            return
        lbl = getattr(self, '_scan_status', None)
        if lbl is None:
            return
        head = 'Scanning {} ({}/{})…'.format(name, done, total)
        of_total = scan_estimate_suffix(dirs, est_total)
        if dirs < 0:
            text = head
        elif entries < 0:
            # _dir_fingerprint pre-check, not the live scan — no assets concept yet.
            text = '{} checking cache, {:,}{} folders'.format(head, dirs, of_total)
        else:
            found = ' · {:,} assets'.format(entries) if entries > 0 else ''
            text = '{} {:,}{} folders{}'.format(head, dirs, of_total, found)
        self._show_scan_footer_text(lbl, text)

    def _show_scan_footer_text(self, lbl, text: str) -> None:
        """Elided to the label's own width, never the layout's: an unelided
        QLabel's minimumSizeHint is its full text width, which would raise the
        whole panel's minimum for the length of every scan (and re-flow it ~7×/s
        as the digits change). Size policy Ignored keeps the pressure off; this
        keeps the text readable inside it. ElideMiddle because the counts at the
        tail are the point and the library name at the head is the context.
        Width is 0 before the first layout — show it whole and let the next
        heartbeat (0.15 s) elide it."""
        lbl.setToolTip(text)
        w = lbl.width()
        lbl.setText(lbl.fontMetrics().elidedText(text, _ELIDE_M, w) if w > 0 else text)

    def _clear_scan_footer(self) -> None:
        if getattr(self, '_scan_notice_yielded', False):
            return
        lbl = getattr(self, '_scan_status', None)
        if lbl is not None:
            lbl.setText('')
            lbl.setToolTip('')   # an empty label still has a hover target across the whole trailing half of the row

    def _show_import_notes(self) -> None:
        """What the batch just imported could not do, in the footer's status
        slot (and Houdini's status bar for a folded footer). Stays until the
        next scan or import line replaces it; never a popup."""
        notes = self._loader.pop_import_notes()
        if not notes:
            return
        if getattr(self, '_session_restored', False):
            self._scan_notice_yielded = True
        notes.sort(key=lambda note: _LOAD_FAILED not in note)
        text = ' · '.join(notes)
        lbl = getattr(self, '_scan_status', None)
        if lbl is not None:
            self._show_scan_footer_text(lbl, text)
        try:
            import hou
            if hou.isUIAvailable():
                failed = any(_LOAD_FAILED in n for n in notes)
                hou.ui.setStatusMessage('SoulAssetLib: ' + text, severity=(
                    hou.severityType.Warning if failed else hou.severityType.Message))
        except Exception:
            pass

    def _refresh_footer_visibility(self):
        row = getattr(self, '_footer_row', None)
        if row is not None:
            row.setVisible(self._show_asset_counter)

    def _refresh_asset_counter(self):
        self._refresh_footer_visibility()
        lbl = getattr(self, '_asset_counter', None)
        if lbl is None:
            return
        n = self._group_entry_count()
        lbl.setText('{:,} assets'.format(n) if n else '')
        lbl.setStyleSheet(theme.muted_label_style())
        lbl.setToolTip('No edition-based asset limit.')

    def _group_entry_count(self) -> int:
        """Total countable group entries (one per grid card) across all
        libraries. Shares is_countable_entry with the nav tree so every
        surfaced count agrees."""
        return sum(1 for e in self._all_entries if is_countable_entry(e))

    def _reconcile_session_entries(self, worker, entries, skipped_names):
        old_groups = {}
        new_groups = {}
        for entry in self._all_entries:
            if entry.library is not None:
                old_groups.setdefault(entry.library.name, []).append(entry)
        for entry in entries:
            if entry.library is not None:
                new_groups.setdefault(entry.library.name, []).append(entry)
        replacements = {}
        for provider, _, _ in worker._jobs:
            name = provider.name
            key = getattr(provider, '_session_identity', None)
            previous = old_groups.get(name, [])
            if previous and (getattr(previous[0].library, '_session_identity', None) != key
                             or previous[0].library.root != provider.root):
                previous = []
            ticket = worker._session_tickets.get(name)
            valid = ticket is None or session_snapshot.valid(ticket)
            complete = (name in worker._complete_names and valid
                        and not getattr(worker, '_cancelled', False))
            incoming = new_groups.get(name, [])
            payload = worker._session_payloads.get(name)
            if (name in getattr(worker, '_local_fallback_names', ()) and valid
                    and not getattr(worker, '_cancelled', False)):
                replacements[name] = incoming
                self._session_digests.pop(name, None)
                continue
            if not complete:
                offline_served = (name in getattr(worker, '_offline_served_names', ())
                                  and valid and not getattr(worker, '_cancelled', False))
                if not offline_served and name not in skipped_names:
                    skipped_names.append(name)
                if incoming and not previous and getattr(worker, '_cancelled', False):
                    detached = copy(provider)
                    detached._abort_scan = None
                    detached._progress_cb = None
                    detached.__dict__.pop('_scan_cache_generation', None)
                    for entry in incoming:
                        entry.library = detached
                replacements[name] = previous if previous or not valid else incoming
                continue
            if payload is not None:
                stamp = (key, session_snapshot.digest(payload))
                reuse_previous = bool(previous) and getattr(self, '_session_restored', False)
                if reuse_previous and self._session_digests.get(name) == stamp:
                    incoming = previous
                elif reuse_previous:
                    old_payload = session_snapshot.lookup(_USER_LIBS_FILE, name, key)
                    if (old_payload is not None and self._session_digests.get(name)
                            == (key, session_snapshot.digest(old_payload))):
                        incoming = session_snapshot.reuse_unchanged(previous, incoming, old_payload, payload)
                session_snapshot.publish(ticket, payload)
                self._session_digests[name] = stamp
            else:
                self._session_digests.pop(name, None)
            replacements[name] = incoming
        if getattr(worker, '_scoped_provider', None) is not None:
            provider = worker._scoped_provider
            return _merge_provider_entries(self._all_entries, provider, replacements[provider.name])
        return [entry for provider, _, _ in worker._jobs
                for entry in replacements[provider.name]]

    def _publish_session_provider(self, provider, entries):
        key = getattr(provider, '_session_identity', None)
        if key is None or getattr(provider, 'cache_disabled', False):
            return
        try:
            key = session_snapshot.identity(provider, self._expand_path(
                getattr(provider, 'remote_root', '')), self._scan_cache_dir())
            provider._session_identity = key
            payload = session_snapshot.encode(entries)
            ticket = session_snapshot.begin(_USER_LIBS_FILE, provider.name, key)
            session_snapshot.publish(ticket, payload)
            self._session_digests[provider.name] = (key, session_snapshot.digest(payload))
        except Exception:
            debug_log.exc('session_snapshot')

    def _register_library_hdas(self, entries):
        from . import hda_registry
        hdas = [entry for entry in entries if entry.metadata.get('hda_library')]
        if not hdas:
            return
        def register():
            try:
                hda_registry.register_entries(hdas, self._user_libs)
            except Exception:
                debug_log.exc('hda_registration')
        QTimer.singleShot(0, register)

    def _present_entries(self, all_entries, preserve_view=False):
        self._register_library_hdas(all_entries)
        self._view_revision = getattr(self, '_view_revision', 0) + 1
        selected_path = (self._nav_tree.selected_path() if preserve_view and self._session_restored else
                         self._saved_scan_path or self._startup_collection_path)
        if selected_path in (['@polyhaven-online'], ['Poly Haven'], ['@polyhaven']):
            selected_path = []
        if self._pending_startup_path:
            selected_path = self._pending_startup_path
            self._pending_startup_path = None
        if selected_path in (['@polyhaven-online'], ['Poly Haven'], ['@polyhaven']):
            selected_path = []
        if self._saved_scan_path in (['@polyhaven-online'], ['Poly Haven'], ['@polyhaven']):
            self._saved_scan_path = []
        grid_state = self._grid.capture_view_state() if preserve_view else None
        browse_path = self._browse_path if preserve_view else ''
        preview_entry = getattr(self._preview, '_current_entry', None)
        self._stamp_favorites_on_entries(all_entries)
        if self._session_restored:
            for entry in all_entries:
                entry._session_display = True
                entry._session_preview_deferred = True

        # Locked entries stay IN the list — the cap is a display/action rule, not a data one,
        # so every consumer below still sees the whole library. Positions come from the whole
        # configuration, so a library switched off on this machine still holds its own.
        self._cap_locked_count = (usd_catalog.mark_cap_locked(all_entries, is_countable_entry)
                                  if monetization is not None else 0)
        self._all_entries      = all_entries
        self._tag_counts_cache = None
        self._all_entries_flat = []       # built lazily on first Maps activation
        self._rebuild_provider_index()

        # Recursive asset counts per folder — used by Browse-mode folder tiles
        # for the "12 items" badge. Walk every entry's folder ancestors once
        # so the tile lookup is O(1).
        counts: dict = {}
        leaf_counts: dict = {}
        norm_memo: dict = {}
        for e in all_entries:
            if e.asset_type == 'folder' or not e.folder_path:
                continue
            fp = e.folder_path
            norm = norm_memo.get(fp)
            if norm is None:
                norm = os.path.normcase(os.path.normpath(fp))
                norm_memo[fp] = norm
            leaf_counts[norm] = leaf_counts.get(norm, 0) + 1
            e._norm_folder = norm   # memoized for _immediate_assets/_descendant_assets/_dominant_asset_type_under
            e._search_key = f"{e.name}\0{fp}\0{e.asset_type}\0{getattr(e, '_filter_format', '')}".lower()
        for norm, n in leaf_counts.items():
            while norm:
                counts[norm] = counts.get(norm, 0) + n
                parent = os.path.dirname(norm)
                if parent == norm:
                    break
                norm = parent
        self._folder_asset_count = counts
        self._refresh_lib_status_column()
        self._refresh_asset_counter()

        # Preview-path backfill from generated cache thumbnails is now LAZY:
        # resolved per visible folder in _apply_filter (_resolve_preview_for),
        # so a 10k-entry library no longer pays a ~200 ms main-thread pass on
        # every load for thumbnails the user may never look at.

        self._grid.set_cache_root(self._cache_root())
        self._preview.set_thumb_cache_root(self._cache_root())
        nav_scroll = self._nav_tree.scroll_position()
        blocked = self._nav_tree.blockSignals(True)
        try:
            self._nav_tree.set_entries(self._all_entries, expand_map=self._expand_map(),
                                       favorites_keys=self._favorites, skipped_dirs=self._tree_skipped_dirs())
            if selected_path:
                for depth in range(len(selected_path), 0, -1):
                    self._nav_tree.restore_selection(selected_path[:depth])
                    if self._nav_tree.selected_path():
                        break
            if not self._nav_tree.selected_path():
                self._nav_tree.select_first_library()
        finally:
            self._nav_tree.blockSignals(blocked)
        self._refresh_startup_combo()
        self._refresh_collection_combo()
        self._nav_entries = self._nav_tree.selected_entries()
        self._nav_tree.restore_scroll_position(nav_scroll)
        self._sync_library_watch()

        if browse_path and self._provider_for_path(browse_path) is None:
            browse_path = ''
        self._browse_path = browse_path
        paint_started = profiling.now_ms()
        self._apply_filter()
        self._sync_collection_combo_to_tree()
        if grid_state is not None:
            self._grid.restore_view_state(grid_state)
            key = grid_state['current'] or self._grid.entry_identity(preview_entry)
            current = self._grid.entry_for_identity(key) if key is not None else None
            if current is not None and current.asset_type == 'folder':
                key = self._grid.entry_identity(preview_entry)
                current = next((entry for group in (self._all_entries, self._all_entries_flat)
                                for entry in group if entry.asset_type != 'folder'
                                and self._grid.entry_identity(entry) == key), None) if key is not None else None
            if current is not preview_entry:
                self._preview.set_entry(current)
        return profiling.now_ms() - paint_started

    def _retry_scan_publication(self):
        pending = self._pending_scan_publication
        self._pending_scan_publication = None
        if pending is not None:
            worker, entries, roots, skipped = pending
            self._on_scan_finished(entries, roots, skipped, _worker=worker)
        self._publish_session_folders()

    def _on_scan_finished(self, all_entries: list, path_roots: list, skipped_names: list,
                          _worker=None, _protected_names=()):
        _w = _worker if _worker is not None else self.sender()
        is_worker = hasattr(_w, '_session_tickets')
        if is_worker and _w is not self._scan_worker:
            return                            # queued emit from a superseded worker (delivered even after disconnect)
        if is_worker and self._session_restored and (
                QApplication.mouseButtons() or QApplication.activePopupWidget() is not None
                or QApplication.activeModalWidget() is not None):
            self._pending_scan_publication = (_w, all_entries, path_roots, skipped_names)
            self._scan_publish_timer.start()
            return
        _prof = profiling.enabled()
        _lib_timings = list(getattr(_w, '_timings', [])) if _prof else []
        _t_post = profiling.now_ms() if _prof else 0.0
        if is_worker:
            all_entries = self._reconcile_session_entries(_w, all_entries, skipped_names)
            _w._session_payloads.clear()
        self._scan_worker = None
        self._clear_scan_footer()
        self._grid.hide_scanning()
        skipped_names = list(skipped_names) + [n for n in self._prescan_skipped if n not in skipped_names]
        self._last_skipped_libs = set(skipped_names)

        # Tell the loader which raw→expanded root pairs to use when relativizing
        # paths in Houdini SOPs.  Configured roots (e.g. '$STUDIO/...') are tried
        # first so the stored variable name is preserved exactly as the user typed it.
        self._loader.set_path_roots(path_roots)

        protected_names = set(skipped_names) | set(_protected_names)
        if is_worker:
            protected_names.update(getattr(_w, '_offline_served_names', ()))
        if self._prune_orphan_favorites(all_entries, skipped_libs=protected_names):
            self._save_favorites_state()
        changed = (len(all_entries) != len(self._all_entries)
                   or any(a is not b for a, b in zip(all_entries, self._all_entries)))
        had_listing = self._lib_scan_done or self._session_restored
        self._lib_scan_done = True
        paint_ms = 0.0
        if changed or not had_listing:
            paint_ms = self._present_entries(all_entries, preserve_view=had_listing)
        else:
            self._refresh_lib_status_column()
            if self._grid.is_empty():
                self._apply_filter()
        if _prof:
            profiling.emit_report(sum(t[1] for t in _lib_timings), _lib_timings,
                                  profiling.now_ms() - _t_post - paint_ms, paint_ms)

        self._btn_reload.setEnabled(True)
        # Misconfigured-remote libs self-resolve to local scans — they ride
        # skipped_names only for favorites protection, not as a user warning.
        _quiet = {_HIP_TEX_LIB_NAME}
        if skipped_names and _ondemand_cache_allowed():
            from .libraries.base import leading_env_unset
            _quiet |= {e.get('name', '') for e in self._user_libs
                       if (e.get('synced_cache_mode')
                           and leading_env_unset(self._lib_effective_remote(e)))}
        loud = [n for n in skipped_names if n not in _quiet]
        if loud:
            from .scan_cache import LAST_MISS_REASONS
            # LAST_MISS_REASONS values are (timestamp, reason) tuples
            reasons = '\n'.join('• {}: {}'.format(
                n, LAST_MISS_REASONS.get(n, (0, 'see console log'))[1]) for n in loud)
            self._btn_reload.setToolTip(
                f'Reload libraries  ·  Shift-click: force-rescan all\n'
                f'⚠ {len(loud)} library(ies) skipped:\n{reasons}'
            )
        else:
            self._btn_reload.setToolTip('Reload libraries  ·  Shift-click: force-rescan all')
        try:
            import hou
            if loud:
                hou.ui.setStatusMessage(
                    'SoulAssetLib: {} library(ies) skipped — {} · details in Settings → Libraries'
                    .format(len(loud), ', '.join(loud)),
                    severity=hou.severityType.ImportantMessage)
            elif not self._session_restored:
                hou.ui.setStatusMessage('')
        except Exception:
            pass

        # Auto-render geo previews for entries belonging to libraries that
        # were just registered, or single files just saved via "Save Asset…"
        # (gated on the prefs toggle).
        if (self._pending_auto_thumb_libs or self._pending_auto_thumb_files) and self._auto_thumbnails:
            pending_libs = self._pending_auto_thumb_libs
            pending_files = self._pending_auto_thumb_files
            self._pending_auto_thumb_libs = set()
            self._pending_auto_thumb_files = set()
            _cr = self._cache_root()
            targets = []
            for e in all_entries:
                at = getattr(e, 'asset_type', None)
                if at not in ('model', 'node_tree'):
                    continue
                lib_name = getattr(e.library, 'name', '') if e.library else ''
                file_path = os.path.normpath((e.metadata or {}).get('file', ''))
                if lib_name not in pending_libs and file_path not in pending_files:
                    continue
                ntm = (e.metadata or {}).get('node_tree_meta', {})
                if at == 'node_tree' and (ntm.get('renderer') or ntm.get('material_flag')):
                    targets.append(e)
                else:
                    # Resolve lazily first so an existing on-disk cache thumbnail
                    # isn't needlessly regenerated (backfill no longer runs at load).
                    self._resolve_preview_for(e, _cr)
                    pp = getattr(e, 'preview_path', None)
                    if (pp and os.path.isfile(pp)) or _default_virtual_preview(e):
                        continue
                    targets.append(e)
            if targets:
                QTimer.singleShot(0, lambda t=targets: self._on_thumbnail_generate_requested(t))

        pending_sub = getattr(self, '_pending_substance_thumb_paths', None)
        if pending_sub:
            sub_paths = set(pending_sub)
            pending_sub.clear()
            _cr = self._cache_root()
            sub_targets = []
            for e in all_entries:
                at = getattr(e, 'asset_type', None)
                if at not in ('model', 'hdri', 'pbr', 'texture', 'atlas'):
                    continue
                md = e.metadata or {}
                candidates = []
                if md.get('file'):
                    candidates.append(md['file'])
                for ch_val in (md.get('channels') or {}).values():
                    if isinstance(ch_val, dict):
                        candidates.extend(ch_val.values())
                    elif ch_val:
                        candidates.append(ch_val)
                matched = any(
                    c and os.path.normcase(os.path.abspath(str(c))) in sub_paths
                    for c in candidates
                )
                if not matched:
                    continue
                self._resolve_preview_for(e, _cr)
                pp = getattr(e, 'preview_path', None)
                if pp and os.path.isfile(pp):
                    continue
                sub_targets.append(e)
            if sub_targets:
                QTimer.singleShot(0, lambda t=sub_targets: self._on_thumbnail_generate_requested(t, force=False))

        if self._pending_scoped_reloads:
            # event-loop hop is mandatory: sender() stays the finished _ScanWorker for this whole slot, so a direct nested _on_scan_finished is eaten by the stale-worker guard above
            QTimer.singleShot(0, self._drain_one_scoped_reload)
        self._session_restored = False

    def _cache_root(self) -> str:
        explicit = self._resolve_env(_CACHE_ENV)
        if explicit:
            return explicit
        return os.path.join(_PACKAGE_ROOT, 'cache', 'thumbs')

    def _resolve_env(self, key: str) -> str:
        value = machine_config._env_get(key)
        if not value:
            try:
                import hou
                value = hou.getenv(key) or ''
            except ImportError:
                pass
        return value

    _HOUDINI_ICON_CACHE = {}

    @classmethod
    def _houdini_icon(cls, name: str):
        """Return a QIcon from Houdini's icon set, cached for fast lookup."""
        if not name:
            return None
        if name in cls._HOUDINI_ICON_CACHE:
            return cls._HOUDINI_ICON_CACHE[name]
        icon = None
        try:
            import hou
            icon = hou.qt.createIcon(name)
        except Exception:
            pass
        if icon is None or icon.isNull():
            icon = QIcon.fromTheme(name.lower().replace('_', '-'))
        cls._HOUDINI_ICON_CACHE[name] = icon
        return icon

    _EXPAND_PATH_CACHE = {}

    @classmethod
    def _expand_path(cls, path: str) -> str:
        """Expand $VAR / %VAR% references, falling back to hou.text.expandString (cached)."""
        if not path:
            return ''
        if path in cls._EXPAND_PATH_CACHE:
            return cls._EXPAND_PATH_CACHE[path]
        expanded = os.path.expandvars(path)
        if '$' in expanded:
            try:
                import hou
                expanded = hou.text.expandString(expanded)
            except Exception:
                pass
        if len(cls._EXPAND_PATH_CACHE) < 1000:
            cls._EXPAND_PATH_CACHE[path] = expanded
        return expanded

    # ------------------------------------------------------------------
    # Preferences
    # ------------------------------------------------------------------

    def _on_toolbar_renderer_changed(self, text: str):
        self._preview.set_renderer('Karma')
        self._default_renderer = 'Karma'
        self._save_user_libs_config()

    def _sync_preview_instance_method(self, index: int):
        if index != 0 or self._default_instance_method == self._preview_instance_method_pref:
            return
        self._preview.set_instance_method_options(
            self._scatter_instances_available, self._default_instance_method)
        self._preview_instance_method_pref = self._default_instance_method

    def _sync_preview_single_usd_node(self, index: int):
        if index != 0 or self._combine_crowd_references == self._preview_single_usd_node_pref:
            return
        self._preview.set_default_single_usd_node(self._combine_crowd_references)
        self._preview_single_usd_node_pref = self._combine_crowd_references

    def _update_format_columns_enabled(self):
        enabled = not self._simple_import
        if hasattr(self, '_geo_format_cards'):
            for card in self._geo_format_cards.values():
                card.setEnabled(enabled)

    def _on_label_align_changed(self, text: str):
        align = _LABEL_ALIGNS.get(text, _ALIGN_HC)
        self._grid.set_text_alignment(align)

    def _schedule_user_libs_save(self):
        # Coalesce per-tick spinbox saves into one write (synced-file churn).
        t = getattr(self, '_libs_save_timer', None)
        if t is None:
            t = QTimer(self)
            t.setSingleShot(True)
            t.setInterval(400)
            t.timeout.connect(self._save_user_libs_config)
            self._libs_save_timer = t
        t.start()

    def _apply_import_settings(self):
        if getattr(self, '_import_widgets', None):
            settings = {}
            for fmt, widgets in self._import_widgets.items():
                settings[fmt] = {
                    'scale':        widgets['scale'].value(),
                    'attribdelete': widgets['attribdelete'].isChecked(),
                    'material_sop': widgets['material_sop'].isChecked(),
                    'matchsize':    _MATCHSIZE_VAL.get(widgets['matchsize'].currentText(), 'none'),
                }
            self._import_settings = settings
        else:
            self._import_settings = dict(_DEFAULT_IMPORT_SETTINGS)
        self._matnet_placement = self._matnet_net_val.get(
            self._pref_matnet_network.currentText(), 'current'
        )
        self._import_into_active_geo = self._pref_active_geo.isChecked()
        self._bump_mode = self._bump_mode_val.get(
            self._pref_bump_mode.currentText(), 'normal_substitute'
        )
        self._default_material_type = self._material_type_val.get(
            self._pref_default_material_type.currentText(), 'openpbr'
        )
        self._prefer_mtlx_builder = self._pref_prefer_mtlx_builder.isChecked()
        self._uv_mode = self._uv_mode_val.get(
            self._pref_uv_mode.currentText(), 'uv'
        )
        self._mat_path_relative = self._pref_mat_path_relative.isChecked()
        self._use_absolute_paths = self._pref_use_absolute_paths.isChecked()
        if hasattr(self, '_pref_simple_import') and self._pref_simple_import is not None:
            self._simple_import = self._pref_simple_import.isChecked()
        if hasattr(self, '_pref_split_pieces') and self._pref_split_pieces is not None:
            self._split_pieces = self._pref_split_pieces.currentData() or 'sop'
        self._usd_import_mode = self._usd_mode_val.get(
            self._pref_usd_mode.currentText(), 'auto'
        )
        self._usd_compose_mode = self._usd_compose_val.get(
            self._pref_usd_compose.currentText(), 'reference'
        )
        self._combine_crowd_references = self._pref_combine_crowd_refs.isChecked()
        self._default_lod = self._default_lod_val.get(
            self._pref_default_lod.currentText(), 'lod0'
        )
        self._preview.set_default_lod(self._default_lod)
        self._proxy_reduce_pct = int(self._pref_proxy_reduce.value())
        self._prefer_cached_usd = self._pref_prefer_cached.isChecked()
        self._usd_cache_to_hip = self._pref_usd_cache_to_hip.isChecked()
        self._usd_renderer_suffix = self._pref_usd_renderer_suffix.isChecked()
        # Persisted for next panel open only — NOT re-pushed into self._preview here,
        # which would stomp the live sticky session value set by toggling on a card.
        self._default_create_instances = self._pref_default_create_instances.isChecked()
        if self._scatter_instances_available:
            self._default_instance_method = (
                self._pref_instance_method.currentData()
                or DEFAULT_INSTANCE_METHOD)
        self._instancing_sop_mode = (
            self._pref_instancing_sop_mode.currentData()
            or DEFAULT_SOP_MODE)
        self._ask_scatter_pieces = self._pref_ask_scatter_pieces.isChecked()
        self._auto_thumbnails = self._pref_auto_thumbnails.isChecked()
        new_show_counts = self._pref_show_nav_counts.isChecked()
        if new_show_counts != self._show_nav_counts:
            self._show_nav_counts = new_show_counts
            self._nav_tree.set_show_counts(new_show_counts)
            sel = self._nav_tree.selected_path()
            self._apply_expand_map()
            self._nav_tree.restore_selection(sel)
        self._show_asset_counter = self._pref_show_counter.isChecked()
        self._refresh_footer_visibility()
        new_prefer_16bit = self._pref_prefer_16bit.isChecked()
        rescan_for_16bit = new_prefer_16bit != self._prefer_16bit
        self._prefer_16bit = new_prefer_16bit
        new_numbered_default = {
            'Auto-detect': 'auto', 'Group as Sequences': 'frames',
            'Keep Files Separate': 'files',
        }.get(self._pref_numbered_files.currentText(), 'auto')
        rescan_for_numbered = new_numbered_default != self._numbered_files_default
        self._numbered_files_default = new_numbered_default
        self._tex_name_from_file = self._pref_tex_name_from_file.isChecked()
        self._viewport_drop_component = self._pref_viewport_drop_component.isChecked()
        from .renderers.base import set_tex_name_from_file
        set_tex_name_from_file(self._tex_name_from_file)
        self._preview_use_hdri = self._pref_preview_use_hdri.isChecked()
        self._preview_hdri_path = self._pref_preview_hdri_path.text().strip()
        self._preview_simple_sphere = self._pref_preview_simple_sphere.isChecked()
        self._update_format_columns_enabled()
        self._preview.set_usd_cache_to_hip(self._usd_cache_to_hip)
        self._preview.set_usd_renderer_suffix(self._usd_renderer_suffix)
        self._preview.set_prefer_mtlx_builder(self._prefer_mtlx_builder)
        self._grid.set_usd_cache_to_hip(self._usd_cache_to_hip)
        self._cleanup_after_bake = self._pref_cleanup_after_bake.isChecked()
        self._material_assign_attr = self._assign_attr_val.get(
            self._pref_assign_attr.currentText(), 'shop_materialpath'
        )
        if hasattr(self, '_pref_materials_dir') and self._pref_materials_dir is not None:
            raw_mat = self._pref_materials_dir.text().strip()
            var_mat = self._relativize_to_library_var(raw_mat)
            if var_mat != raw_mat:
                self._pref_materials_dir.setText(var_mat)
            self._materials_save_dir = var_mat
        if hasattr(self, '_pref_shader_networks_dir') and self._pref_shader_networks_dir is not None:
            raw_s = self._pref_shader_networks_dir.text().strip()
            var_s = self._relativize_to_library_var(raw_s)
            if var_s != raw_s:
                self._pref_shader_networks_dir.setText(var_s)
            self._shader_networks_save_dir = var_s
            if not getattr(self, '_materials_save_dir', ''):
                self._materials_save_dir = var_s
        if hasattr(self, '_pref_obj_networks_dir') and self._pref_obj_networks_dir is not None:
            raw_o = self._pref_obj_networks_dir.text().strip()
            var_o = self._relativize_to_library_var(raw_o)
            if var_o != raw_o:
                self._pref_obj_networks_dir.setText(var_o)
            self._obj_networks_save_dir = var_o
        if hasattr(self, '_pref_general_networks_dir') and self._pref_general_networks_dir is not None:
            raw_g = self._pref_general_networks_dir.text().strip()
            var_g = self._relativize_to_library_var(raw_g)
            if var_g != raw_g:
                self._pref_general_networks_dir.setText(var_g)
            self._general_networks_save_dir = var_g
        if hasattr(self, '_pref_material_presets_dir') and self._pref_material_presets_dir is not None:
            raw_pre = self._pref_material_presets_dir.text().strip()
            var_pre = self._relativize_to_library_var(raw_pre)
            if var_pre != raw_pre:
                self._pref_material_presets_dir.setText(var_pre)
            self._material_presets_save_dir = var_pre
        if hasattr(self, '_pref_ph_model_fmt') and self._pref_ph_model_fmt is not None:
            self._polyhaven_preferred_model_format = self._pref_ph_model_fmt.currentText() or 'USD'
        if hasattr(self, '_pref_ph_tex_res') and self._pref_ph_tex_res is not None:
            self._polyhaven_preferred_tex_res = self._pref_ph_tex_res.currentText() or '4K'
        if hasattr(self, '_pref_ph_map_checks') and self._pref_ph_map_checks:
            self._polyhaven_preferred_maps = [k for k, c in self._pref_ph_map_checks.items() if c.isChecked()]
        if hasattr(self, '_pref_sub_watch_dir') and self._pref_sub_watch_dir is not None:
            self._substance_watch_dir = self._pref_sub_watch_dir.text().strip()
        for _w_attr, _s_attr in (
            ('_pref_sub_models_dir', '_substance_models_dir'),
            ('_pref_sub_textures_dir', '_substance_textures_dir'),
            ('_pref_sub_hdris_dir', '_substance_hdris_dir'),
        ):
            _w = getattr(self, _w_attr, None)
            if _w is not None:
                _raw = _w.text().strip()
                _var = self._relativize_to_library_var(_raw) if _raw else ''
                if _var != _raw:
                    _w.setText(_var)
                setattr(self, _s_attr, _var)
        if hasattr(self, '_pref_sub_delete_archive') and self._pref_sub_delete_archive is not None:
            self._substance_delete_archive = bool(self._pref_sub_delete_archive.isChecked())
        ph_dlg = getattr(self, '_polyhaven_dialog', None)
        if ph_dlg is not None and hasattr(ph_dlg, 'apply_preferences'):
            ph_dlg.apply_preferences(
                model_fmt=self._polyhaven_preferred_model_format,
                tex_res=self._polyhaven_preferred_tex_res,
                preferred_maps=self._polyhaven_preferred_maps,
            )
        self._loader.configure(self._prefs_dict())
        self._preview.set_default_uv_mode(self._uv_mode)
        self._schedule_user_libs_save()
        # The 16-bit-vs-8-bit choice is resolved during scan grouping, so a
        # change only takes effect on a fresh rescan.
        if rescan_for_16bit:
            self._load_libraries(force=True)
        elif rescan_for_numbered:
            self._load_libraries(smart=True)

    def _install_pref_reset(self, widget, reset_fn):
        f = _PrefResetFilter(reset_fn, parent=widget)
        widget.installEventFilter(f)

    def _reset_prefs_to_defaults(self):
        import hou
        try:
            confirmed = hou.ui.displayMessage(
                'Reset all preferences to defaults?',
                buttons=('Reset', 'Cancel'),
                severity=hou.severityType.Warning,
                default_choice=1,
                close_choice=1,
            ) == 0
        except Exception:
            confirmed = False                       # can't confirm → never wipe silently
        if not confirmed:
            return
        pass  # Variables are configured per library.
        self._on_asset_root_changed('SOULASSETLIB_ASSETS')
        self._pref_matnet_network.setCurrentText('Current Network')
        self._pref_active_geo.setChecked(True)
        self._pref_default_create_instances.setChecked(False)
        self._pref_instance_method.setCurrentIndex(0)
        self._pref_instancing_sop_mode.setCurrentIndex(0)
        self._pref_ask_scatter_pieces.setChecked(False)
        self._pref_usd_mode.setCurrentText('Auto')
        self._pref_usd_compose.setCurrentText('Reference')
        self._pref_proxy_reduce.setValue(20)
        self._pref_prefer_cached.setChecked(True)
        self._pref_combine_crowd_refs.setChecked(True)
        self._pref_usd_cache_to_hip.setChecked(False)
        self._pref_usd_renderer_suffix.setChecked(True)
        self._pref_cleanup_after_bake.setChecked(True)
        self._pref_bump_mode.setCurrentText('Normal Map')
        self._pref_uv_mode.setCurrentText('UV')
        self._pref_assign_attr.setCurrentText('shop_materialpath')
        self._pref_mat_path_relative.setChecked(True)
        self._pref_default_material_type.setCurrentText('Open PBR Material')
        self._pref_prefer_mtlx_builder.setChecked(False)
        self._pref_use_absolute_paths.setChecked(False)
        if hasattr(self, '_pref_simple_import') and self._pref_simple_import is not None:
            self._pref_simple_import.setChecked(False)
        if hasattr(self, '_pref_split_pieces') and self._pref_split_pieces is not None:
            self._pref_split_pieces.setCurrentIndex(1)
        if hasattr(self, '_pref_obj_networks_dir') and self._pref_obj_networks_dir is not None:
            self._pref_obj_networks_dir.setText('')
        if hasattr(self, '_pref_shader_networks_dir') and self._pref_shader_networks_dir is not None:
            self._pref_shader_networks_dir.setText('')
        if hasattr(self, '_pref_general_networks_dir') and self._pref_general_networks_dir is not None:
            self._pref_general_networks_dir.setText('')
        if hasattr(self, '_pref_materials_dir') and self._pref_materials_dir is not None:
            self._pref_materials_dir.setText('')
        self._pref_auto_thumbnails.setChecked(True)
        self._pref_show_nav_counts.setChecked(True)
        self._pref_show_counter.setChecked(True)
        self._pref_prefer_16bit.setChecked(False)
        self._pref_numbered_files.setCurrentText('Auto-detect')
        self._pref_tex_name_from_file.setChecked(False)
        self._pref_viewport_drop_component.setChecked(True)
        self._pref_prefetch.setChecked(False)
        self._pref_preview_use_hdri.setChecked(False)
        self._pref_preview_hdri_path.setText('')
        self._pref_preview_simple_sphere.setChecked(False)
        if hasattr(self, '_pref_ph_model_fmt') and self._pref_ph_model_fmt is not None:
            self._pref_ph_model_fmt.setCurrentText('USD')
        if hasattr(self, '_pref_ph_tex_res') and self._pref_ph_tex_res is not None:
            self._pref_ph_tex_res.setCurrentText('4K')
        if hasattr(self, '_pref_ph_map_checks'):
            def_ph_maps = {'basecolor', 'normal', 'roughness', 'metalness',
                           'displacement', 'ao', 'arm', 'opacity', 'emissive'}
            for mk, chk in self._pref_ph_map_checks.items():
                chk.setChecked(mk in def_ph_maps)
        for _w_attr in ('_pref_sub_watch_dir', '_pref_sub_models_dir', '_pref_sub_textures_dir', '_pref_sub_hdris_dir'):
            _w = getattr(self, _w_attr, None)
            if _w is not None:
                _w.setText('')
        if hasattr(self, '_pref_sub_delete_archive') and self._pref_sub_delete_archive is not None:
            self._pref_sub_delete_archive.setChecked(False)
        for fmt in _GEO_FORMATS:
            defaults = _DEFAULT_IMPORT_SETTINGS.get(fmt, {})
            widgets = getattr(self, '_import_widgets', {}).get(fmt, {})
            for key, default_val in defaults.items():
                w = widgets.get(key)
                if w is None:
                    continue
                if isinstance(w, QCheckBox):
                    w.setChecked(bool(default_val))
                elif isinstance(w, _FitComboBox):
                    label = _MATCHSIZE_LBL.get(default_val, str(default_val))
                    w.setCurrentText(label)
                elif hasattr(w, 'setValue'):
                    w.setValue(default_val)
        self._import_settings = dict(_DEFAULT_IMPORT_SETTINGS)
        self._apply_import_settings()

    def _apply_prefs(self):
        cache = self._pref_cache.text().strip()
        self._thumbnail_cache_path = cache
        if cache:
            machine_config.set_option(_CACHE_ENV, cache)
        self._apply_import_settings()
        self._clean_preview_hdas()
        self._load_libraries()

    def _on_startup_combo_changed(self, text: str):
        # Index 0 is the labeled "None" sentinel (a blank item reads as broken).
        unset = self._startup_combo.currentIndex() <= 0
        self._startup_collection_path = ([] if unset else
                                         [p.strip() for p in text.split('>') if p.strip()])
        self._save_user_libs_config()

    def _refresh_startup_combo(self):
        """Repopulate the Startup Directory combo from configured top-level library names."""
        if not hasattr(self, '_startup_combo'):
            return
        items = ['None'] + [e['name'] for e in self._user_libs if e.get('name')]
        current = ' > '.join(self._startup_collection_path)
        self._startup_combo.blockSignals(True)
        self._startup_combo.clear()
        self._startup_combo.addItems(items)
        self._startup_combo.setCurrentText(current if current in items[1:] else 'None')
        self._startup_combo.blockSignals(False)

    # ------------------------------------------------------------------
    # Filtering
    # ------------------------------------------------------------------

    def _record_nav_history(self):
        if getattr(self, '_nav_hist_suppress', False):
            return
        sel = list(self._nav_tree.selected_path())
        bp = self._browse_path or ''
        if not sel and not bp:
            return
        snap = (sel, bp)
        hist = getattr(self, '_nav_history', [])
        idx = getattr(self, '_nav_hist_idx', -1)
        if 0 <= idx < len(hist) and hist[idx] == snap:
            return
        if idx >= 0:
            hist = hist[:idx + 1]
        hist.append(snap)
        if len(hist) > 50:
            hist = hist[-50:]
        self._nav_history = hist
        self._nav_hist_idx = len(hist) - 1

    def _apply_nav_snapshot(self, snap: tuple) -> bool:
        sel_path, browse_path = snap
        self._nav_hist_suppress = True
        try:
            if browse_path and os.path.isdir(browse_path):
                self._on_folder_navigate_requested(browse_path)
                return True
            if sel_path:
                self._nav_tree.restore_selection(sel_path)
                return True
        finally:
            self._nav_hist_suppress = False
        return False

    def navigate_back(self) -> bool:
        idx = getattr(self, '_nav_hist_idx', -1)
        hist = getattr(self, '_nav_history', [])
        if idx > 0 and idx < len(hist):
            self._nav_hist_idx = idx - 1
            return self._apply_nav_snapshot(hist[self._nav_hist_idx])
        return False

    def navigate_forward(self) -> bool:
        idx = getattr(self, '_nav_hist_idx', -1)
        hist = getattr(self, '_nav_history', [])
        if 0 <= idx < len(hist) - 1:
            self._nav_hist_idx = idx + 1
            return self._apply_nav_snapshot(hist[self._nav_hist_idx])
        return False

    def eventFilter(self, obj, event):
        if event.type() == QEvent.MouseButtonPress:
            btn = event.button()
            if btn == _BTN_BACK:
                if self.navigate_back():
                    return True
            elif btn == _BTN_FWD:
                if self.navigate_forward():
                    return True
        return super().eventFilter(obj, event)

    def _on_nav_filter(self, entries: List[AssetEntry]):
        self._pending_startup_path = None
        self._nav_entries = entries
        self._browse_path = ''  # nav-tree change wins over any browse override
        self._apply_filter()
        self._sync_collection_combo_to_tree()
        self._record_nav_history()

    def _on_folder_navigate_requested(self, abs_path: str):
        """Sync nav tree to *abs_path* if possible (user libs), otherwise
        fall back to a browse-path override (GSG/Quixel — those libs use
        asset-type aggregators in the nav tree, not a folder hierarchy)."""
        self._pending_startup_path = None
        if self._nav_tree.select_folder_path(abs_path):
            self._record_nav_history()
            return
        self._browse_path = abs_path

        # blockSignals so _on_nav_filter doesn't fire and clear _browse_path.
        provider = self._provider_for_path(abs_path)
        lib_root = getattr(provider, 'root', '') if provider else ''
        asset_type = self._dominant_asset_type_under(abs_path)
        if lib_root and asset_type:
            self._nav_tree.blockSignals(True)
            try:
                self._nav_tree.select_aggregator(lib_root, asset_type)
            finally:
                self._nav_tree.blockSignals(False)

        self._apply_filter()
        self._sync_collection_combo_to_tree()
        self._record_nav_history()

    def _clear_collection_field(self):
        f = getattr(self, '_collection_field', None)
        if f is None:
            return
        f.blockSignals(True)
        f.clear()
        f.blockSignals(False)
        if getattr(self, '_collection_completer', None) is not None:
            self._collection_completer.popup().hide()

    def _sync_collection_combo_to_tree(self):
        """Clear the collection search after nav-tree selection changes."""
        if getattr(self, '_collection_field', None) is not None:
            self._clear_collection_field()

    def _on_collection_text_edited(self):
        """Manually drive the completer popup (a combo-managed popup loses the
        field's keyboard focus in Houdini's embedded Qt)."""
        if getattr(self, '_collection_field', None) is None or getattr(self, '_collection_completer', None) is None:
            return
        cc = self._collection_completer
        text = self._collection_field.toPlainText()
        cc.setCompletionPrefix(text)
        if text.strip() and cc.completionCount():
            cc.popup().setMinimumWidth(self._collection_field.width())
            cc.complete()
        else:
            cc.popup().hide()

    def _show_all_collections(self):
        """Arrow click / Down key — pop the full collection list (empty prefix
        matches all), widened to content like the old combo popup."""
        if getattr(self, '_collection_field', None) is None or getattr(self, '_collection_completer', None) is None:
            return
        cc = self._collection_completer
        cc.setCompletionPrefix('')
        if cc.completionCount():
            popup = cc.popup()
            content_w = getattr(self, '_collection_popup_w', self._collection_field.width())
            popup.setMinimumWidth(max(self._collection_field.width(), content_w))
            self._collection_field.setFocus()
            cc.complete()

    def _on_collection_combo_return(self):
        """Enter without a highlighted popup row — jump to the top visible
        match (what the user sees first in the popup), else fuzzy-jump."""
        if getattr(self, '_collection_field', None) is None or getattr(self, '_collection_completer', None) is None:
            return
        cc = self._collection_completer
        text = self._collection_field.toPlainText()
        # Re-sync the prefix to the field — _show_all_collections (▾/Down) may
        # have left it at '' so completionCount/currentIndex reflect the FULL
        # list, jumping Enter to the global first row instead of the top match.
        cc.setCompletionPrefix(text)
        if text.strip() and cc.completionCount():
            cc.setCurrentRow(0)
            self._jump_to_collection(cc.currentIndex())
        else:
            self._jump_to_collection(text)

    def _jump_to_collection(self, value):
        if isinstance(value, QModelIndex):
            path = value.data(_COLLECTION_PATH_ROLE) or []
            query = str(value.data() or '').strip().lower()
        else:
            path = []
            query = str(value).strip().lower()
        if not query:
            return
        path = list(path) if path else self._collection_path_for_query(query)
        if not path:
            return
        self._clear_collection_field()
        self._nav_tree.restore_selection(path)
        self._focus_grid()

    def _collection_path_for_query(self, query: str) -> List[str]:
        exact = []
        prefix = []
        contains = []
        for row in range(self._collection_model.rowCount()):
            item = self._collection_model.item(row)
            if item is None:
                continue
            path = item.data(_COLLECTION_PATH_ROLE) or []
            if not path:
                continue
            leaf = str(path[-1]).lower()
            display = str(item.text()).lower()
            subtitle = str(item.data(_COLLECTION_SUBTITLE_ROLE) or '').lower()
            search_text = str(item.data(_COLLECTION_SEARCH_ROLE) or '').lower()
            breadcrumb = ' > '.join(path).lower()
            if query == leaf:
                exact.append(path)
            elif leaf.startswith(query):
                prefix.append(path)
            elif query in display or query in subtitle or query in search_text or query in breadcrumb:
                contains.append(path)
        matches = exact or prefix or contains
        return list(matches[0]) if matches else []

    def _focus_grid(self):
        target = getattr(self._grid, '_list', self._grid)
        with contextlib.suppress(Exception):
            target.setFocus()

    @staticmethod
    def _is_collection_search_record(record: dict) -> bool:
        path = record.get('path') or []
        if len(path) < 2:
            return False
        if record.get('asset_type') and not record.get('folder_path'):
            return False
        return True

    def _refresh_collection_combo(self):
        """Repopulate the toolbar jump picker from collection-level nav paths."""
        if getattr(self, '_collection_field', None) is None:
            return
        try:
            records = self._nav_tree.all_path_records()
        except Exception:
            records = []

        paths = [record.get('path') or [] for record in records
                 if self._is_collection_search_record(record)]
        present = {tuple(p) for p in paths}

        field = self._collection_field
        field.blockSignals(True)
        model = self._collection_model
        model_blocked = model.blockSignals(True)
        model.clear()

        items = []
        width_candidates = []
        for path_list in paths:
            t = tuple(path_list)
            # Indent by ancestors that are themselves rows — aggregator parents
            # (e.g. GSG's type nodes) are filtered out, so absolute path length
            # would float a child under an unrelated sibling.
            depth = sum(1 for k in range(1, len(t)) if t[:k] in present)
            primary = path_list[-1]
            subtitle = ' > '.join(path_list[:-1])
            it = QStandardItem(primary)
            it.setData(list(path_list), _COLLECTION_PATH_ROLE)
            it.setData(subtitle, _COLLECTION_SUBTITLE_ROLE)
            it.setData(' > '.join(path_list), _COLLECTION_SEARCH_ROLE)
            it.setData(depth, _COLLECTION_DEPTH_ROLE)
            items.append(it)
            width_candidates.append((max(len(primary), len(subtitle)) + depth * 3, depth, primary, subtitle))

        if items:
            model.invisibleRootItem().appendRows(items)
        model.blockSignals(model_blocked)
        if items:
            model.layoutChanged.emit()

        max_w = 0
        if width_candidates:
            font = self._collection_field.font()
            primary_font = QFont(font)
            secondary_font = _smaller_font(font)
            fm_primary = QFontMetrics(primary_font)
            fm_secondary = QFontMetrics(secondary_font)
            # Only measure the top 32 longest strings instead of shaping thousands of rows
            if len(width_candidates) > 32:
                width_candidates.sort(key=lambda c: c[0], reverse=True)
                width_candidates = width_candidates[:32]
            for _score, depth, prim_str, sec_str in width_candidates:
                indent = depth * theme.popup_indent_step
                w = indent + theme.gap_xl * 2
                prim_w = fm_primary.horizontalAdvance(prim_str)
                sec_w = fm_secondary.horizontalAdvance(sec_str) if sec_str else 0
                max_w = max(max_w, w + max(prim_w, sec_w))
        self._collection_popup_w = max_w + 20

        field.blockSignals(False)

    @staticmethod
    def _parse_search(raw: str):
        """Split a search string into (name_query, [tag, ...]).

        'concrete tag: road, urban' → ('concrete', ['road', 'urban'])
        'tag: gravel'               → ('', ['gravel'])
        'concrete'                  → ('concrete', [])
        """
        m = re.search(r'\btag:\s*(.*)', raw, re.IGNORECASE)
        if m:
            tag_str  = m.group(1)
            tags     = [t.strip().lower() for t in tag_str.split(',') if t.strip()]
            name_q   = raw[:m.start()].strip().lower()
        else:
            tags   = []
            name_q = raw.strip().lower()
        return name_q, tags

    def _release_session_preview_images(self, visible):
        keep = {id(entry) for entry in visible}
        keep.add(id(getattr(self._preview, '_current_entry', None)))
        for seq in (self._all_entries, self._all_entries_flat):
            for entry in seq:
                if getattr(entry, '_session_preview_image', None) is not None and id(entry) not in keep:
                    entry._session_preview_image = None
                    entry.preview_resolved = False

    def _apply_filter(self):
        self._folder_view_serial += 1
        self._folder_view_path = ''
        name_q, tag_queries = self._parse_search(self._search.toPlainText())
        tag_active = self._tags_active()

        sel_folder = self._browse_path or self._nav_tree.selected_folder_path()
        if not sel_folder and self._nav_entries:
            # GSG/Quixel asset-type aggregator (and sub-collection) nodes
            # don't carry _FOLDER_PATH_ROLE. Derive the deepest common parent
            # folder of the visible entries so Browse anchors at where the
            # user already is, not the lib root. Falls back to the lib root
            # when entries are spread across the whole library.
            first_lib = next((e.library for e in self._nav_entries if e.library is not None), None)
            lib_root = getattr(first_lib, 'root', '') if first_lib else ''
            sel_folder = self._common_parent_folder(self._nav_entries, lib_root) or lib_root
        project_active = bool(getattr(self, '_project_id', None))
        browse = (not project_active and self._browse_mode
                  and sel_folder and self._provider_for_path(sel_folder) is not None)

        _browse_tip_base = "Browse mode: show only this folder's contents (folders + assets at this level)"
        if self._browse_mode:
            if self._filters.is_active or self._favorites_under_here or name_q or tag_queries or tag_active:
                if self._favorites_under_here:
                    _scope = 'the current folder and subfolders'
                elif self._filter_all_libs:
                    _scope = 'all libraries'
                elif browse:
                    _scope = 'the current folder'
                else:
                    _scope = 'the current library'
                self._btn_browse.setToolTip(_browse_tip_base + '\n(active filter/search — showing matches across {})'.format(_scope))
            elif not browse:
                self._btn_browse.setToolTip(_browse_tip_base + '\n(no folder selected — navigate the tree to enter Browse)')
            else:
                self._btn_browse.setToolTip(_browse_tip_base)
        else:
            self._btn_browse.setToolTip(_browse_tip_base)

        # Filters/search refine the current view unless All Libraries is enabled.
        has_query = bool(name_q or tag_queries or tag_active or self._filters.is_active or self._favorites_under_here)
        if project_active:
            base = self._project_filter_base(self._active_entries)
        elif has_query:
            src = self._active_entries
            if self._favorites_under_here and sel_folder and self._provider_for_path(sel_folder) is not None:
                base = self._descendant_assets(sel_folder)
                if self._flat_mode:
                    base = self._build_flat_entries(base)
            elif self._filter_all_libs:
                base = src
            elif browse:
                base = self._descendant_assets(sel_folder)
                if self._flat_mode:
                    base = self._build_flat_entries(base)
            elif self._browse_path:
                base = self._descendant_assets(self._browse_path)
                if self._flat_mode:
                    base = self._build_flat_entries(base)
            elif self._nav_entries:
                base = self._nav_entries
                if self._flat_mode:
                    base = self._build_flat_entries(base)
            elif sel_folder and self._provider_for_path(sel_folder) is not None:
                base = []
            else:
                cur_lib = self._current_library(sel_folder)
                base = [e for e in src if e.library is cur_lib] if cur_lib is not None else src
        elif self._nav_entries:
            if browse:
                base = self._immediate_assets(sel_folder)
            elif self._browse_path:
                base = self._descendant_assets(self._browse_path)
            else:
                base = self._nav_entries
            if self._flat_mode:
                base = self._build_flat_entries(base)
        elif browse:
            # Empty user-lib folder: nav-tree node carries no entries but
            # _FOLDER_PATH_ROLE still resolves sel_folder. folder_tiles below
            # supplies the .. tile so the user can climb back out.
            base = []
        else:
            if not self._nav_tree.has_libraries():
                reason = 'first_run' if self._first_run else 'no_library'
            elif self._scan_cancelled:
                reason = 'scan_cancelled'
            elif self._browse_mode:
                reason = 'no_collection'
            else:
                reason = 'empty'
            self._release_session_preview_images([])
            self._grid.set_assets([], reason)
            return

        folder_tiles = []
        if (browse and not (name_q or tag_queries or tag_active)
                and not self._filters.is_active
                and not self._favorites_under_here):
            self._folder_view_path = sel_folder
            folder_tiles = self._immediate_subfolders(sel_folder)

        base = [e for e in base if e.asset_type != 'folder']
        base = folder_tiles + base
        base = self._tags_filter_entries(base)

        _has_query = name_q or tag_queries or tag_active or self._filters.is_active or self._favorites_under_here
        if self._favorites_under_here:
            base = [e for e in base if getattr(e, '_is_favorite', False)]
        if _has_query:
            base = [e for e in base
                    if self._entry_matches(e, name_q, tag_queries)]
        _empty_reason = 'filter' if _has_query else 'empty_collection'
        _cache_root = self._cache_root()
        _sync_stamping = _ondemand_cache_allowed() or self._any_cloud_backed  # hoisted — per-entry getenv would cost thousands of calls per pass
        for e in base:
            self._resolve_preview_for(e, _cache_root)
            if _sync_stamping:
                self._stamp_sync_state(e)
        self._release_session_preview_images(base)
        self._grid.set_assets(base, _empty_reason,
                              search_text=self._search.toPlainText() if name_q or tag_queries else '')

    def _entry_matches(self, e: AssetEntry, name_q: str, tag_queries) -> bool:
        f = self._filters
        if f.types and getattr(e, '_filter_type', e.asset_type) not in f.types:
            return False
        if f.renderers:
            rend = getattr(e, '_filter_renderer', '')
            # Strict: only entries explicitly tagged with a renderer match.
            # PBR materials (Quixel/GSG/user) are render-agnostic by design
            # — they belong under Type=Material, not Renderer=Redshift/etc.
            if rend not in f.renderers:
                return False
        if f.usd_only and not getattr(e, '_filter_is_usd', False):
            return False
        if f.formats and getattr(e, '_filter_format', '') not in f.formats:
            return False
        if f.fav_only and not getattr(e, '_is_favorite', False):
            return False
        tagset = getattr(e, '_filter_tags', frozenset())
        if f.tags and f.tags.isdisjoint(tagset):
            return False
        if name_q or tag_queries:
            sk = getattr(e, '_search_key', None)
            if sk is None:
                sk = f"{e.name}\0{e.folder_path or ''}\0{e.asset_type}\0{getattr(e, '_filter_format', '')}".lower()
                e._search_key = sk
            if name_q and name_q not in sk and not any(name_q in t for t in tagset):
                return False
            for tq in tag_queries:
                if not any(tq in t for t in tagset):
                    return False
        return True

    # ------------------------------------------------------------------
    # Thumbnail caching
    # ------------------------------------------------------------------

    def _start_cache(self):
        from .thumbnail_batch import LibraryThumbnailWorker
        cache_root = self._pref_cache.text().strip() or self._cache_root()
        if not cache_root:
            self._show_cache_status('No cache path set. Add one in Preferences.', state='warning')
            return
        if any((self._cache_worker, self._hdri_thumb_worker, self._texture_thumb_worker, self._geo_thumb_worker)):
            self._show_cache_status('Thumbnail work is already running.', state='warning')
            return
        entries, jobs = [], []
        for entry in self._all_entries:
            if entry.asset_type == 'folder':
                continue
            source, library, root = hdri_preview.thumb_source_for(entry)
            source, root = _remote_thumb_source(entry.library, source, root)
            jobs.append({'index':len(entries), 'name':entry.name, 'type':entry.asset_type,
                         'preview':entry.preview_path, 'source':source, 'library':library, 'root':root})
            entries.append(entry)
        if not jobs:
            self._show_cache_status('No assets to cache.', state='warning')
            return
        self._btn_cache.setEnabled(False)
        self._btn_clear_cache.setEnabled(False)
        self._show_cache_status('Generating / caching 0 / {}...'.format(len(jobs)), persistent=True, state='pending')
        self._cache_live_pending = []
        self._cache_worker = LibraryThumbnailWorker(jobs, cache_root, _THUMB_SIZE, parent=self)
        self._cache_worker.entries = entries
        self._cache_worker.item_cached.connect(self._on_cache_item_ready)
        self._cache_worker.progress.connect(self._on_cache_progress)
        self._cache_worker.finished.connect(self._on_cache_finished)
        self._cache_worker.start()

    def _on_cache_item_ready(self, index: int, image: str):
        worker = self._cache_worker
        if self.sender() is not worker or not image:
            return
        if 0 <= index < len(worker.entries):
            entry = worker.entries[index]
            entry.preview_path = image
            entry.preview_resolved = True
            entry._session_thumbnail_stale = None
            self._cache_live_pending.append(entry)
            if len(self._cache_live_pending) >= 16:
                batch = list(self._cache_live_pending)
                self._cache_live_pending.clear()
                self._grid.apply_cached_icons(batch)

    def _on_request_thumb_cache(self, entries):
        """Grid asked us to pre-scale previews for the entries it just showed
        (their full-res sources would block the UI if decoded on the main
        thread). Scale them on a background thread, filling tile icons in as
        they complete. Superseded when the user navigates to another view."""
        if self._workers_stopped:
            return
        cache_root = self._cache_root()
        if not cache_root or not entries:
            return
        if self._auto_cache_entries:
            visible = {id(entry) for entry in self._grid.displayed_entries()}
            pending = [entry for entry in self._auto_cache_entries[self._auto_cache_done:]
                       if id(entry) in visible]
            entries = list({id(entry): entry for entry in pending + entries}.values())
        if self._auto_cache_worker is not None:
            _safe_disconnect(self._auto_cache_worker.progress)
            _safe_disconnect(self._auto_cache_worker.finished)
            self._auto_cache_worker.cancel()
            self._orphan_worker(self._auto_cache_worker)
            self._auto_cache_worker = None
        # entries is already the grid's memoized not-yet-cached filter (asset_grid._request_uncached_thumbnail_cache) —
        # re-statting here was pure redundant I/O, since this is only ever reached with that pre-filtered, non-empty list.
        self._auto_cache_entries = entries
        self._auto_cache_done = 0
        jobs = [e.preview_path for e in entries]
        self._auto_cache_worker = ThumbnailCacheWorker(jobs, cache_root, _THUMB_SIZE, parent=self)
        self._auto_cache_worker.progress.connect(self._on_auto_cache_progress)
        self._auto_cache_worker.finished.connect(self._on_auto_cache_finished)
        self._auto_cache_worker.start()

    def _on_auto_cache_progress(self, current: int, total: int):
        # Ignore stale events from a superseded worker (Qt may still deliver
        # queued signals after disconnect/cancel).
        if self.sender() is not self._auto_cache_worker:
            return
        # Flush freshly-cached icons into the grid in chunks for progressive fill-in.
        if self._auto_cache_entries is None:
            return
        if current - self._auto_cache_done >= 16 or current >= total:
            chunk = self._auto_cache_entries[self._auto_cache_done:current]
            self._auto_cache_done = current
            if chunk:
                for entry in chunk:
                    entry._session_thumbnail_stale = None
                self._grid.apply_cached_icons(chunk)
                self._preview.refresh_thumbnail_if_current(chunk)

    def _on_auto_cache_finished(self):
        worker = self._auto_cache_worker
        if self.sender() is not worker:
            return
        if worker.error is None and self._auto_cache_entries is not None:
            chunk = self._auto_cache_entries[self._auto_cache_done:]
            if chunk:
                for entry in chunk:
                    entry._session_thumbnail_stale = None
                self._grid.apply_cached_icons(chunk)
                self._preview.refresh_thumbnail_if_current(chunk)
        self._auto_cache_worker = None
        self._auto_cache_entries = None
        self._auto_cache_done = 0
        if worker.error is not None:
            self._show_cache_status('Thumbnail caching failed. See Diagnostics for details.',
                                    persistent=True, state='error')
        worker.deleteLater()

    def _on_cache_progress(self, current: int, total: int):
        if self.sender() is not self._cache_worker:
            return
        self._cache_label.setText('Caching {} / {}...'.format(current, total))

    def _on_cache_finished(self):
        worker = self._cache_worker
        if self.sender() is not worker:
            return
        self._cache_worker = None
        self._btn_cache.setEnabled(True)
        self._btn_clear_cache.setEnabled(True)
        updated = []
        for index, image in getattr(worker, 'results', {}).items():
            entry = worker.entries[index]
            entry.preview_path = image
            entry._session_thumbnail_stale = None
            updated.append(entry)
        stats = getattr(worker, 'stats', {})
        render_entries = [worker.entries[i] for i in getattr(worker, 'render_indices', [])]
        details = getattr(worker, 'details', [])
        error, cancelled = worker.error, worker._cancelled
        cache_root = worker._cache_root
        worker.deleteLater()
        self._grid.set_cache_root(cache_root)
        self._preview.set_thumb_cache_root(cache_root)
        if updated:
            self._grid.apply_cached_icons(updated)
            self._preview.refresh_thumbnail_if_current(updated)
        if getattr(self, '_cache_live_pending', None):
            self._cache_live_pending.clear()
        message = '{} cached; {} failed; {} skipped; {} queued for 3D/material render.'.format(
            stats.get('cached', 0), stats.get('failed', 0), stats.get('skipped', 0), len(render_entries))
        if error:
            message += ' Error: ' + error
        if cancelled:
            message = 'Cancelled. ' + message
        self._show_cache_status(message, persistent=True, state='warning' if details or error or cancelled else 'success')
        self._cache_label.setToolTip('\n'.join(details[:40]))
        if render_entries and not cancelled and not getattr(self, '_workers_stopped', False):
            QTimer.singleShot(0, lambda entries=render_entries: self._on_thumbnail_generate_requested(entries, force=False))

    def _clear_cache(self):
        from .hdri_preview import clear_generated_previews, is_generated_preview

        if any((self._cache_worker, self._auto_cache_worker,
                self._geo_thumb_worker, self._hdri_thumb_worker,
                self._texture_thumb_worker)):
            self._show_cache_status(
                'Wait for thumbnail generation to finish.', state='warning')
            return
        cache_root = self._pref_cache.text().strip() or self._cache_root()
        if not cache_root or not os.path.isdir(cache_root):
            self._show_cache_status('Cache folder not found.', state='error')
            return
        self._cancel_session_display()
        generated_entries = [
            entry for entry in self._all_entries
            if is_generated_preview(entry.preview_path, cache_root)
        ]
        removed = 0
        failed = 0
        for fname in os.listdir(cache_root):
            if fname.lower().endswith(('.jpg', '.png')):
                try:
                    os.remove(os.path.join(cache_root, fname))
                    removed += 1
                except OSError:
                    failed += 1
        generated_removed, generated_failed = clear_generated_previews(cache_root)
        removed += generated_removed
        failed += generated_failed
        for entry in generated_entries:
            if not os.path.exists(entry.preview_path):
                # No stat/realpath here — the scan path may be a UNC vendor preview; _resolve_preview_for handles it lazily off the hot path.
                entry.preview_path = getattr(entry, '_scan_preview_path', None)
                entry.preview_is_remote = False
                entry.preview_resolved = False
        self._grid.set_cache_root(self._cache_root())
        self._preview.set_thumb_cache_root(self._cache_root())
        self._apply_filter()
        current = getattr(self._preview, '_current_entry', None)
        if current is not None and current in generated_entries:
            self._preview.set_entry(current)
        if failed:
            self._show_cache_status(
                'Cleared {} thumbnails; {} files could not be removed.'.format(
                    removed, failed), state='warning')
        else:
            self._show_cache_status(
                'Cleared {} cached thumbnails.'.format(removed), state='success')

    def _show_cache_status(self, msg: str, persistent: bool = False,
                           state: str = 'muted'):
        self._cache_label.setText(msg)
        self._cache_label.setStyleSheet(status_text_style(theme, state))
        self._cache_label.setVisible(True)
        if not persistent:
            # Parent the timer to the label so a hot-reload that destroys the label cancels it — H21's PySide6 6.5.3 lacks the (int, QObject, callable) singleShot overload.
            _hide = QTimer(self._cache_label)
            _hide.setSingleShot(True)
            _hide.timeout.connect(lambda: self._cache_label.setVisible(False))
            _hide.start(4000)

    # ------------------------------------------------------------------
    # Load into scene
    # ------------------------------------------------------------------

    def _refresh_sync_after_load(self, entries) -> None:
        restored = [entry for entry in entries if getattr(entry, '_session_display', False)
                    or entry.asset_type == 'model']
        for entry in entries:
            entry._session_display_token = None
            entry._session_display = False
            if entry.asset_type == 'model':
                entry.preview_resolved = False
        # Drained unconditionally — a missing serialized texture is worth
        # reporting even on machines with no cache opt-in.
        stayed = self._loader.pop_stayed_remote()
        # a load may have pulled files local (_ensure_cached) — restamp + repaint the dot
        if _ondemand_cache_allowed() or self._any_cloud_backed:
            for e in entries:
                if getattr(e, '_sync_checked', False):
                    e._sync_checked = False
                    self._stamp_sync_state(e)
                # Primary files that _ensure_cached could not pull (offline
                # remote, $F template gap) — the entry is still not synced.
                if (getattr(e, 'library', None) is not None
                        and self._lib_on_demand(e.library)
                        and getattr(e, '_cache_synced', True) is False):
                    stayed.append(e.name)
            self._grid.refresh_entries(entries)
            self._preview.refresh_sync_state()
        for entry in restored:
            entry._session_display = True
            self._queue_session_display(entry, self._cache_root())
        if stayed:
            shown = ', '.join(os.path.basename(p) for p in stayed[:3])
            if len(stayed) > 3:
                shown += ', +{} more'.format(len(stayed) - 3)
            self._show_cache_status(
                '{} file(s) stayed remote: {}'.format(len(stayed), shown),
                state='warning')

    def _entry_clear_candidates(self, e, lib, folder_counts) -> list:
        """Every locally present file belonging to this asset. get_asset_files is a
        per-LOAD selection (one file per channel at the selected resolution; re-scanning
        providers skip previews/vendor metadata) — clearing only that selection leaves
        the folder populated AND the empty re-enumeration then reads textureless-synced."""
        paths = []
        with contextlib.suppress(Exception):
            paths.extend((lib.get_asset_files(e) or {}).values())
        meta = e.metadata or {}
        for res_map in (meta.get('channels') or {}).values():
            paths.extend((res_map or {}).values())
        if meta.get('file'):
            paths.append(meta['file'])
        # Concrete frame/tile members of a collapsed entry — the $F/<UDIM> template
        # above expands for $F but a <UDIM> path resolves to nothing.
        paths.extend(p for p in (meta.get('members') or []) if p)
        for lod in (meta.get('lods') or []):
            if isinstance(lod, dict):
                paths.extend(pth for pth in (lod.get('fbx'), lod.get('normal')) if pth)
        if e.preview_path and not getattr(e, 'preview_is_remote', False):
            paths.append(e.preview_path)

        folder = os.path.normpath(e.folder_path or '')
        lib_root = os.path.normpath(lib.root)
        if folder and folder != lib_root and os.path.isdir(folder):
            nfolder = os.path.normcase(folder)
            prefix = nfolder + os.path.sep
            # walk the folder only when no other entry lives in (or under) it —
            # user-lib loose-texture folders are shared and must not be swept
            dedicated = (folder_counts.get(nfolder, 0) <= 1
                         and not any(f.startswith(prefix) for f in folder_counts))
            if dedicated:
                for dirpath, _dirnames, fnames in os.walk(folder):
                    paths.extend(os.path.join(dirpath, fn) for fn in fnames)

        out = []
        seen = set()
        for pth in paths:
            if not pth:
                continue
            pth = os.path.normpath(pth)
            matches = _frame_glob_matches(pth) if _has_frame_token(pth) else (
                [pth] if os.path.exists(pth) else [])
            for lp in matches:
                lp = os.path.normpath(lp)
                key = os.path.normcase(lp)
                if key not in seen:
                    seen.add(key)
                    out.append(lp)
        return out

    def _reachable_cache_entries(self, entries):
        """(targets, unreachable_names) for on-demand libs (NAS mirror or cloud)
        whose remote is reachable. Make-Available-Offline pulls all of these;
        Make-Online-only re-filters to NAS (cloud can't be evicted). Reachability
        is memoized per library for the batch."""
        targets, unreachable = [], []
        reach_by_lib = {}
        for e in entries:
            lib = getattr(e, 'library', None)
            if not self._lib_on_demand(lib):
                continue
            reachable = reach_by_lib.get(id(lib))
            if reachable is None:
                reachable = self._library_reachable(lib)
                reach_by_lib[id(lib)] = reachable
            if not reachable:
                unreachable.append(e.name)
                continue
            targets.append(e)
        return targets, unreachable

    def _on_cache_hydrate_requested(self, entries) -> None:
        """Right-click 'Make Available Offline': pull remote-backed assets local
        now — the inverse of _on_cache_clear_requested. Reuses the load-path
        hydration (ensure_local for cloud placeholders, _ensure_cached for NAS),
        minus the load. Skips libraries whose remote isn't reachable."""
        try:
            import hou
        except ImportError:
            return
        targets, unreachable = self._reachable_cache_entries(entries)
        if not targets:
            if unreachable:
                hou.ui.displayMessage(
                    "Can't make {n} asset(s) available offline — the remote / cloud "
                    "source isn't reachable.".format(n=len(unreachable)),
                    severity=hou.severityType.Warning, title='SoulAssetLib On-Demand Cache')
            else:
                self._show_cache_status('Nothing to pull — selection already local')
            return
        if not self._loader.ensure_local(targets):
            return   # user cancelled the cloud download
        for e in targets:
            self._loader._ensure_cached(e)
        self._refresh_sync_after_load(targets)
        # Report what's actually local now — _ensure_cached can fail silently if
        # the remote drops mid-batch, so don't claim success blindly.
        done = sum(1 for e in targets if _compute_entry_synced(e))
        if done == len(targets):
            msg = 'Made {} asset(s) available offline'.format(done)
        else:
            msg = 'Made {}/{} available offline — some files could not be pulled'.format(
                done, len(targets))
        if unreachable:
            msg += ' (skipped {} — remote unreachable)'.format(len(unreachable))
        self._show_cache_status(msg)

    def _on_library_cache_hydrate_requested(self, lib_name) -> None:
        entries = [e for e in (self._all_entries or [])
                   if getattr(getattr(e, 'library', None), 'name', '') == lib_name
                   and getattr(e, 'asset_type', None) != 'folder']
        if entries:
            self._on_cache_hydrate_requested(entries)

    def _on_evict_library_clicked(self) -> None:
        try:
            import hou
        except ImportError:
            return
        row = self._inspector_row
        if row < 0 or row >= len(self._user_libs):
            return
        name = self._user_libs[row].get('name', '')
        entries = [e for e in (self._all_entries or [])
                   if getattr(getattr(e, 'library', None), 'name', '') == name
                   and getattr(e, 'asset_type', None) != 'folder']
        if not entries:
            hou.ui.displayMessage(
                'No scanned assets for this library — reload it first, then make it online-only.',
                severity=hou.severityType.Warning, title='SoulAssetLib On-Demand Cache')
            return
        self._on_cache_clear_requested(entries)
        self._insp_cache_size_label.setText('Local files: —')   # stale after an evict

    def _verify_remote_copies(self, candidates):
        """Run _verify_remote_plan on a daemon thread behind a cancellable progress
        dialog. Returns the plan tuple, or None on cancel/failure. The thread is
        abandoned on cancel (a stat blocked in the kernel can't be joined) — it
        exits on its own at the next file."""
        import threading
        from .ui_helpers import progress_dialog
        try:
            from PySide6.QtCore import QEventLoop
        except ImportError:
            from PySide2.QtCore import QEventLoop
        plan = [(e, os.path.normpath(lib.root), lib._remote_root_expanded(), lib._swap_root, fs)
                for e, lib, fs in candidates]
        total = sum(len(fs) for _, _, fs in candidates)
        state = {'done': 0}
        thread = threading.Thread(target=_verify_remote_plan, args=(plan, state), daemon=True)
        dlg = progress_dialog('Verifying remote copies…', total, self)
        dlg.setAutoClose(False)
        dlg.setAutoReset(False)
        loop = QEventLoop()
        dlg.canceled.connect(lambda: (state.__setitem__('cancelled', True), loop.quit()))
        poll = QTimer(self)
        poll.setInterval(100)

        def _tick():
            dlg.setValue(state['done'])
            if not thread.is_alive():
                loop.quit()
        poll.timeout.connect(_tick)
        thread.start()
        poll.start()
        try:
            loop.exec() if _PYSIDE6 else loop.exec_()
        finally:
            poll.stop()
            # Read cancel BEFORE close(): QProgressDialog.close() also fires canceled()
            cancelled = bool(state.get('cancelled'))
            dlg.close()
        if cancelled or state.get('error') is not None:
            return None
        return state.get('result')

    def _on_cache_clear_requested(self, entries) -> None:
        """Right-click 'Make Online-only': delete the locally pulled copies of
        remote-backed assets. Only files VERIFIED to still exist on the remote are
        deleted — the local tree is the cache here, the remote is never touched."""
        try:
            import hou
        except ImportError:
            return

        candidates = []
        folder_counts = {}
        for x in (self._all_entries or []):
            nf = os.path.normcase(os.path.normpath(x.folder_path or ''))
            if nf:
                folder_counts[nf] = folder_counts.get(nf, 0) + 1
        targets, unreachable = self._reachable_cache_entries(entries)
        targets = [e for e in targets if e.library._cache_enabled()]   # cloud has no evict path
        for e in targets:
            lib = e.library
            local_files = self._entry_clear_candidates(e, lib, folder_counts)
            if local_files:
                candidates.append((e, lib, local_files))

        jobs = []
        kept_no_remote = 0
        kept_unmapped = 0
        bytes_total = 0
        if candidates:
            verified = self._verify_remote_copies(candidates)
            if verified is None:
                # cancelled or the verifier failed — deleting on a partial plan could remove the only copy
                self._show_cache_status('Clear interrupted — nothing deleted')
                return
            jobs, kept_no_remote, kept_unmapped, bytes_total = verified

        if not jobs:
            if unreachable:
                # The remote being down is the one case the user can act on and
                # most likely misreads as "the button did nothing" — surface it as
                # a dialog (the transient status label is easy to miss, and isn't
                # visible from the Browse grid where this is triggered).
                hou.ui.displayMessage(
                    "Can't make {n} asset(s) online-only — the remote isn't "
                    'reachable.'.format(n=len(unreachable)),
                    help='The local copies were kept: deleting them without a '
                         'verified remote copy would remove the only copy. '
                         'Reconnect the remote and try again.',
                    severity=hou.severityType.Warning,
                    title='SoulAssetLib On-Demand Cache')
            else:
                self._show_cache_status('Nothing to clear — no locally cached files found')
            return

        total = sum(len(fs) for _, fs in jobs)
        # Button says 'Delete Local Copies', not 'Clear' — eyes-on 2026-07-17:
        # 'Clear' reads as 'dismiss this dialog' and got clicked as a cancel.
        choice = hou.ui.displayMessage(
            'Delete {} locally cached file(s) ({}) for {} asset(s)?\n\n'
            'Only files verified to exist on the remote are removed — '
            'they re-download on the next load.'.format(
                total, fs_utils.format_size(bytes_total), len(jobs)),
            buttons=('Delete Local Copies', 'Cancel'), default_choice=1, close_choice=1,
            title='SoulAssetLib On-Demand Cache')
        if choice != 0:
            return

        cleared = 0
        failed = []
        for e, entry_files in jobs:
            for lp in entry_files:
                try:
                    os.remove(lp)
                    cleared += 1
                except OSError as exc:
                    failed.append('{}: {}'.format(lp, exc))
            # prune emptied dirs — a leftover empty asset folder would read as
            # textureless-synced instead of remote-only
            folder = os.path.normpath(e.folder_path or '')
            lib_root = os.path.normpath(e.library.root)
            try:
                rel = os.path.relpath(folder, lib_root)
            except ValueError:
                rel = '..'
            if (folder and rel != '.' and not rel.startswith('..')
                    and not os.path.isabs(rel) and os.path.isdir(folder)):
                for dirpath, _dirnames, _filenames in os.walk(folder, topdown=False):
                    try:
                        os.rmdir(dirpath)
                    except OSError:
                        pass

        for e, _files in jobs:
            # the local preview may be gone — force re-resolution (remote fallback)
            e.preview_resolved = False
        self._refresh_sync_after_load([e for e, _ in jobs])
        msg = 'Cleared {} file(s) — {} asset(s) now online-only'.format(cleared, len(jobs))
        state = 'success'
        extras = []
        if kept_no_remote:
            extras.append('{} kept (no remote copy)'.format(kept_no_remote))
        if kept_unmapped:
            extras.append('{} skipped (outside library root)'.format(kept_unmapped))
        if unreachable:
            extras.append('{} unreachable'.format(len(unreachable)))
        if failed:
            extras.append('{} failed'.format(len(failed)))
        if extras:
            msg += ' · ' + ', '.join(extras)
            state = 'warning'
        self._show_cache_status(msg, state=state)
        if failed:
            hou.ui.displayMessage(
                'Some cached files could not be deleted:\n' + '\n'.join(failed[:20]),
                severity=hou.severityType.Warning, title='SoulAssetLib On-Demand Cache')

    def _on_grid_load_requested(self, entry: AssetEntry):
        """Handle double-click load — respects multi-select."""
        if self._preview.material_only_checked():
            self._on_material_load_requested(entry)
        else:
            if self._preview.force_material_checked():
                entry.metadata['_force_material'] = True
            if self._preview.force_atlas_checked():
                entry.metadata['_force_atlas'] = True
            self._on_load_requested(entry)

    def _warn_renderer_unavailable(self, err):
        import hou
        hou.ui.displayMessage(
            '{0} is not loaded — the material was skipped.'.format(err.renderer_name),
            help='Geometry (if any) was still imported.\n\n'
                 'Load the {0} plugin for this Houdini version, or pick a '
                 'different renderer in the toolbar.'.format(err.renderer_name),
            severity=hou.severityType.Warning,
            title='SoulAssetLib',
        )

    def _on_load_requested(self, entry: AssetEntry):
        renderer = 'Karma'
        selected = self._grid.selected_entries()
        targets = selected if len(selected) > 1 else [entry]
        targets = [t for t in targets if not getattr(t, 'locked', False)]
        if not targets:                      # mixed selections still load what they can
            self._show_cap_blocked_message()
            return
        if len(targets) == 1 and getattr(targets[0], 'asset_type', None) == 'sbsar':
            self._on_sbsar_edit_requested(targets[0])
            return
        self._preview.stamp_sticky_defaults(targets)
        # Shift snapshot before ensure_local — hydration can block long past key release.
        replace_sel = self._shift_held()
        single_usd_node = self._preview.single_usd_node_checked()
        if not self._loader.ensure_local(targets):
            return
        use_abs = self._use_absolute_paths
        run = lambda: self._exec_load(targets, renderer, use_abs, replace_sel,
                                      single_usd_node)
        if self._queue_nas_pull(targets, run):
            return
        run()

    def _load_guarded(self, names, call) -> bool:
        """One entry (or one merged crowd) of a batch: a failure is a footer
        note and a logged traceback, never the end of the batch. Only the
        user's own Esc (hou.OperationInterrupted) ends it: returns False."""
        import hou
        label = ', '.join(names)
        try:
            call()
        except RendererUnavailableError as err:
            self._loader.note_renderer_unavailable(err)
        except hou.OperationInterrupted:
            self._loader._note('Load cancelled at {}'.format(label))
            return False
        except Exception as exc:
            reason = (str(exc).strip().splitlines() or [type(exc).__name__])[0]
            debug_log.log('batch_load_error', entry=label, error=reason)
            self._loader._note('{}: {} — {}'.format(label, _LOAD_FAILED, reason))
            if hasattr(hou, 'ui') and hasattr(hou.ui, 'displayMessage'):
                hou.ui.displayMessage(
                    f"Cannot load '{label}':\n\n{reason}",
                    severity=hou.severityType.Warning,
                    title="SoulAssetLib Warning"
                )
        return True

    def _queue_blend_listing_refresh(self, entries):
        blended = [e for e in entries if e.metadata.get('blend_source')]
        if not blended:
            return
        listed = {os.path.normcase(e.metadata.get('file', '')) for e in self._all_entries}
        sources = {e.metadata['blend_source'] for e in blended
                   if e.metadata.get('blend_source') and os.path.normcase(e.metadata.get('file', '')) not in listed}
        if not sources:
            return
        session_snapshot.invalidate_paths(_USER_LIBS_FILE, list(sources))
        def refresh():
            providers = {self._provider_for_path(source) for source in sources}
            for provider in providers:
                if provider is not None:
                    self._reload_library(provider, force=True)
        QTimer.singleShot(0, refresh)

    def _exec_load(self, targets, renderer, use_abs, replace_sel, single_usd_node=None):
        import hou
        if any(str(e.metadata.get('file', '')).lower().endswith('.blend') for e in targets):
            from soul_pipeline.blend_ui import prepare_entries
            targets = prepare_entries(targets)
        if not targets:
            return
        with hou.undos.group('SoulAssetLib: Batch Load'):
            self._loader.begin_batch(replace_selected=replace_sel,
                                     single_usd_node=single_usd_node)
            try:
                groups, solo = self._loader.instance_crowd_groups(targets)
                shared, solo = self._loader.sop_instance_group(solo)
                usd_group, solo = self._loader.usd_compose_group(solo)
                # shared setups first: the first takes the drop cursor slot,
                # per-entry loads fan out from wherever the batch's indexing is
                going = True
                for group in groups:
                    if not going:
                        break
                    going = self._load_guarded(
                        [e.name for e in group],
                        lambda group=group: self._loader.load_merged_crowd(
                            group, renderer, use_absolute=use_abs))
                if going and shared:
                    going = self._load_guarded(
                        [e.name for e in shared],
                        lambda: self._loader.load_shared_instances(
                            shared, renderer, use_absolute=use_abs))
                if going and usd_group:
                    going = self._load_guarded(
                        [e.name for e in usd_group],
                        lambda: self._loader.load_combined_usd(
                            usd_group, renderer, use_absolute=use_abs))
                for e in solo:
                    if not going:
                        break
                    going = self._load_guarded(
                        [e.name],
                        lambda e=e: self._loader.load(e, renderer, use_absolute=use_abs))
            finally:
                self._loader.end_batch()
                self._queue_blend_listing_refresh(targets)
        self._show_import_notes()
        err = self._loader.pop_renderer_unavailable()
        if err:
            self._warn_renderer_unavailable(err)
        self._preview.refresh_cache_state()
        self._refresh_sync_after_load(targets)

    def _on_material_load_requested(self, entry: AssetEntry):
        renderer = 'Karma'
        selected = self._grid.selected_entries()
        targets = selected if len(selected) > 1 else [entry]
        targets = [t for t in targets if not getattr(t, 'locked', False)]
        if not targets:
            self._show_cap_blocked_message()
            return
        # Shift snapshot before ensure_local — hydration can block long past key release.
        replace_sel = self._shift_held()
        if not self._loader.ensure_local(targets):
            return
        use_abs = self._use_absolute_paths
        run = lambda: self._exec_material_load(targets, renderer, use_abs,
                                               replace_sel)
        if self._queue_nas_pull(targets, run):
            return
        run()

    def _exec_material_load(self, targets, renderer, use_abs, replace_sel):
        import hou
        with hou.undos.group('SoulAssetLib: Batch Load'):
            self._loader.begin_batch(replace_selected=replace_sel)
            try:
                for e in targets:
                    if not self._load_guarded(
                            [e.name],
                            lambda e=e: self._loader.load_material_only(
                                e, renderer, use_absolute=use_abs)):
                        break
            finally:
                self._loader.end_batch()
        self._show_import_notes()
        err = self._loader.pop_renderer_unavailable()
        if err:
            self._warn_renderer_unavailable(err)
        self._refresh_sync_after_load(targets)

    def _on_ne_drop(self, entries: list):
        """Handle assets dragged from the browser and dropped on the Houdini
        network editor.  *entries* is the list of AssetEntry objects passed
        directly from the DropInterceptor — no lookup required.
        """
        if not entries:
            return
        try:
            drop_pos = self._grid.drop_interceptor.last_drop_screen_pos
        except Exception:
            drop_pos = None
        self._run_drop(entries, drop_pos)

    def _on_external_drop(self, paths, screen_pos):
        """soul_dragdrop consumer callback — classify external OS file paths into
        AssetEntry objects (honouring the 16-bit pref) and run the shared drop
        pipeline. Paths relativize per the global Force Absolute File Paths preference,
        same as internal browser drops."""
        from .external_drop import classify_external_files
        entries = classify_external_files(paths, prefer_16bit=self._prefer_16bit,
                                          default_lod=self._default_lod,
                                          numbered_mode=self._numbered_files_default)
        permitted = usd_catalog.cap_import_entries(entries, self._all_entries)
        if len(permitted) != len(entries):
            self._show_cap_blocked_message()
        entries = permitted
        if entries:
            self._run_drop(entries, screen_pos)

    def _on_unrecognized_drop(self, path, screen_pos, pane):
        """soul_dragdrop fallback for a single dropped file none of our classifiers
        recognize — offer a manual node-type choice instead of silently doing
        nothing (audit, 2026-08-27). Deferred a tick like _run_drop: a modal
        dialog fired inline would fight Qt for the event loop while it still
        holds the drag grab (see KNOWN_ISSUES.md's drop-pipeline-timing entry)."""
        QTimer.singleShot(0, lambda: self._show_unrecognized_drop_dialog(path, screen_pos, pane))

    def _show_unrecognized_drop_dialog(self, path, screen_pos, pane):
        import hou
        ext = os.path.splitext(path)[1] or '(no extension)'
        choice = hou.ui.displayMessage(
            '"{}" isn\'t a recognized asset type ({}).\nImport it as:'.format(
                os.path.basename(path), ext),
            buttons=('Geometry', 'Image / COP', 'HDA', 'Cancel'),
            default_choice=0, close_choice=3,
            title='Unrecognized File')
        if choice == 0:
            self._import_unrecognized_as_geometry(path, screen_pos)
        elif choice == 1:
            self._import_unrecognized_as_image(path, pane)
        elif choice == 2:
            self._import_unrecognized_as_hda(path, pane)

    def _import_unrecognized_as_geometry(self, path, screen_pos):
        """Routes through the normal external-drop pipeline as a plain model
        entry — the loader already has an unrecognized-extension fallback (a
        bare file SOP / Component Builder import) for exactly this case."""
        from .external_drop import _single_entry, _ExternalLibrary
        lib = _ExternalLibrary(prefer_16bit=self._prefer_16bit)
        entry = _single_entry(path, 'model', lib)
        self._run_drop([entry], screen_pos)

    def _import_unrecognized_as_image(self, path, pane):
        import hou
        net_pwd = pane.pwd() if pane is not None else None
        # Live-verified 2026-08-27: /img's own children are 'CopNet' category
        # (nested copnet containers); the File node's actual category, one level
        # inside a copnet, is 'Cop' (hou.copNodeTypeCategory()) — NOT 'Cop2'
        # (hou.cop2NodeTypeCategory() is a different, unrelated category).
        if net_pwd is None or net_pwd.childTypeCategory() != hou.copNodeTypeCategory():
            hou.ui.displayMessage(
                'Image / COP import needs a COP network — '
                'drop over a COP network editor instead.',
                severity=hou.severityType.Warning, title='Unrecognized File')
            return
        node = net_pwd.createNode(
            'file', _safe_node_name(os.path.splitext(os.path.basename(path))[0]))
        try:
            node.parm('filename').set(path)
        except AttributeError:
            node.destroy()
            hou.ui.displayMessage(
                "Could not set the COP2 file node's path parameter.",
                severity=hou.severityType.Error, title='Unrecognized File')
            return
        node.setDisplayFlag(True)   # COP2 nodes have no separate render flag
        from .asset_loader import _ensure_cop_default_aov
        _ensure_cop_default_aov(node)
        node.moveToGoodPosition()

    def _import_unrecognized_as_hda(self, path, pane):
        import hou
        net_pwd = pane.pwd() if pane is not None else hou.node('/obj')
        try:
            hou.hda.installFile(path)
        except hou.OperationFailed as err:
            hou.ui.displayMessage(
                'Could not install "{}" as a digital asset:\n{}'.format(
                    os.path.basename(path), err),
                severity=hou.severityType.Error, title='Unrecognized File')
            return
        defs = [d for d in hou.hda.definitionsInFile(path)
                if d.nodeTypeCategory() == net_pwd.childTypeCategory()]
        if not defs:
            hou.ui.displayMessage(
                '"{}" installed, but defines no node type for this network.'.format(
                    os.path.basename(path)),
                severity=hou.severityType.Warning, title='Unrecognized File')
            return
        node = net_pwd.createNode(defs[0].nodeTypeName())
        node.moveToGoodPosition()

    def _on_external_drops_pref_changed(self, *args):
        """Persist the external-drop toggle. The soul_dragdrop service reads the
        setting live, so this takes effect on the next drag with no re-register."""
        try:
            from soul_dragdrop.service import _save_enabled
            _save_enabled(self._pref_external_drops.isChecked())
        except Exception:
            pass

    @staticmethod
    def _shift_held():
        """Shift snapshot at the load gesture — arms replace-selected. Read
        immediately (loads defer a tick / behind the NAS pull queue)."""
        shift = (Qt.KeyboardModifier.ShiftModifier if _PYSIDE6 else Qt.ShiftModifier)
        # queryKeyboardModifiers: keyboardModifiers() is stale inside a drag loop
        return bool(QApplication.queryKeyboardModifiers() & shift)

    @staticmethod
    def _ctrl_held():
        """Ctrl snapshot at the drop gesture — flips viewport component vs whole-object targeting."""
        ctrl = (Qt.KeyboardModifier.ControlModifier if _PYSIDE6 else Qt.ControlModifier)
        # queryKeyboardModifiers: keyboardModifiers() is stale inside a drag loop
        return bool(QApplication.queryKeyboardModifiers() & ctrl)

    def _run_drop(self, entries: list, drop_pos, use_absolute=None):
        """Shared drop pipeline for internal browser drops and external
        (soul_dragdrop) file drops: position, batch, load, refresh."""
        if not entries:
            return
        renderer = 'Karma'
        if use_absolute is None:
            use_absolute = self._use_absolute_paths
        # Flags snapshot at the gesture; the load runs a tick later so the drop event can return and release Qt's drag cursor.
        flags = (self._preview.material_only_checked(),
                 self._preview.force_material_checked(),
                 self._preview.force_atlas_checked(),
                 self._shift_held(),
                 self._ctrl_held() == self._viewport_drop_component,
                 self._preview.single_usd_node_checked())
        QTimer.singleShot(0, lambda: self._run_drop_now(entries, drop_pos, renderer,
                                                        use_absolute, *flags))

    def _run_drop_now(self, entries, drop_pos, renderer, use_absolute,
                      mat_only, force_mat, force_atlas, replace_sel, whole_object,
                      single_usd_node=None):
        if not self._loader.ensure_local(entries):
            return
        run = lambda: self._exec_drop(entries, drop_pos, renderer, use_absolute,
                                      mat_only, force_mat, force_atlas, replace_sel,
                                      whole_object, single_usd_node)
        if self._queue_nas_pull(entries, run):
            return
        run()

    def _exec_drop(self, entries, drop_pos, renderer, use_absolute,
                   mat_only, force_mat, force_atlas, replace_sel, whole_object=False,
                   single_usd_node=None):
        import hou
        from soul_pipeline.blend_ui import prepare_entries
        entries = prepare_entries(entries)
        permitted = usd_catalog.cap_import_entries(entries, self._all_entries)
        if len(permitted) != len(entries):
            self._show_cap_blocked_message()
        if not permitted:
            return
        entries = permitted
        self._loader.set_drop_screen_pos(drop_pos, whole_object=whole_object,
                                         component_default=self._viewport_drop_component)
        self._loader.arm_usd_swap(entries)
        try:
            with hou.undos.group('SoulAssetLib: Batch Load'):
                self._loader.begin_batch(replace_selected=replace_sel,
                                         single_usd_node=single_usd_node)
                # stamp BEFORE grouping: the crowd predicate excludes
                # _force_atlas entries, so a force-atlas drop must not be
                # eaten by a crowd that groups before the stamp lands
                if not mat_only:
                    for e in entries:
                        if force_mat:
                            e.metadata['_force_material'] = True
                        if force_atlas:
                            e.metadata['_force_atlas'] = True
                groups, solo = ([], entries) if mat_only \
                    else self._loader.instance_crowd_groups(entries)
                shared, solo = ([], solo) if mat_only \
                    else self._loader.sop_instance_group(solo)
                usd_group, solo = ([], solo) if mat_only \
                    else self._loader.usd_compose_group(solo)
                # shared setups first so they land on the cursor; per-entry loads
                # (and any peeled members) fan out rightward
                going = True
                for group in groups:
                    if not going:
                        break
                    going = self._load_guarded(
                        [e.name for e in group],
                        lambda group=group: self._loader.load_merged_crowd(
                            group, renderer, use_absolute=use_absolute))
                if going and shared:
                    going = self._load_guarded(
                        [e.name for e in shared],
                        lambda: self._loader.load_shared_instances(
                            shared, renderer, use_absolute=use_absolute))
                if going and usd_group:
                    going = self._load_guarded(
                        [e.name for e in usd_group],
                        lambda: self._loader.load_combined_usd(
                            usd_group, renderer, use_absolute=use_absolute))
                load = self._loader.load_material_only if mat_only else self._loader.load
                for entry in solo:
                    if not going:
                        break
                    going = self._load_guarded(
                        [entry.name],
                        lambda entry=entry: load(entry, renderer, use_absolute=use_absolute))
        finally:
            self._loader.end_batch()
            self._loader.set_drop_screen_pos(None)
            self._queue_blend_listing_refresh(entries)
        self._show_import_notes()
        err = self._loader.pop_renderer_unavailable()
        if err:
            self._warn_renderer_unavailable(err)
        self._refresh_sync_after_load(entries)
        self._preview.refresh_cache_state()
        # Intentionally no library reload after a bake — see _on_load_requested.

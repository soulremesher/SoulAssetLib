from collections import OrderedDict
import contextlib
import json
import math
import os
import re
import shutil
import sys
import threading
import time

import hou

try:
    from PySide6.QtWidgets import (
        QWidget, QVBoxLayout, QListView, QListWidget, QListWidgetItem,
        QAbstractItemView, QMenu, QStyledItemDelegate, QStyle, QApplication, QLabel, QSizePolicy,
        QToolTip, QProgressBar, QPushButton,
        QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox,
    )
    from PySide6.QtCore import (
        Qt, Signal, QSize, QRect, QRectF, QTimer, QPoint, QPointF, QMimeData, QByteArray, QUrl, QEvent,
        QAbstractListModel, QModelIndex, QItemSelection, QItemSelectionModel, QObject, QRunnable, QThreadPool,
    )
    from PySide6.QtGui import (
        QIcon, QPixmap, QImage, QImageReader, QColor, QBrush, QPen, QFont, QFontMetrics,
        QGuiApplication, QDrag, QPainter, QPainterPath, QPolygonF, QMouseEvent, QPalette,
        QShortcut, QKeySequence,
    )
    _PYSIDE6 = True
except ImportError:
    from PySide2.QtWidgets import (
        QWidget, QVBoxLayout, QListView, QListWidget, QListWidgetItem,
        QAbstractItemView, QMenu, QStyledItemDelegate, QStyle, QApplication, QLabel, QSizePolicy,
        QToolTip, QProgressBar, QPushButton,
        QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox,
        QShortcut,
    )
    from PySide2.QtCore import (
        Qt, Signal, QSize, QRect, QRectF, QTimer, QPoint, QPointF, QMimeData, QByteArray, QUrl, QEvent,
        QAbstractListModel, QModelIndex, QItemSelection, QItemSelectionModel, QObject, QRunnable, QThreadPool,
    )
    from PySide2.QtGui import (
        QIcon, QPixmap, QImage, QImageReader, QColor, QBrush, QPen, QFont, QFontMetrics,
        QGuiApplication, QDrag, QPainter, QPainterPath, QPolygonF, QMouseEvent, QPalette,
        QKeySequence,
    )
    _PYSIDE6 = False

import os
from typing import List, Optional, Set
from .libraries.base import AssetEntry, is_writable_library, asset_delete_kind
from .thumbnail_cache import cache_path_for, cached_thumb_if_valid, is_cached
from .theme import theme, _native_chrome, active_theme_qss
from .ui_helpers import scaled_font
from soul_ui_theme import theme_qcolor
from . import fs_utils
from . import debug_log
from .fs_utils import move_to_trash
from .renderer_icons import renderer_pixmap_square, is_virtual, pixmap_from_virtual_path
from .geo_preview import renderer_logo_for

_RESOURCES_DIR    = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'resources')
_PLACEHOLDER_FILE = os.path.join(_RESOURCES_DIR, 'thumbs', 'NoThumb.png')

_EXTENDED    = QAbstractItemView.SelectionMode.ExtendedSelection if _PYSIDE6 else QAbstractItemView.ExtendedSelection
_ICON_MODE   = QListView.ViewMode.IconMode                       if _PYSIDE6 else QListView.IconMode
_LIST_MODE   = QListView.ViewMode.ListMode                       if _PYSIDE6 else QListView.ListMode
_ADJUST      = QListView.ResizeMode.Adjust                       if _PYSIDE6 else QListView.Adjust
_STATIC      = QListView.Movement.Static                         if _PYSIDE6 else QListView.Static
_BATCHED     = QListView.LayoutMode.Batched                      if _PYSIDE6 else QListView.Batched
_USER_ROLE   = Qt.ItemDataRole.UserRole                          if _PYSIDE6 else Qt.UserRole
_DARK_GRAY   = Qt.GlobalColor.darkGray                           if _PYSIDE6 else Qt.darkGray
_TRANSPARENT = Qt.GlobalColor.transparent                        if _PYSIDE6 else Qt.transparent
_KEEP_AR     = Qt.AspectRatioMode.KeepAspectRatio                if _PYSIDE6 else Qt.KeepAspectRatio
_SMOOTH      = Qt.TransformationMode.SmoothTransformation        if _PYSIDE6 else Qt.SmoothTransformation
_DECOR_ROLE  = Qt.ItemDataRole.DecorationRole                    if _PYSIDE6 else Qt.DecorationRole
_DISP_ROLE   = Qt.ItemDataRole.DisplayRole                       if _PYSIDE6 else Qt.DisplayRole
_ELIDE_R     = Qt.TextElideMode.ElideRight                       if _PYSIDE6 else Qt.ElideRight
_ALIGN_HC    = Qt.AlignmentFlag.AlignHCenter                     if _PYSIDE6 else Qt.AlignHCenter
_ALIGN_VC    = Qt.AlignmentFlag.AlignVCenter                     if _PYSIDE6 else Qt.AlignVCenter
_ALIGN_L     = Qt.AlignmentFlag.AlignLeft                        if _PYSIDE6 else Qt.AlignLeft
_ALIGN_R     = Qt.AlignmentFlag.AlignRight                       if _PYSIDE6 else Qt.AlignRight
_LEFT_BTN    = Qt.MouseButton.LeftButton                         if _PYSIDE6 else Qt.LeftButton
_COPY_ACTION = Qt.DropAction.CopyAction                          if _PYSIDE6 else Qt.CopyAction
_KEY_RETURN  = Qt.Key.Key_Return                                 if _PYSIDE6 else Qt.Key_Return
_KEY_ENTER   = Qt.Key.Key_Enter                                  if _PYSIDE6 else Qt.Key_Enter
_KEY_DELETE  = Qt.Key.Key_Delete                                 if _PYSIDE6 else Qt.Key_Delete
_KEY_BACKSPACE = Qt.Key.Key_Backspace                             if _PYSIDE6 else Qt.Key_Backspace
_EVT_KEY_PRESS = QEvent.Type.KeyPress                             if _PYSIDE6 else QEvent.KeyPress
_EVT_SHORTCUT_OVERRIDE = QEvent.Type.ShortcutOverride            if _PYSIDE6 else QEvent.ShortcutOverride
_TEXT_INPUT_TYPES = (QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox)
_NAV_KEYS = frozenset(getattr(Qt.Key if _PYSIDE6 else Qt, 'Key_' + n) for n in (
    'Up', 'Down', 'Left', 'Right', 'Home', 'End', 'PageUp', 'PageDown', 'Return', 'Enter', 'Backspace', 'Delete'))
_EVT_PRESS   = QEvent.Type.MouseButtonPress                      if _PYSIDE6 else QEvent.MouseButtonPress
_EVT_MOVE    = QEvent.Type.MouseMove                             if _PYSIDE6 else QEvent.MouseMove
_EVT_RELEASE = QEvent.Type.MouseButtonRelease                    if _PYSIDE6 else QEvent.MouseButtonRelease
_EVT_DBLCLICK = QEvent.Type.MouseButtonDblClick                  if _PYSIDE6 else QEvent.MouseButtonDblClick
_EVT_ENTER   = QEvent.Type.Enter                                 if _PYSIDE6 else QEvent.Enter
_EVT_LEAVE   = QEvent.Type.Leave                                 if _PYSIDE6 else QEvent.Leave
_EVT_TOOLTIP = QEvent.Type.ToolTip                               if _PYSIDE6 else QEvent.ToolTip
_BG_ROLE     = Qt.ItemDataRole.BackgroundRole                    if _PYSIDE6 else Qt.BackgroundRole
_NO_BRUSH    = Qt.BrushStyle.NoBrush                             if _PYSIDE6 else Qt.NoBrush
_NO_PEN      = Qt.PenStyle.NoPen                                 if _PYSIDE6 else Qt.NoPen
try:
    _INTERSECT_CLIP = Qt.ClipOperation.IntersectClip
except AttributeError:
    _INTERSECT_CLIP = Qt.IntersectClip
_FMT_ARGB32    = QImage.Format.Format_ARGB32                     if _PYSIDE6 else QImage.Format_ARGB32
_FMT_GRAY8     = QImage.Format.Format_Grayscale8                 if _PYSIDE6 else QImage.Format_Grayscale8
_COMP_DEST_IN  = (QPainter.CompositionMode.CompositionMode_DestinationIn if _PYSIDE6
                  else QPainter.CompositionMode_DestinationIn)

_gray_cache = {}
_placeholder_keys = set()
_icon_cache = {}   # (cache-thumb path, mtime) -> QIcon


@contextlib.contextmanager
def _usd_delete_progress(total, parent):
    if not hou.isUIAvailable():
        yield None
        return
    from .ui_helpers import progress_dialog
    label = 'Deleting USD cache…' if total <= 1 else 'Deleting USD caches…'
    dlg = progress_dialog(label, total, parent)
    dlg.setCancelButton(None)
    dlg.setAutoClose(False)
    dlg.setAutoReset(False)
    # the helper only auto-shows the busy bar; a determinate dialog is shown by setValue, so without this it stays hidden until the first cache is already gone
    dlg.show()
    try:
        QApplication.processEvents()
        yield dlg
    finally:
        dlg.close()
        dlg.deleteLater()


def _icon_cache_key(cached_path):
    """The (path, mtime) memo key _cached_icon keys on — factored out so callers can
    peek the memo (e.g. to skip pacing on a hit) without duplicating the stat."""
    try:
        return (cached_path, os.path.getmtime(cached_path))
    except OSError:
        return None


def _cached_icon(cached_path):
    """Decode a cache thumb once per (path, mtime) — reload re-decoded every visible tile on the main thread (732 ms / 573 tiles); the mtime key self-invalidates on regeneration."""
    key = _icon_cache_key(cached_path)
    if key is None:
        return None
    icon = _icon_cache.get(key)
    if icon is None:
        px = QPixmap(cached_path)
        if px.isNull():
            return None
        icon = QIcon(px)
        # ponytail: crude bound like _gray_cache — ~1 MB/entry at 512px; LRU if eviction churn ever shows
        if len(_icon_cache) > 1024:
            to_remove = list(_icon_cache.keys())[:256]
            for k in to_remove:
                _icon_cache.pop(k, None)
        _icon_cache[key] = icon
    return icon


def _register_placeholder(icon):
    """Remember a placeholder icon so _gray_pixmap never files its grayscale copy
    under a real preview path. Cards are seeded with the placeholder and only get
    their art in later batches, so caching it under the path would freeze a locked
    card on 'no thumbnail' for the session — the art has to stay readable."""
    _placeholder_keys.add(icon.cacheKey())
    return icon


def _gray_cache_drop(src_key):
    """Forget the grayscale copies for one preview path — call whenever the
    icon behind that path is replaced, or a locked card keeps painting the old
    art (a stale placeholder, in the NAS case) for the rest of the session."""
    if not src_key:
        return
    for k in [k for k in _gray_cache if k[0] == src_key]:
        del _gray_cache[k]


def _gray_cache_drop_many(src_keys):
    if not src_keys or not _gray_cache:
        return
    key_set = set(src_keys)
    for k in [k for k in _gray_cache if k[0] in key_set]:
        del _gray_cache[k]


def _quantize_thumb_edge(edge: int) -> int:
    """Bucket thumbnail decode edge (128 / 256 / 512) so zoom-slider drags reuse cached pixmaps."""
    e = max(32, int(edge))
    if e <= 128:
        return 128
    if e <= 256:
        return 256
    return 512


def _gray_pixmap(icon, size, src_key=None):
    """Luminance-preserving grayscale copy of an icon, alpha intact.

    Qt's own QIcon.Mode.Disabled also *lightens*, which on a dark theme made
    locked cards read brighter than usable ones (measured +39% luma) — the
    opposite of receding. Format_Grayscale8 keeps the original values.

    *src_key* must be something stable across grid repopulates (the entry's
    preview path). icon.cacheKey() is NOT: _load_icon mints a fresh QIcon on
    every populate, so keying on it meant the cache never hit once and simply
    grew to its cap on every folder change.

    The flip side of a stable key: it no longer self-invalidates when the icon
    behind a path changes. Placeholders are handled here (they fall back to their
    own stable cacheKey, so they never occupy a real path's slot); a rewritten
    file at the same path still needs _gray_cache_drop() from whoever re-icons it.
    """
    if icon.cacheKey() in _placeholder_keys:
        src_key = None
    key = (src_key or icon.cacheKey(), size.width(), size.height())
    pm = _gray_cache.get(key)
    if pm is None:
        src_pm = icon.pixmap(size)
        src = src_pm.toImage().convertToFormat(_FMT_ARGB32)
        gray = src.convertToFormat(_FMT_GRAY8).convertToFormat(_FMT_ARGB32)
        p = QPainter(gray)
        p.setCompositionMode(_COMP_DEST_IN)   # Grayscale8 drops alpha; mask it back on
        p.drawImage(0, 0, src)
        p.end()
        pm = QPixmap.fromImage(gray)
        pm.setDevicePixelRatio(src_pm.devicePixelRatio())   # survives the QImage round-trip
        # ponytail: flat cap, not LRU — locked icons only enter it as they're painted;
        # swap for an LRU if a huge locked library makes this churn.
        if len(_gray_cache) > 512:
            _gray_cache.clear()
        _gray_cache[key] = pm
    return pm

try:
    _STATE_SEL = QStyle.StateFlag.State_Selected
except AttributeError:
    _STATE_SEL = QStyle.State_Selected

_THUMB_SIZE     = 512   # load/cache resolution
_SLIDER_DEFAULT = theme.tile_size_default
_CARD_RADIUS    = theme.card_radius
# Band/chip spacing comes from theme tokens: card_pad / card_label_gap / chip_pad / chip_radius
_DRAG_ICON_SIZE = 96    # drag pixmap size
_HOVER_SCALE_MAX  = 0.04  # subtle 4% smooth scale applied uniformly across all card types
_ANIM_INTERVAL    = 16    # ms per frame (~60 fps)
_ANIM_IN_STEP     = 0.14  # progress units per frame on enter (~112 ms ease-out)
_ANIM_OUT_STEP    = 0.10  # progress units per frame on leave (~160 ms ease-out)
_SMOOTH_PIX       = QPainter.RenderHint.SmoothPixmapTransform if _PYSIDE6 else QPainter.SmoothPixmapTransform
_THUMB_BATCH_MAX  = 12
_THUMB_BATCH_MS   = 6.0
_THUMB_BATCH_MS_HITS = 20.0   # absolute per-tick ceiling covering memo-hit-only runs, which skip the MAX/MS budget above
_THUMB_BATCH_DELAY_MS = 16


def scan_estimate_suffix(dirs: int, est_total: int) -> str:
    """' of ~N' for a scan progress line, while the estimate is still ahead of
    the live count. est_total is a FOLDER estimate read from the previous scan's
    cache — it qualifies folders, never assets, and once the live count has
    passed it, it is stale garbage ("842 of ~9") to be dropped rather than shown.
    Shared by the grid overlay and the footer status line so the rule can't rot
    in one of them."""
    return ' of ~{:,}'.format(est_total) if est_total >= dirs >= 0 else ''
_FAV_STAR_SIZE_MIN = 12
_FAV_STAR_SIZE_MAX = 22
_SYNC_GLYPH_MIN = 13.0  # check/cloud glyph bounds (px) — circle derives as midpoint to the badge row height
_SYNC_GLYPH_MAX = 17.0
_SYNC_GLYPH_PCT = 0.11  # of tile size
_FAV_STAR_INSET_MIN = 6
_FAV_STAR_INSET_MAX = 12

_TYPE_LABELS = {
    'material':  'MAT',
    'pbr':       'PBR',
    'model':     'GEO',
    'plant':     'PLANT',
    'hdri':      'HDRI',
    'texture':   'TEX',
    'atlas':     'TEX',
    'node_tree': 'NODE',
    'palette':   'PAL',
    'sbsar':     'SBSAR',
}
_GEO_EXT_LABELS: dict = {
    '.fbx': 'FBX', '.obj': 'OBJ', '.abc': 'ABC',
    '.gltf': 'GLTF', '.glb': 'GLTF',
    '.usd': 'USD', '.usda': 'USD', '.usdc': 'USD', '.usdz': 'USD',
    '.bgeo': 'BGEO', '.vdb': 'VDB', '.rs': 'RS',
}
_IMG_EXT_LABELS: dict = {
    '.exr': 'EXR', '.hdr': 'HDR', '.hdri': 'HDRI',
    '.jpg': 'JPG', '.jpeg': 'JPG', '.png': 'PNG',
    '.tif': 'TIF', '.tiff': 'TIFF', '.tx': 'TX', '.tga': 'TGA',
}


def _favorite_star_rect(icon_rect):
    thumb_size = icon_rect.width()
    size = max(_FAV_STAR_SIZE_MIN, min(_FAV_STAR_SIZE_MAX, int(thumb_size * 0.11)))
    inset = max(_FAV_STAR_INSET_MIN, min(_FAV_STAR_INSET_MAX, int(thumb_size * 0.055)))
    return QRectF(
        icon_rect.right() - inset - size,
        icon_rect.top() + inset,
        size,
        size,
    )


def _favorite_star_points(star_rect):
    cx = star_rect.center().x()
    cy = star_rect.center().y()
    R = star_rect.width() / 2.0
    r = R * 0.4
    points = []
    for i in range(10):
        angle = math.pi / 2 - i * math.pi / 5
        radius = R if i % 2 == 0 else r
        points.append(QPointF(cx + radius * math.cos(angle),
                              cy - radius * math.sin(angle)))
    return points


def _favorite_star_hit_rect(icon_rect):
    pad = theme.gap_sm
    return _favorite_star_rect(icon_rect).adjusted(-pad, -pad, pad, pad)


# mirrors asset_loader's _is_template / main_panel's _has_frame_token — negative
# lookahead so $FAB_LIBRARY_ROOT-style env paths aren't mistaken for a sequence
_SEQ_TOKEN_RE = re.compile(r'\$F(?![A-Za-z_])')


def _sync_dot_circle(item_rect, fm, thumb_size):
    """Sync-dot circle rect + glyph size for a card rect — the single geometry
    source shared by ThumbnailDelegate.paint and the viewport tooltip hit-test."""
    badge_h = fm.height() + 2
    badge_y = (item_rect.top() + thumb_size + theme.card_pad
               + fm.height() + theme.card_label_gap)
    dot = max(_SYNC_GLYPH_MIN, min(_SYNC_GLYPH_MAX, thumb_size * _SYNC_GLYPH_PCT))
    size = (float(badge_h) + dot) / 2.0
    return QRectF(item_rect.right() - theme.card_pad - size,
                  badge_y + (badge_h - size) / 2.0, size, size), dot


def _cache_stuck_reason(reachable, files, asset_type):
    """WHY an online-only asset isn't (or can't read as) locally cached — pure and
    hou-free so it's headless-testable. Grounded in _compute_entry_synced mechanics:
    <UDIM> templates never pass the exists check; $F globs any local frame."""
    if not reachable:
        return 'Remote source unreachable — reconnect to load or pull.'
    files = [p for p in (files or []) if p]
    if any('<UDIM>' in p for p in files):
        return ("Online-only — UDIM tile sets can't be confirmed cached; "
                'tiles download on load.')
    if any(_SEQ_TOKEN_RE.search(p) for p in files):
        return 'Online-only — image-sequence frames download on load.'
    if asset_type == 'node_tree' or any(
            os.path.splitext(p)[1].lower().startswith('.usd') for p in files):
        return ('Online-only — main files download on load; '
                'internally referenced files stay remote.')
    return 'Online-only — files download on first load.'


def _entry_stuck_tooltip(entry):
    reachable = getattr(entry, '_library_reachable', True)
    files = []
    try:
        lib = getattr(entry, 'library', None)
        if lib is not None:
            files = list((lib.get_asset_files(entry) or {}).values())
    except Exception:
        pass
    mf = (getattr(entry, 'metadata', None) or {}).get('file', '')
    if mf:
        files.append(mf)
    return _cache_stuck_reason(reachable, files, getattr(entry, 'asset_type', ''))


def _geo_label(entry) -> str:
    path = entry.metadata.get('file', '') or _resolve_drag_path(entry)
    lower = path.lower()
    if lower.endswith('.bgeo.sc'):
        return 'BGEO'
    return _GEO_EXT_LABELS.get(os.path.splitext(lower)[1], 'GEO')


def _badge_label(entry) -> str:
    """Type badge text. Single-file image/geo entries show their extension
    (EXR/HDR/PNG/FBX/…) rather than a generic category, so an .exr reads as
    EXR instead of HDRI; grouped materials and the rest fall back to category.
    A rigged .fbx overrides its extension label: ANIM when skin binding +
    animation are both detected, RIG when only the skin binding is (no
    baked animation) — see libraries.user._fbx_rig_markers."""
    meta = entry.metadata or {}
    t = entry.asset_type
    if meta.get('is_udim'):
        return 'UDIM'
    if meta.get('rigged'):
        return 'ANIM'
    if meta.get('rig_only'):
        return 'RIG'
    if meta.get('is_sequence'):
        geo = _geo_label(entry) if t == 'model' else ''
        return geo if geo == 'VDB' else 'SEQ'   # a VDB sequence badges VDB; its frames show in the inspector
    if t == 'model':
        return _geo_label(entry)
    if t in ('hdri', 'texture', 'atlas'):
        ext = os.path.splitext(entry.metadata.get('file', '').lower())[1]
        if ext in _IMG_EXT_LABELS:
            return _IMG_EXT_LABELS[ext]
    if t == 'node_tree':
        node_meta = meta.get('node_tree_meta') or {}
        if node_meta.get('rig_type') == 'light':
            return 'LIGHTS'
        renderer = node_meta.get('renderer', '')
        if renderer:
            return renderer.upper()
    return _TYPE_LABELS.get(t, '')

def _make_badge_bg() -> 'QBrush':
    c = QColor(theme.badge_outline)
    c.setAlpha(theme.badge_bg_alpha)
    return QBrush(c)


_BADGE_BG       = _make_badge_bg()
_BADGE_FG       = QColor(theme.text_on_dark)
_SYNC_DOT       = QColor(theme.sync_synced_bg)
_SYNC_REMOTE    = QColor(theme.sync_remote_bg)
_SYNC_OFFLINE   = QColor(theme.sync_offline_bg)
_SYNC_GLYPH     = QColor(theme.sync_glyph)
_SYNC_DOT_RING  = QColor(theme.badge_outline)
_WELL_SLOT      = None   # resolved in _refresh_theme, which runs before the first paint


def _refresh_theme():
    """Re-derive module-level cached colours after a theme switch."""
    global _BADGE_BG, _BADGE_FG, _SYNC_DOT, _SYNC_DOT_RING, _SYNC_REMOTE, _SYNC_OFFLINE, _SYNC_GLYPH
    global _WELL_SLOT
    _BADGE_BG = _make_badge_bg()
    _BADGE_FG = QColor(theme.text_on_dark)
    _SYNC_DOT = QColor(theme.sync_synced_bg)
    _SYNC_REMOTE = QColor(theme.sync_remote_bg)
    _SYNC_OFFLINE = QColor(theme.sync_offline_bg)
    _SYNC_GLYPH = QColor(theme.sync_glyph)
    _SYNC_DOT_RING = QColor(theme.badge_outline)
    _WELL_SLOT = _resolve_well_slot()


def _resolve_drag_path(entry: AssetEntry) -> str:
    """Return the single most useful file path to carry in a drag operation.

    - texture / hdri / model: the direct file path
    - plant / vars model:     first variant's FBX at the selected LOD (else lowest)
    - material:               basecolor image path (first resolution), else folder path
    - everything else:        'file' metadata key, then folder_path
    """
    t = entry.asset_type
    if t in ('texture', 'hdri', 'model') and not entry.metadata.get('vars'):
        return entry.metadata.get('file', '')
    if entry.uses_plant_geo():
        sel = entry.metadata.get('selected_lod')
        for var in entry.metadata.get('vars', []):
            lod_map = {l['lod']: l['fbx'] for l in var.get('lods', []) if l.get('fbx')}
            if lod_map:
                return lod_map.get(sel) or lod_map[min(lod_map)]
        return ''
    if t in ('material', 'pbr'):
        channels = entry.metadata.get('channels', {})
        bc = channels.get('basecolor', {})
        if bc:
            return next(iter(bc.values()), '')
        return entry.folder_path
    return entry.metadata.get('file', entry.folder_path or '')


class LRUPixmapCache:
    """Size-bounded in-memory LRU cache keyed by ``(preview_path, target_edge_px)``."""

    def __init__(self, maxsize: int = 1500):
        self._maxsize = max(16, int(maxsize))
        self._data: OrderedDict = OrderedDict()

    def get(self, key):
        val = self._data.get(key)
        if val is not None:
            self._data.move_to_end(key)
        return val

    def put(self, key, value):
        if key in self._data:
            self._data.move_to_end(key)
            self._data[key] = value
            return
        self._data[key] = value
        while len(self._data) > self._maxsize:
            self._data.popitem(last=False)

    def invalidate_path(self, preview_path: str):
        if not preview_path:
            return
        for k in [k for k in self._data if k[0] == preview_path]:
            self._data.pop(k, None)

    def invalidate_paths(self, path_set):
        if not path_set or not self._data:
            return
        for k in [k for k in self._data if k[0] in path_set]:
            self._data.pop(k, None)

    def clear(self):
        self._data.clear()

    def __len__(self):
        return len(self._data)


class _ThumbDecodeTask(QRunnable):
    """Worker runnable that drains a LIFO stack of thumbnail decode jobs off the GUI thread."""

    def __init__(self, loader: 'ThumbnailLoader'):
        super().__init__()
        self.setAutoDelete(True)
        self._loader = loader

    def run(self):
        self._loader._worker_loop()


class ThumbnailLoader(QObject):
    """Viewport-prioritized LIFO async thumbnail decoder backed by QThreadPool.

    Decodes and scales images to exact target dimensions as ``QImage`` off the
    main thread, then coalesces ready thumbnails on a 16 ms main-thread timer.
    """

    batch_ready = Signal(list)  # list of (generation, row, key, QImage)
    _arm_flush_signal = Signal()

    def __init__(self, parent=None, max_workers: int = 8):
        super().__init__(parent)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(max(1, min(max_workers, (os.cpu_count() or 4))))
        self._lock = threading.Lock()
        self._stack: list = []          # LIFO stack of pending jobs
        self._in_flight: set = set()    # (generation, preview_path, edge)
        self._ready: list = []
        self._active_workers: int = 0
        self._generation: int = 0
        self._flush_scheduled: bool = False
        self._flush_timer = QTimer(self)
        self._flush_timer.setSingleShot(True)
        self._flush_timer.setInterval(16)
        self._flush_timer.timeout.connect(self._flush)
        _queued = Qt.ConnectionType.QueuedConnection if _PYSIDE6 else Qt.QueuedConnection
        self._arm_flush_signal.connect(self._arm_flush_timer, _queued)

    def set_generation(self, generation: int):
        with self._lock:
            self._generation = generation
            self._stack.clear()
            self._in_flight.clear()
            self._ready.clear()
            self._flush_scheduled = False

    def invalidate(self, paths):
        path_set = {p for p in paths if p}
        if not path_set:
            return
        with self._lock:
            self._in_flight = {k for k in self._in_flight if k[1] not in path_set}
            self._stack = [j for j in self._stack if j[2] not in path_set]
            self._ready = [r for r in self._ready if r[2][0] not in path_set]

    def request(self, generation: int, row: int, preview_path: str, cache_root: str,
                target_edge: int, is_remote: bool = False, is_deferred: bool = False):
        if not preview_path:
            return
        req_key = (generation, preview_path, target_edge)
        with self._lock:
            if generation != self._generation or req_key in self._in_flight:
                return
            self._in_flight.add(req_key)
            self._stack.append((generation, row, preview_path, cache_root, target_edge, is_remote, is_deferred))
            need_worker = self._active_workers < self._pool.maxThreadCount()
            if need_worker:
                self._active_workers += 1
        if need_worker:
            self._pool.start(_ThumbDecodeTask(self))

    def _worker_loop(self):
        try:
            while True:
                with self._lock:
                    if not self._stack:
                        self._active_workers = max(0, self._active_workers - 1)
                        return
                    job = self._stack.pop()
                    cur_gen = self._generation
                generation, row, pp, cache_root, edge, is_remote, is_deferred = job
                if generation != cur_gen:
                    with self._lock:
                        self._in_flight.discard((generation, pp, edge))
                    continue
                try:
                    img = self._decode_off_thread(pp, cache_root, edge, is_remote, is_deferred)
                finally:
                    with self._lock:
                        self._in_flight.discard((generation, pp, edge))
                if img is None or img.isNull():
                    continue
                with self._lock:
                    if generation != self._generation:
                        continue
                    self._ready.append((generation, row, (pp, edge), img))
                    schedule = not self._flush_scheduled
                    if schedule:
                        self._flush_scheduled = True
                if schedule:
                    # Marshal via Qt queued signal so QTimer runs on the GUI thread, never a QThreadPool thread.
                    self._arm_flush_signal.emit()
        except Exception:
            with self._lock:
                self._active_workers = max(0, self._active_workers - 1)

    def _arm_flush_timer(self):
        if not self._flush_timer.isActive():
            self._flush_timer.start()

    def _flush(self):
        with self._lock:
            self._flush_scheduled = False
            batch = list(self._ready)
            self._ready.clear()
        if batch:
            self.batch_ready.emit(batch)

    @staticmethod
    def _decode_off_thread(pp: str, cache_root: str, edge: int, is_remote: bool, is_deferred: bool):
        src_path = ''
        if cache_root:
            if is_remote or is_deferred:
                src_path = cached_thumb_if_valid(pp, cache_root) or ''
            elif is_cached(pp, cache_root):
                src_path = cache_path_for(pp, cache_root)
            elif os.path.isfile(pp):
                src_path = pp
        elif not is_remote and not is_deferred and os.path.isfile(pp):
            src_path = pp
        if not src_path:
            return None
        try:
            if os.path.getsize(src_path) <= 128:
                return None
        except OSError:
            return None
        reader = QImageReader(src_path)
        orig = reader.size()
        if orig.isValid() and (orig.width() > edge * 2 or orig.height() > edge * 2):
            reader.setScaledSize(orig.scaled(edge * 2, edge * 2, _KEEP_AR))
        img = reader.read()
        if img.isNull() or (img.width() <= 2 and img.height() <= 2):
            img = QImage(src_path)
        if img.isNull() or (img.width() <= 2 and img.height() <= 2):
            return None
        if img.width() != edge or img.height() != edge:
            img = img.scaled(edge, edge, _KEEP_AR, _SMOOTH)
        if img.hasAlphaChannel():
            from .image_convert import _composite_alpha_qimage
            img = _composite_alpha_qimage(img)
        return img


class _ModelItemProxy:
    """Lightweight QListWidgetItem-compatible proxy for a row in AssetGridModel."""

    __slots__ = ('_view', '_row', '_entry')

    def __init__(self, view, row: int, entry=None):
        self._view = view
        self._row = row
        self._entry = entry

    def data(self, role: int):
        model = self._view.model()
        if model is None or self._row < 0 or self._row >= model.rowCount():
            return self._entry if role == _USER_ROLE else None
        return model.data(model.index(self._row, 0), role)

    def setData(self, role: int, value):
        model = self._view.model()
        if model is not None and 0 <= self._row < model.rowCount():
            model.setData(model.index(self._row, 0), value, role)

    def setIcon(self, icon: QIcon):
        model = self._view.model()
        if model is not None and 0 <= self._row < model.rowCount() and self._entry is not None:
            pp = getattr(self._entry, 'preview_path', '') or ''
            if pp:
                model.put_icon(pp, icon)
            idx = model.index(self._row, 0)
            model.dataChanged.emit(idx, idx, [_DECOR_ROLE])

    def setSelected(self, selected: bool):
        sm = self._view.selectionModel()
        model = self._view.model()
        if sm is not None and model is not None and 0 <= self._row < model.rowCount():
            flag = (QItemSelectionModel.SelectionFlag.Select if selected else QItemSelectionModel.SelectionFlag.Deselect) if _PYSIDE6 else (
                QItemSelectionModel.Select if selected else QItemSelectionModel.Deselect)
            sm.select(model.index(self._row, 0), flag)

    def setBackground(self, brush):
        pass

    def __eq__(self, other):
        if isinstance(other, _ModelItemProxy):
            return self._view is other._view and self._row == other._row
        return False


class AssetGridModel(QAbstractListModel):
    """Virtualised MVC model for AssetGridWidget.

    ``data()`` and ``paint()`` perform zero filesystem I/O: cache misses
    return a placeholder immediately and enqueue async decoding on
    ``ThumbnailLoader``.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._entries: List[AssetEntry] = []
        self._row_by_id: dict = {}
        self._thumb_cache = LRUPixmapCache(maxsize=1500)
        self._placeholder: Optional[QIcon] = None
        self._folder_icon: Optional[QIcon] = None
        self._cache_root: Optional[str] = None
        self._thumb_edge: int = _THUMB_SIZE
        self._generation: int = 0
        self._loader: Optional[ThumbnailLoader] = None
        self._view = None

    def set_view(self, view):
        self._view = view

    def set_loader(self, loader: ThumbnailLoader):
        self._loader = loader
        loader.batch_ready.connect(self._on_thumbs_ready)

    def set_icons(self, placeholder: QIcon, folder_icon: QIcon):
        self._placeholder = placeholder
        self._folder_icon = folder_icon

    def set_cache_root(self, cache_root: Optional[str]):
        self._cache_root = cache_root

    def set_thumb_edge(self, edge: int):
        self._thumb_edge = _quantize_thumb_edge(edge)

    def rowCount(self, parent=QModelIndex()):
        if parent.isValid():
            return 0
        return len(self._entries)

    def entries(self) -> List[AssetEntry]:
        return self._entries

    def entry_at(self, row: int) -> Optional[AssetEntry]:
        if 0 <= row < len(self._entries):
            return self._entries[row]
        return None

    def row_for_entry(self, entry) -> int:
        return self._row_by_id.get(id(entry), -1)

    def set_entries(self, entries: List[AssetEntry]):
        self.beginResetModel()
        self._entries = list(entries)
        self._row_by_id = {id(e): i for i, e in enumerate(self._entries)}
        self._generation += 1
        if self._loader is not None:
            self._loader.set_generation(self._generation)
        self.endResetModel()

    def add_entry(self, entry):
        row = len(self._entries)
        self.beginInsertRows(QModelIndex(), row, row)
        self._entries.append(entry)
        self._row_by_id[id(entry)] = row
        self.endInsertRows()
        return row

    def remove_entries(self, entries_to_remove) -> int:
        """Remove *entries_to_remove* in-place via coalesced beginRemoveRows/endRemoveRows."""
        if not entries_to_remove:
            return 0
        remove_ids = {id(e) for e in entries_to_remove}
        rows = [i for i, e in enumerate(self._entries) if id(e) in remove_ids]
        if not rows:
            return 0
        # Coalesce contiguous runs and remove from the end so earlier indices stay valid.
        runs = []
        start = prev = rows[0]
        for r in rows[1:]:
            if r == prev + 1:
                prev = r
            else:
                runs.append((start, prev))
                start = prev = r
        runs.append((start, prev))
        for first, last in reversed(runs):
            self.beginRemoveRows(QModelIndex(), first, last)
            del self._entries[first:last + 1]
            self.endRemoveRows()
        self._row_by_id = {id(e): i for i, e in enumerate(self._entries)}
        return len(rows)

    def notify_entries_updated(self, entries_updated):
        """Emit targeted dataChanged for moved/updated entries without resetting the model."""
        if not entries_updated:
            return
        for e in entries_updated:
            r = self._row_by_id.get(id(e), -1)
            if r >= 0:
                idx = self.index(r, 0)
                self.dataChanged.emit(idx, idx, [_USER_ROLE, _DECOR_ROLE, _DISP_ROLE])

    def put_icon(self, preview_path: str, icon: QIcon):
        if preview_path and icon is not None:
            self._thumb_cache.put((preview_path, self._thumb_edge), icon)

    def invalidate_paths(self, paths):
        path_list = [pp for pp in paths if pp]
        if not path_list:
            return
        path_set = set(path_list)
        self._thumb_cache.invalidate_paths(path_set)
        if self._loader is not None:
            self._loader.invalidate(path_list)
        if _icon_cache:
            for k in [k for k in _icon_cache if k[0] in path_set]:
                _icon_cache.pop(k, None)

    def data(self, index: QModelIndex, role: int = _DISP_ROLE):
        if not index.isValid():
            return None
        row = index.row()
        if row < 0 or row >= len(self._entries):
            return None
        entry = self._entries[row]
        if role == _DISP_ROLE:
            return getattr(entry, 'name', '')
        if role == _USER_ROLE:
            return entry
        if role == _DECOR_ROLE:
            if getattr(entry, 'asset_type', None) == 'folder':
                return self._folder_icon
            pp = getattr(entry, 'preview_path', '') or ''
            if not pp:
                return self._placeholder
            prepared_image = getattr(entry, '_session_preview_image', None)
            if prepared_image is not None and prepared_image[0] == pp:
                key = (pp, self._thumb_edge)
                cached = self._thumb_cache.get(key)
                if cached is None:
                    cached = QIcon(QPixmap.fromImage(prepared_image[1]))
                    self._thumb_cache.put(key, cached)
                return cached
            if is_virtual(pp):
                key = (pp, self._thumb_edge)
                cached = self._thumb_cache.get(key)
                if cached is None:
                    cached = QIcon(pixmap_from_virtual_path(pp, self._thumb_edge))
                    self._thumb_cache.put(key, cached)
                return cached
            key = (pp, self._thumb_edge)
            cached = self._thumb_cache.get(key)
            if cached is not None:
                return cached
            if self._loader is not None:
                is_remote = bool(getattr(entry, 'preview_is_remote', False))
                is_deferred = bool(getattr(entry, '_session_preview_deferred', False))
                self._loader.request(
                    self._generation, row, pp, self._cache_root or '',
                    self._thumb_edge, is_remote=is_remote, is_deferred=is_deferred,
                )
            return self._placeholder
        return None

    def setData(self, index: QModelIndex, value, role: int = _USER_ROLE) -> bool:
        if not index.isValid():
            return False
        row = index.row()
        if row < 0 or row >= len(self._entries):
            return False
        if role == _USER_ROLE:
            self._entries[row] = value
            self._row_by_id[id(value)] = row
            self.dataChanged.emit(index, index, [_USER_ROLE, _DISP_ROLE])
            return True
        if role == _DECOR_ROLE and isinstance(value, QIcon):
            entry = self._entries[row]
            pp = getattr(entry, 'preview_path', '') or ''
            if pp:
                self._thumb_cache.put((pp, self._thumb_edge), value)
            self.dataChanged.emit(index, index, [_DECOR_ROLE])
            return True
        return False

    def _on_thumbs_ready(self, batch: list):
        view = self._view
        vp = view.viewport() if view is not None else None
        for generation, row, key, img in batch:
            if generation != self._generation:
                continue
            icon = QIcon(QPixmap.fromImage(img))
            self._thumb_cache.put(key, icon)
            if 0 <= row < len(self._entries):
                idx = self.index(row, 0)
                self.dataChanged.emit(idx, idx, [_DECOR_ROLE])
                if vp is not None:
                    vr = view.visualRect(idx)
                    if vr.isValid() and vp.rect().intersects(vr):
                        vp.update(vr)


class _DraggableListWidget(QListView):
    """QListView that initiates a Qt drag when the user drags an item.

    MIME types emitted:
      text/plain                  — file path (accepted by Houdini parm string fields)
      text/uri-list               — file:// URI (Houdini network editor / OS apps)
      application/x-soul-asset-json — JSON list of payload dicts {type, path,
                                    name, folder_path, library_name,
                                    library_type}; consumed by DropInterceptor
                                    (Houdini drop) and nav-tree drop (move)

    Priority over other plugins:
      Qt calls app-level event filters in LIFO order. Because our panel opens
      *after* Houdini packages are loaded, our filter installs last and therefore
      runs first. When we detect a drag from our viewport we consume the mouse-move
      event (return True) so no other filter can intercept it.
    """

    _ASSET_MIME = 'application/x-soul-asset-json'

    asset_move_requested = Signal(list, str)  # (payloads, target_folder)
    favorite_toggle_requested = Signal(list)
    ne_nodes_dropped = Signal(list, object)  # viewport nodes + card under cursor
    currentItemChanged = Signal(object, object)
    itemDoubleClicked = Signal(object)

    def __init__(self, drop_interceptor=None, parent=None):
        super().__init__(parent)
        self._model = AssetGridModel(self)
        self._model.set_view(self)
        self.setModel(self._model)
        self.setUniformItemSizes(True)
        self.setLayoutMode(_BATCHED)
        self.setBatchSize(100)
        self._drag_start_pos: Optional[QPoint] = None
        self._drag_press_selection: list = []   # selectedItems() snapshot at press time
        self._drop_interceptor = drop_interceptor   # DropInterceptor | None
        self._pre_drag_hook = None   # optional callable(entries) — see set_pre_drag_hook
        self._hovered_row: int = -1
        self._hover_progress: dict = {}
        self._favorite_hover_row: int = -1
        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(_ANIM_INTERVAL)
        self._anim_timer.timeout.connect(self._anim_tick)
        self._vp = self.viewport()
        self._app_filter_installed: bool = False
        self._pointer_in_vp: bool = False
        self._has_focus: bool = False
        self.setAcceptDrops(True)
        self._vp.setMouseTracking(True)
        self._vp.installEventFilter(self)
        self.doubleClicked.connect(self._on_view_double_clicked)
        sm = self.selectionModel()
        if sm is not None:
            sm.currentChanged.connect(self._on_view_current_changed)

    def _on_view_double_clicked(self, index: QModelIndex):
        if index.isValid():
            self.itemDoubleClicked.emit(self.item(index.row()))

    def _on_view_current_changed(self, current: QModelIndex, previous: QModelIndex):
        cur_item = self.item(current.row()) if current.isValid() else None
        prev_item = self.item(previous.row()) if previous.isValid() else None
        self.currentItemChanged.emit(cur_item, prev_item)

    # QListWidget compatibility shims backed by AssetGridModel
    def count(self) -> int:
        return self._model.rowCount()

    def item(self, row: int) -> Optional[_ModelItemProxy]:
        if 0 <= row < self._model.rowCount():
            return _ModelItemProxy(self, row, self._model.entry_at(row))
        return None

    def addItem(self, item):
        if isinstance(item, _ModelItemProxy):
            self._model.add_entry(item._entry)
        else:
            entry = item.data(_USER_ROLE)
            if entry is not None:
                self._model.add_entry(entry)

    def currentItem(self) -> Optional[_ModelItemProxy]:
        idx = self.currentIndex()
        return self.item(idx.row()) if idx.isValid() else None

    def setCurrentItem(self, item):
        if item is None:
            self.setCurrentIndex(QModelIndex())
            return
        if isinstance(item, _ModelItemProxy):
            row = item._row
        else:
            entry = item.data(_USER_ROLE)
            row = self._model.row_for_entry(entry) if entry is not None else -1
        if 0 <= row < self._model.rowCount():
            self.setCurrentIndex(self._model.index(row, 0))

    def selectedItems(self) -> list:
        sm = self.selectionModel()
        if sm is None:
            return []
        return [self.item(idx.row()) for idx in sm.selectedIndexes() if idx.isValid()]

    def itemAt(self, pos: QPoint) -> Optional[_ModelItemProxy]:
        idx = self.indexAt(pos)
        return self.item(idx.row()) if idx.isValid() else None

    def visualItemRect(self, item) -> QRect:
        if item is None:
            return QRect()
        row = item._row if isinstance(item, _ModelItemProxy) else self._model.row_for_entry(item.data(_USER_ROLE))
        if 0 <= row < self._model.rowCount():
            return self.visualRect(self._model.index(row, 0))
        return QRect()

    def row(self, item) -> int:
        if item is None:
            return -1
        if isinstance(item, _ModelItemProxy):
            return item._row
        entry = item.data(_USER_ROLE)
        return self._model.row_for_entry(entry) if entry is not None else -1

    def scrollToItem(self, item, hint=None):
        r = self.row(item)
        if 0 <= r < self._model.rowCount():
            idx = self._model.index(r, 0)
            if hint is None:
                self.scrollTo(idx)
            else:
                self.scrollTo(idx, hint)

    def setItemSelected(self, item, selected: bool):
        if item is not None:
            item.setSelected(selected)

    # ------------------------------------------------------------------
    # App-level event filter management
    # ------------------------------------------------------------------

    def _install_app_filter(self):
        app = QApplication.instance()
        if app:
            app.removeEventFilter(self)   # guard against double-install
            app.installEventFilter(self)
            self._app_filter_installed = True

    def _remove_app_filter(self):
        if not self._app_filter_installed:
            return
        app = QApplication.instance()
        if app:
            app.removeEventFilter(self)
        self._app_filter_installed = False

    def _sync_app_filter(self):
        need = self.isVisible() and (
            self._pointer_in_vp or self._has_focus or self._drag_start_pos is not None
        )
        if need:
            if not self._app_filter_installed:
                self._install_app_filter()
        elif self._app_filter_installed:
            self._remove_app_filter()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_app_filter()

    def focusInEvent(self, event):
        self._has_focus = True
        self._sync_app_filter()
        super().focusInEvent(event)

    def focusOutEvent(self, event):
        self._has_focus = False
        self._sync_app_filter()
        super().focusOutEvent(event)

    def event(self, event):
        # Houdini binds the arrow keys and Delete as hotkeys; claiming ShortcutOverride makes Qt deliver them here as KeyPress instead.
        if event.type() == _EVT_SHORTCUT_OVERRIDE and (event.key() in _NAV_KEYS or event.key() in (_KEY_DELETE, _KEY_BACKSPACE)):
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event):
        if event.key() in (_KEY_RETURN, _KEY_ENTER):
            item = self.currentItem()
            if item is not None:
                self.itemDoubleClicked.emit(item)
                event.accept()
                return
        del_keys = (_KEY_DELETE, _KEY_BACKSPACE)
        if event.key() in del_keys:
            parent_grid = self.parent()
            while parent_grid and not hasattr(parent_grid, 'delete_selected_entries'):
                parent_grid = parent_grid.parent()
            if parent_grid and hasattr(parent_grid, 'delete_selected_entries'):
                parent_grid.delete_selected_entries()
                event.accept()
                return
        super().keyPressEvent(event)

    def hideEvent(self, event):
        self._anim_timer.stop()
        self._pointer_in_vp = False
        self._has_focus = False
        self._drag_start_pos = None
        self._remove_app_filter()
        super().hideEvent(event)

    def viewportEvent(self, ev):
        # sync-dot-only tooltip: WHY an online-only asset isn't local (mirrors _favorite_hit_at's sub-card hit-test)
        if ev.type() == _EVT_TOOLTIP and self.viewMode() == _ICON_MODE:
            item = self.itemAt(ev.pos())
            entry = item.data(_USER_ROLE) if item is not None else None
            if (entry is not None and getattr(entry, '_sync_checked', False)
                    and not getattr(entry, '_cache_synced', False)):
                circle, _ = _sync_dot_circle(self.visualItemRect(item),
                                             self.fontMetrics(),
                                             self.iconSize().width())
                pad = theme.gap_sm
                if circle.adjusted(-pad, -pad, pad, pad).contains(QPointF(ev.pos())):
                    QToolTip.showText(ev.globalPos(), _entry_stuck_tooltip(entry), self)
                    return True
        return super().viewportEvent(ev)

    def _anim_tick(self):
        still_going = False
        # Snapshot dirty rows before deletions so finished tiles get a final repaint.
        dirty_rows = set(self._hover_progress.keys())
        if self._hovered_row >= 0:
            p = self._hover_progress.get(self._hovered_row, 0.0)
            if p < 1.0:
                p = min(1.0, p + _ANIM_IN_STEP)
                self._hover_progress[self._hovered_row] = p
                still_going = p < 1.0
        for row in list(self._hover_progress.keys()):
            if row == self._hovered_row:
                continue
            p = self._hover_progress[row] - _ANIM_OUT_STEP
            if p <= 0.0:
                del self._hover_progress[row]
            else:
                self._hover_progress[row] = p
                still_going = True
        update_rect = None
        for row in dirty_rows:
            idx = self.model().index(row, 0)
            if idx.isValid():
                r = self.visualRect(idx)
                if not r.isEmpty():
                    update_rect = r if update_rect is None else update_rect.united(r)
        if update_rect is not None:
            self.viewport().update(update_rect)
        if not still_going:
            self._anim_timer.stop()

    # ------------------------------------------------------------------
    # Event filter — intercepts mouse events on our viewport first
    # ------------------------------------------------------------------

    def _favorite_hit_at(self, pos, idx=None):
        if self.viewMode() != _ICON_MODE:
            return None
        if idx is None:
            idx = self.indexAt(pos)
        if not idx.isValid():
            return None
        row = idx.row()
        entry = self._model.entry_at(row)
        if (entry is None or not hasattr(entry, 'asset_type')
                or entry.asset_type == 'folder'):
            return None
        # A locked card paints no hover star, so there must be no invisible target
        # either — clicking that corner would silently favourite it. An already
        # favourited one still shows its star, so un-favouriting stays reachable.
        if getattr(entry, 'locked', False) and not getattr(entry, '_is_favorite', False):
            return None
        item_rect = self.visualRect(idx)
        thumb_size = self.iconSize().width()
        icon_rect = QRectF(item_rect.left(), item_rect.top(), thumb_size, thumb_size)
        if _favorite_star_hit_rect(icon_rect).contains(QPointF(pos)):
            return entry, row
        return None

    def _set_favorite_hover_row(self, row):
        if row == self._favorite_hover_row:
            return
        old_row = self._favorite_hover_row
        self._favorite_hover_row = row
        for dirty_row in (old_row, row):
            if dirty_row >= 0:
                idx = self.model().index(dirty_row, 0)
                if idx.isValid():
                    rect = self.visualRect(idx)
                    if not rect.isEmpty():
                        self.viewport().update(rect)

    def _belongs_to_us(self, w):
        if w is None:
            return False
        if w is self or w is self.viewport():
            return True
        try:
            if self.isAncestorOf(w):
                return True
            parent_grid = self.parent()
            while parent_grid:
                if w is parent_grid or (hasattr(parent_grid, 'isAncestorOf') and parent_grid.isAncestorOf(w)):
                    return True
                if hasattr(parent_grid, '_tabs') and hasattr(parent_grid, '_grid'):
                    # parent_grid is _BrowserContent
                    if parent_grid._tabs.currentIndex() == 0 and (w is parent_grid or parent_grid.isAncestorOf(w)):
                        return True
                    return False
                parent_grid = parent_grid.parent()
        except Exception:
            pass
        return False

    def eventFilter(self, obj, event):
        try:
            vp = self._vp
            t = event.type()
        except RuntimeError:
            return False

        # Intercept Delete / Backspace ONLY if focus belongs to the asset browser
        if t in (_EVT_SHORTCUT_OVERRIDE, _EVT_KEY_PRESS):
            del_keys = (_KEY_DELETE, _KEY_BACKSPACE)
            if event.key() in del_keys:
                focus = QApplication.focusWidget()
                is_text = isinstance(focus, _TEXT_INPUT_TYPES) or isinstance(obj, _TEXT_INPUT_TYPES)
                if not is_text:
                    # If an external Houdini pane (like the Network Editor) has focus, never intercept Delete!
                    if focus is not None and not self._belongs_to_us(focus):
                        return False
                    is_our = self._belongs_to_us(focus) if focus is not None else self._belongs_to_us(obj)
                    if is_our:
                        if t == _EVT_SHORTCUT_OVERRIDE:
                            event.accept()
                            return True
                        if t == _EVT_KEY_PRESS and (event.key() == _KEY_DELETE or sys.platform == 'darwin'):
                            parent_grid = self.parent()
                            while parent_grid and not hasattr(parent_grid, 'delete_selected_entries'):
                                parent_grid = parent_grid.parent()
                            if parent_grid and hasattr(parent_grid, 'delete_selected_entries'):
                                parent_grid.delete_selected_entries()
                                event.accept()
                                return True

        if obj is not vp:
            return False

        # Re-bump ourselves to the top of Qt's LIFO filter stack while the
        # cursor is over our viewport; release on Leave so outside Houdini panes
        # never pay Python eventFilter overhead.
        if t == _EVT_ENTER:
            self._pointer_in_vp = True
            self._install_app_filter()
            return False
        if t == _EVT_LEAVE:
            self._pointer_in_vp = False
            self._sync_app_filter()
            return False

        if t in (_EVT_PRESS, _EVT_DBLCLICK):
            if event.button() == _LEFT_BTN:
                fav_hit = self._favorite_hit_at(event.pos())
                if fav_hit is not None:
                    fav_entry, fav_row = fav_hit
                    self._set_favorite_hover_row(fav_row)
                    self._drag_start_pos = None
                    self._drag_press_selection = []
                    self.favorite_toggle_requested.emit([fav_entry])
                    return True
                if t == _EVT_DBLCLICK:
                    return False
                self._drag_start_pos = event.pos()
                self._sync_app_filter()
                # Snapshot selection HERE — our app-level filter fires before
                # QListWidget's own mousePressEvent, which would clear the
                # multi-selection if the user presses on an already-selected item.
                self._drag_press_selection = self.selectedItems()
        elif t == _EVT_MOVE:
            pos = event.position().toPoint() if hasattr(event, 'position') else event.pos()
            idx = self.indexAt(pos)
            new_row = idx.row() if idx.isValid() else -1
            fav_hit = self._favorite_hit_at(pos, idx=idx) if new_row >= 0 else None
            self._set_favorite_hover_row(fav_hit[1] if fav_hit else -1)
            if new_row != self._hovered_row:
                self._hovered_row = new_row
                if new_row >= 0 and new_row not in self._hover_progress:
                    self._hover_progress[new_row] = 0.0
                if not self._anim_timer.isActive():
                    self._anim_timer.start()
            if (event.buttons() & _LEFT_BTN) and self._drag_start_pos is not None:
                dist = (event.pos() - self._drag_start_pos).manhattanLength()
                if dist >= QApplication.startDragDistance():
                    item = self.itemAt(self._drag_start_pos)
                    if item is not None:
                        entry = item.data(_USER_ROLE)
                        if (entry is not None and hasattr(entry, 'asset_type')
                                and entry.asset_type != 'folder'):
                            self._drag_start_pos = None
                            self._sync_app_filter()
                            # Use the press-time snapshot so the selection hasn't
                            # been clobbered by QListWidget's press handler yet.
                            press_sel = self._drag_press_selection
                            self._drag_press_selection = []
                            if item in press_sel and len(press_sel) > 1:
                                entries = [
                                    i.data(_USER_ROLE) for i in press_sel
                                    if i.data(_USER_ROLE) is not None
                                    and hasattr(i.data(_USER_ROLE), 'asset_type')
                                    and i.data(_USER_ROLE).asset_type != 'folder'
                                ]
                            else:
                                entries = [entry]
                            # Locked cards silently refuse the drag — a modal on every stray drag
                            # would be worse than nothing; the padlock already says why.
                            entries = [e for e in entries if not getattr(e, 'locked', False)]
                            if entries:
                                if item in press_sel and len(press_sel) > 1:
                                    self.clearSelection()
                                    for selected_item in press_sel:
                                        selected_item.setSelected(True)
                                if getattr(entry, 'locked', False):
                                    # pressed card was the locked one — its padlocked thumbnail must not become the cursor
                                    item = next((i for i in press_sel
                                                 if i.data(_USER_ROLE) is entries[0]), item)
                                self._execute_drag(entries, item)
                            return True  # consumed — other plugins won't see this
        elif t == _EVT_RELEASE:
            self._drag_start_pos = None
            self._drag_press_selection = []
            self._sync_app_filter()
        return False

    def set_pre_drag_hook(self, fn):
        """fn(entries) called with the full entry list right before a drag starts."""
        self._pre_drag_hook = fn

    def _execute_drag(self, entries: List[AssetEntry], item: QListWidgetItem):
        """Start a drag for one or more entries.  *item* is the one that was
        physically dragged and supplies the pixmap; all entries in *entries*
        are packed into the MIME data."""
        if self._pre_drag_hook is not None:
            self._pre_drag_hook(entries)

        # library_type from live provider class — entry.metadata may predate
        # the field in stale caches. Matches asset_tree.py:494 convention.
        payloads = [
            {
                'type':         e.asset_type,
                'path':         _resolve_drag_path(e),
                'name':         e.name,
                'folder_path':  e.folder_path or '',
                'library_name': getattr(e.library, 'name', '') if e.library else '',
                'library_type': 'user' if is_writable_library(e.library) else '',
            }
            for e in entries
        ]

        # Collect non-empty file paths for the standard MIME types.
        paths = [p['path'] for p in payloads if p['path']]

        mime = QMimeData()
        if paths:
            mime.setText('\n'.join(paths))
            mime.setUrls([QUrl.fromLocalFile(p) for p in paths])

        # Internal type — list of payload dicts, read by DropInterceptor
        mime.setData('application/x-soul-asset-json',
                     QByteArray(json.dumps(payloads).encode('utf-8')))

        # Solaris gallery consumers decode this natively; ids resolve through the soulassetlib: data source
        try:
            import hou
            from .usd_catalog import native_drag_payload
            data = native_drag_payload(entries)
            if data:
                mime.setData(hou.qt.mimeType.asset, QByteArray(data))
        except Exception:
            pass

        drag = QDrag(self)
        drag.setMimeData(mime)

        # Build semi-transparent drag pixmap from the primary item's icon.
        # When multiple items are dragged, overlay a small count badge.
        icon = item.data(_DECOR_ROLE)
        # Stamp the screen DPR on the drag pixmap and paint in logical
        # coordinates — icon.paint() picks the right resolution itself.
        # Without this the cursor renders 2x oversized on Retina.
        dpr = self.devicePixelRatioF()
        out_px = QPixmap(int(_DRAG_ICON_SIZE * dpr), int(_DRAG_ICON_SIZE * dpr))
        out_px.setDevicePixelRatio(dpr)
        out_px.fill(_TRANSPARENT)
        logical_rect = QRect(0, 0, _DRAG_ICON_SIZE, _DRAG_ICON_SIZE)
        painter = QPainter(out_px)
        painter.setOpacity(0.70)
        if icon and not icon.isNull():
            icon.paint(painter, logical_rect)
        else:
            painter.fillRect(logical_rect, _DARK_GRAY)
        if len(entries) > 1:
            # Draw a count badge in the bottom-right corner.
            painter.setOpacity(1.0)
            badge_text = str(len(entries))
            font = painter.font()
            font.setBold(True)
            font.setPointSize(max(8, _DRAG_ICON_SIZE // 10))
            painter.setFont(font)
            fm = painter.fontMetrics()
            pad = 4
            bw = fm.horizontalAdvance(badge_text) + pad * 2
            bh = fm.height() + pad
            bx = _DRAG_ICON_SIZE - bw - 2
            by = _DRAG_ICON_SIZE - bh - 2
            painter.setBrush(_BADGE_BG)
            painter.setPen(_BADGE_FG)
            painter.drawRoundedRect(bx, by, bw, bh, theme.chip_radius, theme.chip_radius)
            painter.drawText(bx + pad, by + pad + fm.ascent(), badge_text)
        painter.end()

        drag.setPixmap(out_px)
        drag.setHotSpot(QPoint(_DRAG_ICON_SIZE // 2, _DRAG_ICON_SIZE // 2))

        # Snapshot the selection NOW — before drag.exec() blocks — so we can
        # restore it afterwards.  The Drop event (and any resulting repaints /
        # focus changes) fires inside drag.exec(), so by the time exec() returns
        # the selection may already be gone.
        _prev_selected = list(entries)   # AssetEntry objects — survive item churn
        _prev_items    = self.selectedItems()  # QListWidgetItem refs for setSelected

        # Activate the drop interceptor so it can catch the Drop event on
        # Houdini widgets before Houdini's own handler runs.
        # Pass the actual entry objects — no JSON round-trip needed.
        if self._drop_interceptor is not None:
            self._drop_interceptor.begin(entries)

        try:
            if _PYSIDE6:
                drag.exec(_COPY_ACTION)
            else:
                drag.exec_(_COPY_ACTION)
        finally:
            # Always deactivate — interceptor may have already called end() on a
            # successful drop, but calling it again is safe (idempotent).
            if self._drop_interceptor is not None:
                self._drop_interceptor.end()

        # drag.exec() blocks until the drop completes.  If the mouse was
        # released outside our viewport, the widget never saw MouseButtonRelease
        # and Qt's internal button state stays "pressed", causing hover events
        # to behave as if the button is still held.  Send a synthetic release to
        # reset the state cleanly.
        if _PYSIDE6:
            rel = QMouseEvent(_EVT_RELEASE, QPointF(0.0, 0.0),
                              _LEFT_BTN, Qt.MouseButton.NoButton,
                              Qt.KeyboardModifier.NoModifier)
        else:
            rel = QMouseEvent(_EVT_RELEASE, QPoint(0, 0),
                              _LEFT_BTN, Qt.NoButton, Qt.NoModifier)
        QApplication.sendEvent(self.viewport(), rel)
        # Restore multi-selection that may have been cleared during or after the drag.
        if len(_prev_items) > 1:
            self.clearSelection()
            for _item in _prev_items:
                try:
                    _item.setSelected(True)
                except RuntimeError:
                    pass

    # ------------------------------------------------------------------
    # Drop side — folder-tile drag-to-move (mirrors asset_tree.py:311-452)
    # ------------------------------------------------------------------

    def _has_movable_assets(self, mime) -> bool:
        if not mime.hasFormat(self._ASSET_MIME):
            return False
        try:
            payloads = json.loads(bytes(mime.data(self._ASSET_MIME)).decode('utf-8'))
            return any(p.get('library_type') == 'user'
                       and p.get('type') != 'folder'
                       for p in payloads)
        except Exception:
            return False

    def _folder_target(self, item):
        """Target folder abs-path if *item* is a folder tile in a writable
        (user) library, else None. Read-only libs (GSG/Quixel) appear in
        Browse mode for navigation only — drops are silently rejected."""
        if item is None:
            return None
        entry = item.data(_USER_ROLE)
        if entry is None or getattr(entry, 'asset_type', None) != 'folder':
            return None
        if not is_writable_library(entry.library):
            return None
        return entry.folder_path or None

    def dragEnterEvent(self, event):
        if self._has_node_paths(event.mimeData()):
            event.acceptProposedAction()
            return
        if self._has_movable_assets(event.mimeData()):
            item = self.itemAt(event.pos())
            if self._folder_target(item):
                self._set_item_highlight(item)
                event.acceptProposedAction()
                return
        event.ignore()

    def dragMoveEvent(self, event):
        if self._has_node_paths(event.mimeData()):
            pos = event.position().toPoint() if hasattr(event, 'position') else event.pos()
            self._set_item_highlight(self.itemAt(pos))
            event.acceptProposedAction()
            return
        if self._has_movable_assets(event.mimeData()):
            item = self.itemAt(event.pos())
            if self._folder_target(item):
                self._set_item_highlight(item)
                event.acceptProposedAction()
                return
            self._clear_item_highlight()
        event.ignore()

    def dropEvent(self, event):
        self._clear_item_highlight()
        mime = event.mimeData()
        if self._has_node_paths(mime):
            import hou
            raw = bytes(mime.data(hou.qt.mimeType.nodePath)).decode('utf-8')
            nodes = [node for path in raw.replace('\n', '\t').split('\t')
                     if (node := hou.node(path.strip())) is not None]
            if nodes:
                pos = event.position().toPoint() if hasattr(event, 'position') else event.pos()
                item = self.itemAt(pos)
                self.ne_nodes_dropped.emit(nodes, item.data(_USER_ROLE) if item is not None else None)
                event.acceptProposedAction()
                return
            event.ignore()
            return
        item = self.itemAt(event.pos())
        target = self._folder_target(item)
        if target and os.path.isdir(target) and mime.hasFormat(self._ASSET_MIME):
            try:
                payloads = json.loads(bytes(mime.data(self._ASSET_MIME)).decode('utf-8'))
                movable = [p for p in payloads
                           if p.get('library_type') == 'user'
                           and p.get('type') != 'folder']
                if movable:
                    # Emit full payload list so handler can report skipped read-only items.
                    # Defer until after dropEvent & QDrag.exec() unwind so library
                    # reloads, grid rebuilds, and modal dialogs can't deadlock DoDragDrop.
                    QTimer.singleShot(0, lambda p=payloads, tf=target: self.asset_move_requested.emit(p, tf))
                    event.acceptProposedAction()
                    return
            except Exception:
                pass
        event.ignore()

    @staticmethod
    def _has_node_paths(mime):
        try:
            import hou
            return mime.hasFormat(hou.qt.mimeType.nodePath)
        except (ImportError, AttributeError):
            return False

    def dragLeaveEvent(self, event):
        self._clear_item_highlight()
        super().dragLeaveEvent(event)

    def leaveEvent(self, event):
        self._pointer_in_vp = False
        self._sync_app_filter()
        self._clear_item_highlight()
        self._set_favorite_hover_row(-1)
        if self._hovered_row != -1:
            self._hovered_row = -1
            if self._hover_progress and not self._anim_timer.isActive():
                self._anim_timer.start()
        super().leaveEvent(event)

    def clear(self):
        self._drop_highlight_item = None
        if hasattr(self, '_model'):
            self._model.set_entries([])

    def _set_item_highlight(self, item):
        if item is getattr(self, '_drop_highlight_item', None):
            return
        self._clear_item_highlight()
        self._drop_highlight_item = item
        if item is not None:
            try:
                item.setBackground(QBrush(QColor(theme.accent)))
            except (RuntimeError, ReferenceError):
                self._drop_highlight_item = None

    def _clear_item_highlight(self):
        item = getattr(self, '_drop_highlight_item', None)
        self._drop_highlight_item = None
        if item is not None:
            try:
                item.setBackground(QBrush())
            except (RuntimeError, ReferenceError):
                pass


class _ListRowDelegate(QStyledItemDelegate):
    """List view delegate with SoulShot-style active row left indicator bar."""
    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        if option.state & _STATE_SEL:
            painter.save()
            accent_col = theme_qcolor(getattr(theme, 'accent', '#ea8200'))
            if accent_col.isValid():
                painter.fillRect(QRect(option.rect.left(), option.rect.top(), 3, option.rect.height()), accent_col)
            painter.restore()


class ThumbnailDelegate(QStyledItemDelegate):
    """Renders a square thumbnail above a compact metadata band (name + type badge).

    Cell layout (top → bottom):
        thumb_size  |  card_pad + name + card_label_gap + badge + card_pad
    Card width equals thumb_size; rounded corners clip the whole cell.
    """

    def __init__(self, thumb_size: int = _SLIDER_DEFAULT,
                 text_align=None, parent=None):
        super().__init__(parent)
        self._thumb_size = thumb_size
        self._text_align = text_align if text_align is not None else _ALIGN_L
        self._font_cache = {}
        self._folder_font_cache = {}

    def _badge_pixmap(self, renderer, size):
        return renderer_pixmap_square(renderer, size)

    def set_thumb_size(self, size: int):
        self._thumb_size = size

    def set_text_alignment(self, align):
        self._text_align = align

    def sizeHint(self, option, index):
        fm = option.fontMetrics
        badge_h = fm.height() + 2
        meta_h = theme.card_pad * 2 + fm.height() + theme.card_label_gap + badge_h
        return QSize(self._thumb_size, self._thumb_size + meta_h)

    def paint(self, painter, option, index):
        painter.save()
        rect = option.rect
        is_selected = bool(option.state & _STATE_SEL)

        clip = QPainterPath()
        clip.addRoundedRect(QRectF(rect), _CARD_RADIUS, _CARD_RADIUS)
        painter.setClipPath(clip)

        # Card fills derive from the surface the well actually paints (the §20
        # grid_panel_bg slot under a skin, else its viewport background role —
        # Shadow on the H22+ new UI, Base pre-22), so tiles keep their weight
        # relative to the well.
        well = (_well_color(option.widget) if option.widget is not None
                else option.palette.base().color())
        # Selection fill is the table_row_selected token, not palette.highlight
        # — a skin's accent must recolor it (raw palette bleeds Houdini's);
        # the default theme derives the token from the live palette on H22+.
        card_bg = (theme_qcolor(theme.table_row_selected) if is_selected
                   else well.lighter(120))
        painter.setPen(_NO_PEN)
        painter.setBrush(QBrush(card_bg))
        painter.drawRoundedRect(QRectF(rect), _CARD_RADIUS, _CARD_RADIUS)

        if not is_selected:
            band_rect = QRect(rect.left(), rect.top() + self._thumb_size,
                              self._thumb_size, rect.height() - self._thumb_size)
            painter.setBrush(QBrush(well.lighter(theme.card_band_factor)))
            painter.drawRect(band_rect)

        icon_rect = QRect(rect.left(), rect.top(), self._thumb_size, self._thumb_size)
        entry = index.data(_USER_ROLE)
        locked = entry is not None and getattr(entry, 'locked', False)

        hover_prog = getattr(option.widget, '_hover_progress', {})
        # Locked cards never animate — hover feedback would promise an interaction they don't offer.
        raw_p = hover_prog.get(index.row(), 0.0) if not locked else 0.0
        hover_t = 1.0 - (1.0 - raw_p) ** 3 if raw_p > 0.0 else 0.0
        icon = index.data(_DECOR_ROLE)
        if hover_t > 0.0 and not is_selected:
            band_wash = QColor(theme.text_on_dark)
            band_wash.setAlpha(int(theme.hover_wash_alpha * 0.7 * hover_t))
            painter.setBrush(QBrush(band_wash))
            painter.drawRect(band_rect)
        if icon and not icon.isNull():
            if locked:
                pm = _gray_pixmap(icon, icon_rect.size(),
                                  getattr(entry, 'preview_path', None))
                # drawPixmap positions in LOGICAL coords — centring on raw device
                # width draws half a thumbnail off on Retina (same trap as _execute_drag).
                dpr = pm.devicePixelRatio() or 1.0
                painter.drawPixmap(
                    int(icon_rect.left() + (icon_rect.width() - pm.width() / dpr) / 2),
                    int(icon_rect.top() + (icon_rect.height() - pm.height() / dpr) / 2), pm)
            elif hover_t > 0.0:
                # Subtle uniform zoom via painter transform so raster pixmaps and vector SVGs
                # (including folders) animate identically with smooth subpixel interpolation.
                s = 1.0 + _HOVER_SCALE_MAX * hover_t
                cx = icon_rect.center().x()
                cy = icon_rect.center().y()
                painter.save()
                icon_path = QPainterPath()
                icon_path.addRect(QRectF(icon_rect))
                painter.setClipPath(icon_path, _INTERSECT_CLIP)
                painter.setRenderHint(_SMOOTH_PIX, True)
                painter.translate(cx, cy)
                painter.scale(s, s)
                painter.translate(-cx, -cy)
                icon.paint(painter, icon_rect, _ALIGN_HC | _ALIGN_VC)
                painter.restore()
            else:
                icon.paint(painter, icon_rect, _ALIGN_HC | _ALIGN_VC)

            if hover_t > 0.0 and not is_selected:
                wash = QColor(theme.text_on_dark)
                wash.setAlpha(int(theme.hover_wash_icon_alpha * 0.65 * hover_t))
                painter.setPen(_NO_PEN)
                painter.setBrush(QBrush(wash))
                painter.drawRect(icon_rect)

            if entry and entry.asset_type == 'node_tree':
                ntm = entry.metadata.get('node_tree_meta') or {}
                base_renderer = ntm.get('renderer', '')
                is_usd = bool(base_renderer and ntm.get('is_usd'))
                badge_renderer = base_renderer + '_usd' if is_usd else base_renderer
                if base_renderer:
                    logo_path = renderer_logo_for(badge_renderer)
                    if not entry.preview_path or entry.preview_path == logo_path:
                        pass
                    else:
                        badge_size = max(20, self._thumb_size // 5)
                        bx = icon_rect.left() + 3
                        by = icon_rect.bottom() - badge_size - 3
                        renderer_px = self._badge_pixmap(base_renderer, badge_size)
                        if renderer_px:
                            painter.drawPixmap(bx, by, renderer_px)
                            if is_usd:
                                usd_px = self._badge_pixmap('usd', badge_size)
                                if usd_px:
                                    gap = max(2, badge_size // 10)
                                    painter.drawPixmap(
                                        bx + badge_size + gap, by, usd_px)

        if locked:
            # Drawn rather than an icon lookup: Houdini's icon names aren't stable across 20.5/21/22
            # and this ships on every over-cap card.
            box = max(16, self._thumb_size // 7)
            # Top-LEFT: the favourite star owns the top-right and would bury the padlock
            # (bottom-left is the renderer badge). UI_SYSTEM.md §locked-content.
            lx = icon_rect.left() + theme.card_pad
            ly = icon_rect.top() + theme.card_pad
            painter.setRenderHint(
                QPainter.RenderHint.Antialiasing if _PYSIDE6 else QPainter.Antialiasing, True)
            painter.setPen(_NO_PEN)
            painter.setBrush(_BADGE_BG)
            painter.drawEllipse(QRect(lx, ly, box, box))
            bw, bh = round(box * 0.44), round(box * 0.34)
            bx = lx + (box - bw) // 2
            by = ly + round(box * 0.52)
            painter.setBrush(QBrush(_BADGE_FG))
            painter.drawRoundedRect(QRectF(bx, by, bw, bh), 1.5, 1.5)
            painter.setBrush(_NO_BRUSH)
            painter.setPen(QPen(_BADGE_FG, max(1.0, box * 0.09)))
            shackle = QRectF(bx + bw * 0.18, by - bh * 0.85, bw * 0.64, bh * 1.15)
            painter.drawArc(shackle, 0, 180 * 16)

        fm = option.fontMetrics
        raw_text = index.data(_DISP_ROLE) or ''
        # Selection text is text_on_accent, never palette.HighlightedText —
        # pre-22 Houdini resolves the latter to black on the orange selection
        # wash (UI_SYSTEM §7); on H22+ the token derives from that role.
        text_color = (QColor(theme.text_on_accent) if is_selected
                      else QColor(theme.text_muted) if locked
                      else option.palette.text().color())

        # Metric-aware: option.font is pixel-sized in Houdini (pointSize()==-1),
        # so scale by a factor rather than setPointSize (UI_SYSTEM §21).
        fkey = (option.font.key(), theme.card_badge_scale)
        cached_fonts = self._font_cache.get(fkey)
        if cached_fonts is None:
            badge_font = scaled_font(option.font, theme.card_badge_scale)
            badge_fm = QFontMetrics(badge_font)
            name_font = QFont(option.font)
            name_font.setWeight(QFont.Weight.Medium if _PYSIDE6 else QFont.Medium)
            if len(self._font_cache) > 16:
                self._font_cache.clear()
            self._font_cache[fkey] = (badge_font, badge_fm, name_font)
        else:
            badge_font, badge_fm, name_font = cached_fonts
        badge_h = fm.height() + 2

        band_top = rect.top() + self._thumb_size
        name_y   = band_top + theme.card_pad
        badge_y  = name_y + fm.height() + theme.card_label_gap

        name_rect = QRect(rect.left() + theme.card_pad, name_y,
                          self._thumb_size - theme.card_pad * 2, fm.height())
        painter.setFont(name_font)
        painter.setPen(text_color)
        painter.drawText(name_rect, self._text_align | _ALIGN_VC,
                         fm.elidedText(raw_text, _ELIDE_R, name_rect.width()))

        type_label = _badge_label(entry) if entry else ''
        if type_label:
            bw = badge_fm.horizontalAdvance(type_label) + theme.chip_pad * 2
            bx = rect.left() + theme.card_pad
            badge_rect = QRect(bx, badge_y, bw, badge_h)
            painter.setFont(badge_font)
            painter.setBrush(_BADGE_BG)
            painter.setPen(_NO_PEN)
            painter.setRenderHint(
                QPainter.RenderHint.Antialiasing if _PYSIDE6 else QPainter.Antialiasing, True)
            painter.drawRoundedRect(badge_rect, theme.chip_radius, theme.chip_radius)
            painter.setPen(_BADGE_FG)
            painter.drawText(badge_rect, _ALIGN_HC | _ALIGN_VC, type_label)

        # Drop-target highlight: drag handlers stash theme.accent on the
        # item's BackgroundRole; render it as a border so the thumbnail
        # stays visible underneath.
        bg = index.data(_BG_ROLE)
        if isinstance(bg, QBrush) and bg.style() != _NO_BRUSH:
            painter.setPen(QPen(bg.color(), 3))
            painter.setBrush(_NO_BRUSH)
            painter.drawRoundedRect(QRectF(rect.adjusted(2, 2, -3, -3)),
                                    _CARD_RADIUS, _CARD_RADIUS)

        if (entry is not None and getattr(entry, 'asset_type', None) == 'folder'
                and entry.name != '..'):
            count = (entry.metadata or {}).get('item_count', 0)
            if count:
                label = str(count)
                box = max(28, min(56, self._thumb_size // 4))
                inner = box - 8
                ff_key = (option.font.key(), box, len(label))
                badge_font = self._folder_font_cache.get(ff_key)
                if badge_font is None:
                    badge_font = QFont(option.font)
                    badge_font.setBold(True)
                    for size in range(16, 6, -1):
                        badge_font.setPointSize(size)
                        bfm = QFontMetrics(badge_font)
                        if (bfm.horizontalAdvance(label) <= inner
                                and bfm.height() <= inner):
                            break
                    if len(self._folder_font_cache) > 64:
                        self._folder_font_cache.clear()
                    self._folder_font_cache[ff_key] = badge_font
                painter.setFont(badge_font)
                cx = icon_rect.center().x()
                cy = icon_rect.center().y()
                painter.setRenderHint(QPainter.RenderHint.Antialiasing
                                      if _PYSIDE6 else QPainter.Antialiasing,
                                      True)
                painter.setPen(QColor(theme.badge_outline))
                painter.drawText(QRect(cx - box // 2, cy - box // 2, box, box),
                                 _ALIGN_HC | _ALIGN_VC, label)

        border_color = QColor(theme.border_subtle)
        border_width = 1
        if is_selected:
            border_color = QColor(theme.accent)
            border_width = 1.5
        elif hover_t > 0.0:
            hover_col = QColor(theme.border_hover)
            base_col = QColor(theme.border_subtle)
            border_color = QColor(
                int(base_col.red() + (hover_col.red() - base_col.red()) * hover_t),
                int(base_col.green() + (hover_col.green() - base_col.green()) * hover_t),
                int(base_col.blue() + (hover_col.blue() - base_col.blue()) * hover_t),
            )
            border_width = 1.0 + 0.5 * hover_t
        painter.setPen(QPen(border_color, border_width))
        painter.setBrush(_NO_BRUSH)
        painter.drawRoundedRect(QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5),
                                _CARD_RADIUS, _CARD_RADIUS)

        is_favorite = entry is not None and getattr(entry, '_is_favorite', False)
        can_favorite = (entry is not None and getattr(entry, 'asset_type', None) != 'folder')
        card_hot = getattr(option.widget, '_hovered_row', -1) == index.row()
        star_hover_row = getattr(option.widget, '_favorite_hover_row', -1)
        star_hot = star_hover_row == index.row()
        hover_affordance = can_favorite and card_hot and not locked   # locked cards offer no interactions to hint at
        show_star = is_favorite or hover_affordance
        if show_star:
            star_rect = _favorite_star_rect(icon_rect)
            points = _favorite_star_points(star_rect)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing
                                  if _PYSIDE6 else QPainter.Antialiasing,
                                  True)
            if hover_affordance:
                button_rect = _favorite_star_hit_rect(icon_rect)
                button_bg = option.palette.base().color().darker(125)
                button_bg.setAlpha(theme.star_button_bg_alpha)
                painter.setPen(_NO_PEN)
                painter.setBrush(QBrush(button_bg))
                painter.drawRoundedRect(button_rect, _CARD_RADIUS, _CARD_RADIUS)
            if is_favorite:
                outline = theme.text_on_dark if star_hot else theme.badge_outline
                painter.setPen(QPen(QColor(outline), 1))
                painter.setBrush(QBrush(QColor(theme.star_fill)))
            else:
                outline = theme.text_on_dark if star_hot else theme.star_empty
                painter.setPen(QPen(QColor(outline), 1))
                painter.setBrush(_NO_BRUSH)
            painter.drawPolygon(QPolygonF(points))

        # sync indicator — right-aligned on the CARD's badge row (bottom of the card); tri-state: check=synced locally, cloud=remote-only (reachable, hydrates on load), exclamation=remote unreachable (offline); stamped by main_panel._stamp_sync_state on cache-opt-in machines only
        if entry is not None and getattr(entry, '_sync_checked', False):
            synced = getattr(entry, '_cache_synced', False)
            # default True: an entry stamped before the reachability check (or a
            # transient miss) reads as online ☁, never falsely offline ⚠
            reachable = getattr(entry, '_library_reachable', True)
            circle, _dot = _sync_dot_circle(rect, fm, self._thumb_size)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing
                                  if _PYSIDE6 else QPainter.Antialiasing, True)
            painter.setPen(QPen(_SYNC_DOT_RING, 1))
            painter.setBrush(QBrush(_SYNC_DOT if synced
                                    else (_SYNC_REMOTE if reachable else _SYNC_OFFLINE)))
            painter.drawEllipse(circle)
            icon = QRectF(circle.center().x() - _dot / 2.0,
                          circle.center().y() - _dot / 2.0, _dot, _dot)
            if synced:
                # check mark
                pen = QPen(_SYNC_GLYPH, max(1.6, _dot * 0.18))
                pen.setCapStyle(Qt.PenCapStyle.RoundCap if _PYSIDE6 else Qt.RoundCap)
                painter.setPen(pen)
                painter.setBrush(_NO_BRUSH)
                x, y, s = icon.left(), icon.top(), _dot
                painter.drawPolyline(QPolygonF([
                    QPointF(x + s * 0.26, y + s * 0.54),
                    QPointF(x + s * 0.44, y + s * 0.72),
                    QPointF(x + s * 0.76, y + s * 0.32)]))
            elif reachable:
                # cloud — exact geometry from the user-authored cloud.svg (viewBox 64 x 40.49: pill base + two circles); winding-fill union, painter path (never a font glyph — macOS colour-glyph trap)
                cw = circle.width() * 0.63
                k = cw / 64.0
                x = circle.center().x() - cw / 2.0
                # lifted slightly above true center — the flat pill base makes the silhouette bottom-heavy, so geometric center reads low
                y = circle.center().y() - (40.49 * k) / 2.0 - circle.width() * 0.04
                cloud = QPainterPath()
                cloud.setFillRule(Qt.FillRule.WindingFill if _PYSIDE6 else Qt.WindingFill)
                cloud.addRoundedRect(QRectF(x, y + 17.37 * k, 64.0 * k, 23.11 * k),
                                     11.56 * k, 11.56 * k)
                cloud.addEllipse(QPointF(x + 36.59 * k, y + 15.47 * k), 15.47 * k, 15.47 * k)
                cloud.addEllipse(QPointF(x + 18.17 * k, y + 16.31 * k), 9.56 * k, 9.56 * k)
                painter.setPen(_NO_PEN)
                painter.setBrush(QBrush(_SYNC_GLYPH))
                painter.drawPath(cloud)
            else:
                # offline — exclamation mark (bar + dot); remote unreachable, asset can't load until reconnected. Painter primitives, not a font glyph (macOS colour-glyph trap), and legible at thumbnail size.
                cx = circle.center().x()
                bw = max(1.6, _dot * 0.16)
                pen = QPen(_SYNC_GLYPH, bw)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap if _PYSIDE6 else Qt.RoundCap)
                painter.setPen(pen)
                painter.setBrush(_NO_BRUSH)
                painter.drawLine(QPointF(cx, icon.top() + _dot * 0.22),
                                 QPointF(cx, icon.top() + _dot * 0.52))
                painter.setPen(_NO_PEN)
                painter.setBrush(QBrush(_SYNC_GLYPH))
                _r = bw * 0.62
                painter.drawEllipse(QPointF(cx, icon.top() + _dot * 0.76), _r, _r)

        painter.restore()


def _resolve_well_slot():
    """The §20 grid_panel_bg colour, or None when Houdini's palette owns the well.

    Deliberately NOT derived from active_theme_qss() the way asset_tree.drawRow
    does it: this resolves from _refresh_theme, which _load_theme_only calls
    BEFORE _apply_theme registers the compiled qss, so that check would still
    see the previous theme. theme.load() has already run by then, so the
    declared token is the one signal that is correct at this point.
    """
    return theme_qcolor(theme.grid_panel_bg) if theme.grid_panel_bg else None


def _well_color(view):
    """The colour the asset-grid well actually paints. Pass the item VIEW.

    A skin's qss owns that surface, but qss never reaches a painter widget, so
    reading the palette role alone hands back Houdini's Base (#434343 on H22) —
    roughly twice as light as the well it is supposed to match. Prefer the §20
    grid_panel_bg slot, which is exactly the value the qss paints, and fall back
    to the role for the default theme, where the slot is unset by design.

    Runs per card per repaint, so the slot is resolved once in _refresh_theme
    rather than re-parsed here.
    """
    if _WELL_SLOT is not None:
        return _WELL_SLOT
    vp = view.viewport()
    return vp.palette().color(vp.backgroundRole())


class _GridEmptySurface(QWidget):
    def __init__(self, surface_source, parent=None):
        super().__init__(parent)
        self._surface_source = surface_source

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), _well_color(self._surface_source))
        painter.end()
        super().paintEvent(event)


class AssetGridWidget(QWidget):

    asset_selected  = Signal(object)  # emits AssetEntry on single-click selection
    load_requested  = Signal(object)  # emits AssetEntry on double-click
    folder_dropped  = Signal(str)     # emits absolute folder path dropped from OS
    ne_nodes_dropped = Signal(list)   # emits list[hou.Node] dropped from NE
    ne_nodes_update_requested = Signal(list, object)
    folder_navigate_requested = Signal(str)  # emits absolute folder path on folder-tile double-click
    asset_delete_requested = Signal(list)  # emits list[AssetEntry] to be deleted
    thumbnail_generate_requested = Signal(list)  # emits list[AssetEntry] to render thumbnails for
    thumbnail_delete_requested   = Signal(list)  # emits list[AssetEntry] whose generated thumbnails should be deleted
    thumbnail_set_requested      = Signal(object)  # emits one AssetEntry to set a custom image as its thumbnail
    new_directory_requested      = Signal(list, int)  # emits (list[AssetEntry] to move, mode) where mode = 0 (sub-directory) or 1 (sibling/same-level); empty list = create empty folder in current view
    folder_context_op_requested  = Signal(str, str)   # emits (folder_path, op) where op in ('new_subdir', 'new_sibling', 'rename', 'delete') — fired when right-clicking a folder tile in browse mode
    numbered_files_mode_changed  = Signal(str, str)   # emits (absolute folder path, 'auto'|'files'|'frames') — mirrors the nav tree's signal of the same name
    favorite_toggle_requested    = Signal(list)       # emits list[AssetEntry] to be added/removed from favourites (handler decides direction based on current state)
    request_thumbnail_cache      = Signal(list)        # emits displayed entries whose previews aren't pre-scaled yet — caller scales them off the main thread, then calls apply_cached_icons()
    cache_clear_requested        = Signal(list)        # emits list[AssetEntry] whose locally cached (on-demand pulled) files should be deleted
    cache_hydrate_requested      = Signal(list)        # emits list[AssetEntry] to pull local (make available offline) — inverse of cache_clear_requested
    usd_cache_deleted            = Signal()            # emitted after 'Delete USD Cache' removes bake folders — inspector cache-status refresh hook
    unlock_requested             = Signal()            # a locked (over free-tier-cap) card was activated — panel shows the upgrade prompt
    scan_cancel_requested        = Signal()            # Cancel clicked on the scanning overlay
    clear_search_requested       = Signal()
    convert_fbx_requested        = Signal(list)        # emits list[AssetEntry] to convert from FBX to USD
    material_presets_requested   = Signal(object)      # emits AssetEntry for material presets/look configs

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cache_root: Optional[str] = None
        self._current_thumb_size: int = _SLIDER_DEFAULT
        self._thumb_queue = []
        self._thumb_cache_queue = []
        self._thumb_queue_index = 0
        self._thumb_queue_generation = 0
        self._thumb_refresh_ids = set()
        self._thumb_batch_scheduled = False
        self._thumb_visible_dirty = False
        self._thumb_visible_item_ids = set()
        self._known_cached_paths = set()   # True-only is_cached memo — see _is_cached_fast
        self._item_index = None  # {id(entry): QListWidgetItem}, built lazily, cleared on set_assets
        self._delegate = ThumbnailDelegate(thumb_size=_SLIDER_DEFAULT, parent=self)
        self._list_delegate = _ListRowDelegate(self)
        from .drop_handler import DropInterceptor
        self.drop_interceptor = DropInterceptor(parent=self)
        self.setAcceptDrops(True)
        from .asset_loader import _to_relative_path
        self._relativize_fn = _to_relative_path
        # Mirrors AssetLoader._usd_cache_to_hip — used by the Delete USD
        # Cache menu so it looks up caches in the same place the loader
        # would write them.
        self._usd_cache_to_hip: bool = False
        self._bad_preview_paths: Set[str] = set()
        self._thumb_loader = ThumbnailLoader(self)
        self._zoom_timer = QTimer(self)
        self._zoom_timer.setSingleShot(True)
        self._zoom_timer.setInterval(20)
        self._zoom_timer.timeout.connect(self._apply_debounced_zoom)
        self._build_ui()
        self._placeholder: QIcon = self._make_placeholder()
        self._list._model.set_loader(self._thumb_loader)
        self._list._model.set_icons(self._placeholder, self._folder_icon())
        self._list._model.set_thumb_edge(_SLIDER_DEFAULT)

    def set_usd_cache_to_hip(self, value: bool):
        self._usd_cache_to_hip = bool(value)

    def _candidate_cache_roots(self, src_dir: str) -> list:
        from .asset_loader import candidate_cache_roots
        return candidate_cache_roots(src_dir, self._usd_cache_to_hip)

    def _delete_pack_cards(self, usd_path: str):
        """Trash the per-model gallery cards a pack bake produced. They live in
        a separate cache tree keyed by the USD path (``prim_preview_path``), so
        nuking ``usd/<stem>/`` would otherwise strand them — stale on the next
        bake. The mirror folder holds only this bake's cards; the prim is
        arbitrary, the folder is prim-independent."""
        if not self._cache_root:
            return
        from . import geo_preview
        from .hdri_preview import is_generated_preview
        sample = geo_preview.prim_preview_path(usd_path, '/x', self._cache_root)
        card_dir = os.path.dirname(sample) if sample else ''
        if (not card_dir or not os.path.isdir(card_dir)
                or not is_generated_preview(card_dir, self._cache_root)):
            return
        try:
            move_to_trash(card_dir)
        except OSError:
            try:
                shutil.rmtree(card_dir)
            except OSError:
                pass

    def set_relativize_fn(self, fn):
        """Set the function used by 'Copy Relative Path'. Defaults to _to_relative_path.

        main_panel passes self._loader._relativize so that configured $VAR roots
        (from set_path_roots) are tried before the static env-var fallback list.
        """
        self._relativize_fn = fn

    def _on_list_node_drop(self, nodes, target):
        if target is not None and getattr(target, 'asset_type', None) != 'folder':
            self.ne_nodes_update_requested.emit(nodes, target)
        else:
            self.ne_nodes_dropped.emit(nodes)

    def dragEnterEvent(self, event):
        mime = event.mimeData()
        # External folder drops only — never via internal Soul drag (which packs
        # uri-list too and could resolve to a folder for assets whose
        # _resolve_drag_path falls back to entry.folder_path).
        if mime.hasUrls() and not mime.hasFormat('application/x-soul-asset-json'):
            if any(os.path.isdir(u.toLocalFile()) for u in mime.urls()):
                event.acceptProposedAction()
                return
        try:
            import hou
            if mime.hasFormat(hou.qt.mimeType.nodePath):
                self._set_drop_highlight(True)
                event.acceptProposedAction()
                return
        except Exception:
            pass
        event.ignore()

    def dragMoveEvent(self, event):
        mime = event.mimeData()
        if mime.hasUrls() and not mime.hasFormat('application/x-soul-asset-json'):
            if any(os.path.isdir(u.toLocalFile()) for u in mime.urls()):
                event.acceptProposedAction()
                return
        try:
            import hou
            if mime.hasFormat(hou.qt.mimeType.nodePath):
                event.acceptProposedAction()
                return
        except Exception:
            pass
        event.ignore()

    def dropEvent(self, event):
        self._set_drop_highlight(False)
        mime = event.mimeData()
        if mime.hasUrls() and not mime.hasFormat('application/x-soul-asset-json'):
            paths = [u.toLocalFile() for u in mime.urls()
                     if os.path.isdir(u.toLocalFile())]
            if paths:
                self.folder_dropped.emit(paths[0])
                event.acceptProposedAction()
                return
        try:
            import hou
            if event.mimeData().hasFormat(hou.qt.mimeType.nodePath):
                raw = bytes(event.mimeData().data(hou.qt.mimeType.nodePath)).decode('utf-8')
                nodes = [n for p in raw.split('\t')
                         if (n := hou.node(p.strip())) is not None]
                if nodes:
                    pos = event.position().toPoint() if hasattr(event, 'position') else event.pos()
                    item = self._list.itemAt(self._list.viewport().mapFrom(self, pos))
                    target = item.data(_USER_ROLE) if item is not None else None
                    self._on_list_node_drop(nodes, target)
                    event.acceptProposedAction()
                    return
        except Exception:
            pass
        event.ignore()

    def leaveEvent(self, event):
        self._set_drop_highlight(False)
        super().leaveEvent(event)

    def _set_drop_highlight(self, active: bool):
        active = bool(active)
        if active == getattr(self, '_drop_highlight_active', False):
            return
        self._drop_highlight_active = active
        if active:
            self.setStyleSheet(theme.drag_target_border_style('AssetGridWidget'))
        else:
            self.setStyleSheet('')

    def _refresh_surface(self):
        """§20 surface-role + slot refresh — called at build and on theme
        switch. Native default reads as the pane surface (Window — H22's Base
        is a bright field color); under a skin the qss owns the surface, so
        the Qt default Base role stands."""
        _CR = QPalette.ColorRole if _PYSIDE6 else QPalette
        self._list.viewport().setBackgroundRole(
            _CR.Shadow if _native_chrome() else _CR.Base)
        self._list.setStyleSheet(theme.panel_bg_style('QListView', theme.grid_panel_bg))
        if hasattr(self, '_empty_label'):
            self._empty_label.setStyleSheet(theme.muted_label_style() + ' background: transparent;')
            self._clear_search_btn.setStyleSheet(theme.link_btn_style())
        self._refresh_virtual_icons()

    def _refresh_virtual_icons(self):
        """Virtual (renderer-fallback) icons bake theme.icon_fallback_fg into a
        cached QPixmap; renderer_icons._refresh_theme() drops that cache but
        items already showing one keep their old QIcon until reloaded here."""
        from .renderer_icons import is_virtual
        for i in range(self._list.count()):
            item = self._list.item(i)
            entry = item.data(_USER_ROLE)
            pp = getattr(entry, 'preview_path', None) if entry is not None else None
            if pp and is_virtual(pp):
                item.setIcon(self._load_icon(pp))

    def set_cache_root(self, cache_root: Optional[str]):
        if cache_root != self._cache_root:
            self._known_cached_paths = set()
        self._cache_root = cache_root
        self._list._model.set_cache_root(cache_root)

    def set_pre_drag_hook(self, fn):
        self._list.set_pre_drag_hook(fn)

    def set_thumb_size(self, size: int):
        self._current_thumb_size = size
        self._delegate.set_thumb_size(size)
        self._list._model.set_thumb_edge(size)
        self._zoom_timer.start()

    def _apply_debounced_zoom(self):
        size = self._current_thumb_size
        if size != getattr(self, '_last_zoom_applied_size', None):
            self._last_zoom_applied_size = size
            _gray_cache.clear()
        self._list.setIconSize(QSize(size, size))
        self._list.scheduleDelayedItemsLayout()
        self._list.viewport().update()

    def set_text_alignment(self, align):
        """Set label alignment. Pass _ALIGN_L, _ALIGN_HC, or _ALIGN_R."""
        self._delegate.set_text_alignment(align)
        self._list.viewport().update()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self._list = _DraggableListWidget(drop_interceptor=self.drop_interceptor)
        self._list.setSelectionMode(_EXTENDED)
        self._list.setViewMode(_ICON_MODE)
        self._list.setIconSize(QSize(_SLIDER_DEFAULT, _SLIDER_DEFAULT))
        self._list.setResizeMode(_ADJUST)
        self._list.setMovement(_STATIC)
        self._list.setSpacing(theme.gap_lg)
        self._list.setUniformItemSizes(True)
        # Browse-surface background slot (§20): no-op in the default theme
        # (leaves Houdini's native list well); a custom theme recolours it.
        self._refresh_surface()
        self._list.setItemDelegate(self._delegate)
        self._list.currentItemChanged.connect(self._on_item_changed)
        self._list.itemDoubleClicked.connect(self._on_item_double_clicked)
        self._list.favorite_toggle_requested.connect(self.favorite_toggle_requested)
        self._list.ne_nodes_dropped.connect(self._on_list_node_drop)
        self._list.verticalScrollBar().valueChanged.connect(self._on_view_scrolled)
        self._list.horizontalScrollBar().valueChanged.connect(self._on_view_scrolled)
        self._list.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu if _PYSIDE6 else Qt.CustomContextMenu
        )
        self._list.customContextMenuRequested.connect(self._on_context_menu)
        layout.addWidget(self._list)

        del_seq = QKeySequence(_KEY_DELETE)
        self._del_shortcut = QShortcut(del_seq, self)
        self._del_shortcut.setContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut if _PYSIDE6 else Qt.WidgetWithChildrenShortcut
        )
        self._del_shortcut.activated.connect(self.delete_selected_entries)

        self._empty_surface = _GridEmptySurface(self._list)
        empty_layout = QVBoxLayout(self._empty_surface)
        empty_layout.setContentsMargins(theme.gap_xl, theme.gap_xl, theme.gap_xl, theme.gap_xl)
        empty_layout.setSpacing(theme.gap_md)
        empty_layout.addStretch()
        self._empty_label = QLabel()
        self._empty_label.setAlignment(
            Qt.AlignmentFlag.AlignCenter if _PYSIDE6 else Qt.AlignCenter
        )
        self._empty_label.setTextFormat(Qt.TextFormat.PlainText if _PYSIDE6 else Qt.PlainText)
        self._empty_label.setWordWrap(True)
        self._empty_label.setStyleSheet(theme.muted_label_style() + ' background: transparent;')
        _ignore = QSizePolicy.Policy.Ignored if _PYSIDE6 else QSizePolicy.Ignored
        _preferred = QSizePolicy.Policy.Preferred if _PYSIDE6 else QSizePolicy.Preferred
        self._empty_label.setSizePolicy(_ignore, _preferred)
        empty_layout.addWidget(self._empty_label)
        self._clear_search_btn = QPushButton('Clear search')
        self._clear_search_btn.setFlat(True)
        self._clear_search_btn.setCursor(Qt.CursorShape.PointingHandCursor if _PYSIDE6 else Qt.PointingHandCursor)
        self._clear_search_btn.setStyleSheet(theme.link_btn_style())
        self._clear_search_btn.clicked.connect(self.clear_search_requested)
        self._clear_search_btn.hide()
        empty_layout.addWidget(self._clear_search_btn, 0,
                               Qt.AlignmentFlag.AlignHCenter if _PYSIDE6 else Qt.AlignHCenter)
        empty_layout.addStretch()
        _expand = QSizePolicy.Policy.Expanding if _PYSIDE6 else QSizePolicy.Expanding
        self._empty_surface.setSizePolicy(_expand, _expand)
        self._empty_surface.setVisible(False)
        layout.addWidget(self._empty_surface)

        # Scan progress — a small fixed-width group (text + two bars), centered
        # over the viewport, NOT stretched full-width/full-height like the plain
        # empty-state label above: a thin bar spanning the whole grid and pinned
        # to the bottom reads as a stray line, not a loading bar. _scan_bar is
        # real value-based progress over the library count (honestly knowable up
        # front); _scan_subbar is progress WITHIN the current library, shown
        # only when the previous scan's cache provides a folder-total estimate
        # (show_scanning hides it otherwise — see there). Positioned via raw
        # geometry (not the outer layout) since it must float centered over the
        # list/empty-label stack, not take a layout row of its own. Parented to
        # self, NOT self._list.viewport() — show_scanning() hides _list (via
        # setVisible(False)), which would cascade-hide anything genuinely
        # parented to its viewport regardless of the child's own visible flag.
        # Left-aligned, two text weights (title + muted detail) so the block
        # reads with some hierarchy instead of a flat centered stack, and lines
        # up with the bars' left edge below it rather than floating independent
        # of them (found 2026-07-24 — centered text over an edge-to-edge bar
        # read as disorganized).
        _align_left = Qt.AlignmentFlag.AlignLeft if _PYSIDE6 else Qt.AlignLeft
        self._scan_overlay = QWidget(self)
        # A bare QWidget picks up a skin's panel-root `QWidget { background }`
        # rule, which drew a lighter slab over the well behind the bars.
        self._scan_overlay.setStyleSheet('background: transparent;')
        _scan_layout = QVBoxLayout(self._scan_overlay)
        _scan_layout.setContentsMargins(0, 0, 0, 0)
        _scan_layout.setSpacing(6)
        self._scan_title = QLabel(self._scan_overlay)
        self._scan_title.setAlignment(_align_left)
        self._scan_title.setWordWrap(True)
        _scan_layout.addWidget(self._scan_title)
        self._scan_bar = QProgressBar(self._scan_overlay)
        self._scan_bar.setTextVisible(False)
        self._scan_bar.setFixedHeight(4)
        _scan_layout.addWidget(self._scan_bar)
        self._scan_subbar = QProgressBar(self._scan_overlay)
        self._scan_subbar.setRange(0, 0)
        self._scan_subbar.setTextVisible(False)
        self._scan_subbar.setFixedHeight(4)
        _scan_layout.addWidget(self._scan_subbar)
        self._scan_detail = QLabel(self._scan_overlay)
        self._scan_detail.setAlignment(_align_left)
        self._scan_detail.setStyleSheet(theme.muted_label_style())
        self._scan_detail.setFont(scaled_font(self._scan_detail.font(), 0.9))
        self._scan_detail.setWordWrap(True)
        _scan_layout.addWidget(self._scan_detail)
        # The heartbeat only ticks on entering a new directory, so it can sit
        # still for a whole long single-folder grind — the button carries its
        # own confirmation rather than relying on the counters to move.
        self._scan_cancel_btn = QPushButton('Cancel', self._scan_overlay)
        self._scan_cancel_btn.clicked.connect(self._on_scan_cancel_clicked)
        _scan_layout.addWidget(self._scan_cancel_btn, 0, _align_left)
        self._scan_overlay.setFixedWidth(280)
        self._scan_overlay.setVisible(False)

    def set_assets(self, entries: List[AssetEntry], empty_reason: str = '', search_text: str = ''):
        # Virtualised MVC reset: O(1) UI cost via QAbstractListModel.beginResetModel/endResetModel
        # and Batched QListView layout. Zero per-item QWidget or QListWidgetItem allocation,
        # and zero disk I/O on the GUI thread.
        if self._scan_overlay.isVisible():
            self.hide_scanning()
        self._thumb_queue_generation = getattr(self, '_thumb_queue_generation', 0) + 1
        self._thumb_queue = []
        self._thumb_queue_index = 0
        self._thumb_refresh_ids.clear()
        self._thumb_batch_scheduled = False
        self._thumb_visible_dirty = True
        self._thumb_visible_item_ids = set()
        if len(self._known_cached_paths) > 32768:
            self._known_cached_paths.clear()
        self._item_index = None
        self._list._model.set_entries(entries)
        if self._cache_root and entries:
            self._thumb_cache_queue = [
                e for e in entries if getattr(e, 'asset_type', None) != 'folder'
            ]
            if self._thumb_cache_queue:
                QTimer.singleShot(0, lambda g=self._thumb_queue_generation: self._request_uncached_thumbnail_cache(g))
        else:
            self._thumb_cache_queue = []
        _empty = not entries
        search_text = ' '.join(search_text.split()) if empty_reason == 'filter' else ''
        if _empty:
            _msgs = {
                'first_run':        'No libraries yet. Point SoulAssetLib at your assets to get started.',
                'no_collection':    'Select a collection to browse assets.',
                'no_library':       'No libraries yet — add one in the Libraries tab.',
                'filter':           'No assets match your current filter.',
                'scan_cancelled':   'No assets scanned. Reload to scan again.',
                'empty_collection': 'No assets in this collection.',
            }
            message = (f'No assets match “{search_text}” in this view.' if search_text else
                       _msgs.get(empty_reason, 'No assets to display.'))
            self._empty_label.setText(message)
        self._clear_search_btn.setVisible(_empty and bool(search_text))
        self._empty_surface.setVisible(_empty)
        self._list.setVisible(not _empty)

    def remove_entries(self, entries_to_remove: list) -> int:
        """Remove moved/deleted entries in-place without resetting the model."""
        removed = self._list._model.remove_entries(entries_to_remove)
        if removed:
            _empty = self._list.count() == 0
            self._empty_surface.setVisible(_empty)
            self._list.setVisible(not _empty)
        return removed

    def notify_entries_updated(self, entries_updated: list):
        """Notify the model that *entries_updated* metadata changed in-place."""
        self._list._model.notify_entries_updated(entries_updated)

    def is_empty(self) -> bool:
        return self._list.count() == 0

    def show_scanning(self, name: str, done: int, total: int,
                       dirs: int = -1, entries: int = -1, est_total: int = -1) -> None:
        """Surface live scan progress in the grid itself while it's empty —
        the status-bar message alone reads as nothing-is-happening when a
        cold-cache scan leaves the grid blank for a while. A small left-aligned
        overlay (title + two real progress bars + detail line), not the plain
        empty-state label — see _scan_overlay setup in _build_ui for why.

        dirs/entries (optional): a within-library heartbeat — the library-level
        done/total alone only ticks once per library, so a single big one (e.g.
        GSG) would otherwise look fully stalled for its whole scan duration.
        entries == -1 means the cache-freshness check (_dir_fingerprint), not
        the live scan itself — no "assets found" concept there, just folders
        checked (found 2026-07-24: this pre-check can be just as slow as the
        real scan against a remote/cloud root, and gave zero feedback before).

        est_total (optional): the library's ESTIMATED folder total, read from
        the previous successful scan's cache — not a live count, so it can be
        stale if the library changed since. -1 when no prior scan exists to
        estimate from (shown as a bare running count instead)."""
        self._scan_title.setText(f'Scanning {name}… (library {done} of {total})')
        # Counts below are for the CURRENT library only.
        of_total = scan_estimate_suffix(dirs, est_total)
        if dirs >= 0 and entries < 0:
            self._scan_detail.setText(f'Checking cache… {dirs:,}{of_total} folders checked')
        elif dirs >= 0:
            # Assets too, not just folders: inside one asset-heavy folder the folder
            # count cannot move, so folders alone read as a stalled scan.
            found = f' · {entries:,} assets' if entries > 0 else ''
            self._scan_detail.setText(f'{dirs:,}{of_total} folders scanned{found}')
        else:
            self._scan_detail.setText('')
        self._empty_label.setText('')
        self._clear_search_btn.hide()
        self._empty_surface.setVisible(True)
        self._list.setVisible(False)
        self._scan_bar.setRange(0, total)
        self._scan_bar.setValue(done)
        # Within-library bar: real folder progress when a prior-scan estimate
        # exists; hidden otherwise (the ticking count above answers "alive" —
        # Houdini's style renders Qt's busy pulse as a static sliver, which
        # reads as stuck).
        if est_total >= dirs >= 0:
            self._scan_subbar.setRange(0, est_total)
            self._scan_subbar.setValue(dirs)
            self._scan_subbar.setVisible(True)
        else:
            self._scan_subbar.setVisible(False)
        self._scan_overlay.setVisible(True)
        self._scan_overlay.adjustSize()
        own_rect = self.rect()
        x = (own_rect.width() - self._scan_overlay.width()) // 2
        y = (own_rect.height() - self._scan_overlay.height()) // 2
        self._scan_overlay.move(max(0, x), max(0, y))
        self._scan_overlay.raise_()

    def _on_scan_cancel_clicked(self) -> None:
        self._scan_cancel_btn.setEnabled(False)
        self._scan_cancel_btn.setText('Cancelling…')
        self._scan_detail.setText('Finishing the current folder…')
        self.scan_cancel_requested.emit()

    def hide_scanning(self) -> None:
        self._scan_overlay.setVisible(False)
        self._scan_cancel_btn.setEnabled(True)
        self._scan_cancel_btn.setText('Cancel')

    def _folder_icon(self) -> QIcon:
        if getattr(self, '_folder_icon_cache', None) is None:
            sp = (QStyle.StandardPixmap.SP_DirIcon
                  if _PYSIDE6 else QStyle.SP_DirIcon)
            px = self._list.style().standardIcon(sp).pixmap(_THUMB_SIZE, _THUMB_SIZE)
            self._folder_icon_cache = QIcon(px)
        return self._folder_icon_cache

    @staticmethod
    def _accept_local_preview(entry, path):
        entry.preview_path = path
        entry.preview_resolved = True
        entry.preview_is_remote = False
        entry._session_display_token = None
        entry._session_preview_deferred = False
        entry._session_preview_image = None

    def reload_thumbnails_for(self, entries):
        """Re-read preview_path off disk for the given entries and refresh
        their tile icons in place."""
        if not entries:
            return

        def key_for(e):
            return (
                getattr(getattr(e, 'library', None), 'name', ''),
                os.path.normcase(os.path.normpath(getattr(e, 'folder_path', '') or '')),
                getattr(e, 'name', ''),
                getattr(e, 'asset_type', ''),
                (getattr(e, 'metadata', {}) or {}).get('file', ''),
            )

        updates = {}
        matched = []
        model = self._list._model
        paths_to_invalidate = []
        for e in entries:
            pp = getattr(e, 'preview_path', '') or ''
            updates[key_for(e)] = pp
            self._accept_local_preview(e, pp)
            _gray_cache_drop(pp)
            if pp:
                paths_to_invalidate.append(pp)
            if model.row_for_entry(e) >= 0:
                matched.append(e)
        if not updates:
            return
        if len(matched) < len(entries):
            for me in model.entries():
                k = key_for(me)
                if k in updates:
                    pp = updates[k]
                    if me.preview_path != pp:
                        me.preview_path = pp
                    self._accept_local_preview(me, pp)
                    if me not in matched:
                        matched.append(me)
        model.invalidate_paths(paths_to_invalidate)
        # Synchronously pre-populate when unique images are <= 8 (so 200+ VDBs or nodes
        # sharing 1 category thumbnail decode once in ~2ms); larger distinct batches
        # decode asynchronously off the main thread in ThumbnailLoader.
        unique_paths = {pp for pp in paths_to_invalidate if pp and os.path.isfile(pp)}
        if len(unique_paths) <= 8:
            icons_by_path = {}
            for pp in unique_paths:
                try:
                    icon = self._load_icon_fresh(pp)
                    if icon is not None and icon is not self._placeholder and not icon.isNull():
                        icons_by_path[pp] = icon
                except Exception:
                    pass
            for pp, icon in icons_by_path.items():
                model.put_icon(pp, icon)
        model.notify_entries_updated(matched)
        self._list.viewport().update()

    def cancel_thumbnail_updates(self):
        self._thumb_queue_generation += 1
        self._thumb_queue.clear()
        self._thumb_cache_queue.clear()
        self._thumb_refresh_ids.clear()
        self._thumb_queue_index = 0
        self._thumb_batch_scheduled = False

    def _schedule_thumb_batch(self, delay_ms: int, generation=None):
        if self._thumb_batch_scheduled:
            return
        self._thumb_batch_scheduled = True
        QTimer.singleShot(delay_ms, lambda g=generation: self._load_thumb_batch(g))

    def _on_view_scrolled(self):
        if not self._thumb_queue:
            return
        self._thumb_visible_dirty = True
        self._schedule_thumb_batch(0, self._thumb_queue_generation)

    def _visible_thumb_item_ids(self) -> set:
        # indexAt-bounded: O(visible) instead of a visualItemRect walk over all
        # items (2.25ms per scroll tick at 3k items). Probes dodge inter-item
        # spacing; if every probe lands in a gap, fall back to the full scan.
        lst = self._list
        rect = lst.viewport().rect()
        out = set()
        sp = lst.spacing() + 1
        start = None
        for probe in (rect.topLeft(),
                      QPoint(rect.left() + sp, rect.top() + sp),
                      QPoint(rect.center().x(), rect.top() + sp),
                      rect.center()):
            idx = lst.indexAt(probe)
            if idx.isValid():
                start = idx.row()
                break
        if start is None:
            for i in range(lst.count()):
                item = lst.item(i)
                if item is not None and lst.visualItemRect(item).intersects(rect):
                    out.add(id(item))
            return out
        while start > 0:
            item = lst.item(start - 1)
            if item is None or lst.visualItemRect(item).bottom() < rect.top():
                break
            start -= 1
        bottom = rect.bottom()
        for i in range(start, lst.count()):
            item = lst.item(i)
            if item is None:
                continue
            r = lst.visualItemRect(item)
            if r.top() > bottom:
                break
            if r.intersects(rect):
                out.add(id(item))
        return out

    def _prioritize_visible_thumbs(self) -> None:
        if not self._thumb_queue or self._thumb_queue_index >= len(self._thumb_queue):
            return
        visible_ids = self._visible_thumb_item_ids()
        self._thumb_visible_item_ids = visible_ids
        if not visible_ids:
            return
        prefix = self._thumb_queue[:self._thumb_queue_index]
        visible = []
        rest = []
        for pair in self._thumb_queue[self._thumb_queue_index:]:
            _entry, item = pair
            if id(item) in visible_ids:
                visible.append(pair)
            else:
                rest.append(pair)
        if visible:
            self._thumb_queue = prefix + visible + rest

    def _request_uncached_thumbnail_cache(self, generation=None):
        if generation != getattr(self, '_thumb_queue_generation', None):
            return
        if not self._cache_root or not self._thumb_cache_queue:
            return
        if self._thumb_visible_dirty:
            self._thumb_visible_dirty = False
            if self._thumb_queue:
                self._prioritize_visible_thumbs()
                self._thumb_cache_queue = list(self._thumb_queue)
        from .renderer_icons import is_virtual
        pending = []
        for item in self._thumb_cache_queue:
            entry = item[0] if isinstance(item, tuple) else item
            if getattr(entry, '_session_display_token', None):
                continue
            pp = entry.preview_path
            if not pp or is_virtual(pp):
                continue
            if (getattr(entry, 'preview_is_remote', False) or getattr(entry, '_session_preview_deferred', False)):
                if (getattr(entry, '_session_thumbnail_stale', None) == pp
                        or self._cached_thumb_if_local(pp) is None):
                    pending.append(entry)
            elif not self._is_cached_fast(pp):
                pending.append(entry)
        self._thumb_cache_queue = []
        if pending:
            self.request_thumbnail_cache.emit(pending)

    def _load_thumb_batch(self, generation=None):
        """Load thumbnails in small paced batches, yielding between frames.

        Only icons that are cheap on the main thread are loaded here: virtual
        renderer icons and previews that already have a pre-scaled disk cache.
        Uncached previews (full-resolution source images) would block the UI
        decoding/scaling on the main thread — those are collected and handed to
        a background scaler via request_thumbnail_cache, then filled in by
        apply_cached_icons once cached."""
        if generation != getattr(self, '_thumb_queue_generation', None):
            return
        self._thumb_batch_scheduled = False
        if self._thumb_visible_dirty:
            self._thumb_visible_dirty = False
            self._prioritize_visible_thumbs()
        from .renderer_icons import is_virtual
        start_time = time.perf_counter()
        processed = 0   # counts only decodes (misses); memo hits don't advance this, see elif below
        while self._thumb_queue_index < len(self._thumb_queue):
            elapsed_ms = (time.perf_counter() - start_time) * 1000.0
            if elapsed_ms >= _THUMB_BATCH_MS_HITS:
                break   # absolute ceiling — guards a huge run of memo hits, which never trips the check below
            if processed >= _THUMB_BATCH_MAX or (processed and elapsed_ms >= _THUMB_BATCH_MS):
                break
            entry, item = self._thumb_queue[self._thumb_queue_index]
            self._thumb_queue_index += 1
            if item is None:
                continue
            pp = entry.preview_path
            if not pp:
                continue
            try:
                if id(entry) in self._thumb_refresh_ids:
                    self._thumb_refresh_ids.discard(id(entry))
                    _gray_cache_drop(pp)
                prepared_image = getattr(entry, '_session_preview_image', None)
                if prepared_image is not None and prepared_image[0] == pp:
                    item.setIcon(QIcon(QPixmap.fromImage(prepared_image[1])))
                    processed += 1
                elif is_virtual(pp) or (not self._cache_root and not getattr(entry, '_session_preview_deferred', False)):
                    # virtual icons are cheap; with no cache configured we have no
                    # choice but to decode inline (legacy behaviour).
                    item.setIcon(self._load_icon(pp))
                    processed += 1
                elif (getattr(entry, 'preview_is_remote', False) or getattr(entry, '_session_preview_deferred', False)):
                    # is_cached would stat the NAS source — load only if the local cache file exists; the worker fills the rest
                    if self._cached_thumb_if_local(pp) is not None:
                        item.setIcon(self._load_icon(pp, is_remote=True))
                        processed += 1
                elif self._is_cached_fast(pp):
                    cached = cache_path_for(pp, self._cache_root)
                    key = _icon_cache_key(cached)
                    memo_icon = _icon_cache.get(key) if key is not None else None
                    if memo_icon is not None:
                        item.setIcon(memo_icon)          # already decoded this session — skip the paced budget entirely
                    else:
                        item.setIcon(self._load_icon(pp))  # decodes (and memoizes) inside _load_icon -> _cached_icon
                        processed += 1
                elif os.path.isfile(pp):
                    item.setIcon(self._load_icon(pp))
                    processed += 1
            except RuntimeError:
                return  # C++ items died under us (hot-reload destroyed the old grid while a pending singleShot batch fired)
        if self._thumb_queue_index < len(self._thumb_queue):
            self._schedule_thumb_batch(_THUMB_BATCH_DELAY_MS, generation)
            return
        self._thumb_queue = []
        self._thumb_queue_index = 0

    def apply_cached_icons(self, entries, request_cache=False):
        if not entries:
            return
        from .renderer_icons import is_virtual
        paths = []
        for e in entries:
            pp = getattr(e, 'preview_path', '') or ''
            if pp:
                paths.append(pp)
                self._known_cached_paths.discard(pp)
                if not is_virtual(pp) and not getattr(e, 'preview_is_remote', False):
                    self._accept_local_preview(e, pp)
        _gray_cache_drop_many(paths)
        self._list._model.invalidate_paths(paths)
        self._list._model.notify_entries_updated(entries)
        self._list.viewport().update()
        if request_cache and self._cache_root:
            self._thumb_cache_queue = [(e, None) for e in entries if getattr(e, 'asset_type', None) != 'folder']
            QTimer.singleShot(0, lambda g=self._thumb_queue_generation: self._request_uncached_thumbnail_cache(g))

    def refresh_entries(self, entries):
        """Repaint the tiles for *entries* (cheap — used after entry display state changes, e.g. the synced-locally dot)."""
        if not entries:
            return
        if len(entries) > _THUMB_BATCH_MAX:
            self._list.viewport().update()
            return
        model = self._list._model
        for e in entries:
            r = model.row_for_entry(e)
            if r >= 0:
                self._list.viewport().update(self._list.visualRect(model.index(r, 0)))

    def set_view_mode(self, mode: str):
        anchor = self._first_visible_item()
        if mode == 'grid':
            self._list.setItemDelegate(self._delegate)
            self._list.setViewMode(_ICON_MODE)
            s = self._current_thumb_size
            self._list.setIconSize(QSize(s, s))
            self._list.doItemsLayout()
            if self._list.count() > 0:
                item_h = self._list.visualItemRect(self._list.item(0)).height()
                self._list.verticalScrollBar().setSingleStep(max(1, item_h + self._list.spacing()))
        else:
            self._list.setItemDelegate(self._list_delegate)
            self._list.setViewMode(_LIST_MODE)
            self._list.setIconSize(QSize(32, 32))
            self._list.doItemsLayout()
        if anchor is not None:
            _hint = (QAbstractItemView.ScrollHint.PositionAtTop
                     if _PYSIDE6 else QAbstractItemView.PositionAtTop)
            self._list.scrollToItem(anchor, _hint)

    def _first_visible_item(self):
        """Return the first item intersecting the viewport, or None."""
        rect = self._list.viewport().rect()
        idx = self._list.indexAt(rect.topLeft())
        if idx.isValid():
            return self._list.item(idx.row())
        # topLeft can fall in inter-item spacing; scan as a fallback.
        for i in range(self._list.count()):
            item = self._list.item(i)
            if item and self._list.visualItemRect(item).intersects(rect):
                return item
        return None

    def scroll_position(self) -> int:
        return self._list.verticalScrollBar().value()

    def restore_scroll_position(self, value: int) -> None:
        self._list.doItemsLayout()
        sb = self._list.verticalScrollBar()
        sb.setValue(min(value, sb.maximum()))

    def _is_cached_fast(self, preview_path) -> bool:
        """is_cached with a True-only memo (3 stats/call, hit up to 3× per tile
        per populate). Only True is memoized: a stale False would route a
        freshly-cached preview into a main-thread full-res decode, so misses
        always re-stat. Cleared per set_assets pass."""
        if preview_path in self._known_cached_paths:
            return True
        if is_cached(preview_path, self._cache_root):
            self._known_cached_paths.add(preview_path)
            return True
        return False

    def _cached_thumb_if_local(self, preview_path):
        """Path of the pre-scaled cache thumb iff it exists locally — never stats the (possibly remote) source."""
        return cached_thumb_if_valid(preview_path, self._cache_root)

    def _load_icon(self, preview_path, is_remote: bool = False) -> QIcon:
        """Load a preview image, using the disk cache when available."""
        if not preview_path:
            return self._placeholder

        if is_virtual(preview_path):
            return QIcon(pixmap_from_virtual_path(preview_path, _THUMB_SIZE))

        if self._cache_root:
            if is_remote:
                # NAS source: load the cached thumb on local existence only (no source-mtime compare) and never fall through to a main-thread remote decode
                cached = self._cached_thumb_if_local(preview_path)
                if cached:
                    icon = _cached_icon(cached)
                    if icon is not None:
                        return icon
                return self._placeholder
            cached = cache_path_for(preview_path, self._cache_root)
            if self._is_cached_fast(preview_path):
                icon = _cached_icon(cached)
                if icon is not None:
                    return icon
        elif is_remote:
            return self._placeholder

        try:
            if not os.path.isfile(preview_path) or os.path.getsize(preview_path) <= 128:
                return self._placeholder
        except OSError:
            return self._placeholder

        src = QPixmap(preview_path)
        if src.isNull():
            self._warn_bad_preview(preview_path)
            return self._placeholder
        scaled = src.scaled(_THUMB_SIZE, _THUMB_SIZE, _KEEP_AR, _SMOOTH)
        return QIcon(scaled)

    def _warn_bad_preview(self, preview_path: str):
        """Print one line per unreadable thumbnail so the user knows which file
        to delete (Qt also emits its own libpng/jpeg error to stderr; this adds
        the path so triage doesn't need a separate scan over _all_entries)."""
        if preview_path in self._bad_preview_paths:
            return
        self._bad_preview_paths.add(preview_path)
        debug_log.log('thumb_unreadable', path=preview_path, hint='delete to regenerate')

    def _load_icon_fresh(self, preview_path) -> QIcon:
        """Load bypassing Qt's implicit pixmap cache (for re-rendered files)."""
        if not preview_path:
            return self._placeholder
        from .renderer_icons import is_virtual, pixmap_from_virtual_path
        if is_virtual(preview_path):
            return QIcon(pixmap_from_virtual_path(preview_path, _THUMB_SIZE))
        read_path = preview_path
        if self._cache_root:
            cached = cached_thumb_if_valid(preview_path, self._cache_root)
            if cached and is_cached(preview_path, self._cache_root):
                read_path = cached
        try:
            if os.path.isfile(read_path) and os.path.getsize(read_path) <= 128:
                return self._placeholder
        except OSError:
            pass
        reader = QImageReader(read_path)
        orig = reader.size()
        if orig.isValid() and (orig.width() > _THUMB_SIZE * 2 or orig.height() > _THUMB_SIZE * 2):
            reader.setScaledSize(orig.scaled(_THUMB_SIZE * 2, _THUMB_SIZE * 2, _KEEP_AR))
        img = reader.read()
        if img.isNull() or (img.width() <= 2 and img.height() <= 2):
            img = QImage(read_path)
        if img.isNull() or (img.width() <= 2 and img.height() <= 2):
            self._warn_bad_preview(preview_path)
            return self._placeholder
        if img.width() != _THUMB_SIZE or img.height() != _THUMB_SIZE:
            img = img.scaled(_THUMB_SIZE, _THUMB_SIZE, _KEEP_AR, _SMOOTH)
        if img.hasAlphaChannel():
            from .image_convert import _composite_alpha_qimage
            img = _composite_alpha_qimage(img)
        return QIcon(QPixmap.fromImage(img))

    def _make_placeholder(self) -> QIcon:
        if os.path.isfile(_PLACEHOLDER_FILE):
            px = QPixmap(_PLACEHOLDER_FILE)
            if not px.isNull():
                return _register_placeholder(
                    QIcon(px.scaled(_THUMB_SIZE, _THUMB_SIZE, _KEEP_AR, _SMOOTH)))
        px = QPixmap(_THUMB_SIZE, _THUMB_SIZE)
        px.fill(_DARK_GRAY)
        return _register_placeholder(QIcon(px))

    def select_all(self):
        self._list.selectAll()

    def displayed_entries(self) -> list:
        return list(self._list._model.entries())

    def selected_entries(self) -> list:
        """Return all currently selected AssetEntry objects."""
        model = self._list._model
        sm = self._list.selectionModel()
        if sm is None:
            return []
        entries = []
        for idx in sm.selectedIndexes():
            entry = model.entry_at(idx.row())
            if entry is not None and hasattr(entry, 'asset_type'):
                entries.append(entry)
        return entries

    def delete_selected_entries(self):
        """Emit asset_delete_requested for all currently selected deletable entries/folders."""
        selected = self.selected_entries()
        if not selected:
            current = self._list.currentItem()
            if current is not None:
                entry = current.data(_USER_ROLE)
                if entry is not None and hasattr(entry, 'asset_type'):
                    selected = [entry]
        if not selected:
            return
        deletable = [e for e in selected if asset_delete_kind(e)]
        if deletable:
            self.asset_delete_requested.emit(deletable)
        else:
            self.asset_delete_requested.emit(selected)

    @staticmethod
    def entry_identity(entry):
        if entry is None:
            return None
        from .favorites import entry_key
        return entry_key(entry), entry.asset_type

    def entry_for_identity(self, key):
        for entry in self._list._model.entries():
            if self.entry_identity(entry) == key:
                return entry
        return None

    def capture_view_state(self):
        current = self._list.currentItem()
        return {
            'selected': {self.entry_identity(e) for e in self.selected_entries()},
            'current': self.entry_identity(current.data(_USER_ROLE)) if current else None,
            'scroll': self.scroll_position(),
        }

    def restore_view_state(self, state):
        blocked = self._list.blockSignals(True)
        try:
            model = self._list._model
            entries = model.entries()
            cur_key = state.get('current')
            sel_keys = state.get('selected') or set()
            current_row = -1
            sel_rows = []
            for row, entry in enumerate(entries):
                key = self.entry_identity(entry)
                if cur_key is not None and current_row < 0 and key == cur_key:
                    current_row = row
                if sel_keys and key in sel_keys:
                    sel_rows.append(row)
            sm = self._list.selectionModel()
            if current_row >= 0:
                self._list.setCurrentIndex(model.index(current_row, 0))
            else:
                self._list.setCurrentItem(None)
            self._list.clearSelection()
            if sel_rows and sm is not None:
                sel_flag = QItemSelectionModel.SelectionFlag.Select if _PYSIDE6 else QItemSelectionModel.Select
                selection = QItemSelection()
                start = prev = sel_rows[0]
                for r in sel_rows[1:]:
                    if r == prev + 1:
                        prev = r
                    else:
                        selection.select(model.index(start, 0), model.index(prev, 0))
                        start = prev = r
                selection.select(model.index(start, 0), model.index(prev, 0))
                sm.select(selection, sel_flag)
            self.restore_scroll_position(state['scroll'])
        finally:
            self._list.blockSignals(blocked)

    def _on_item_changed(self, current, _previous):
        if current is None:
            self.asset_selected.emit(None)
            return
        entry = current.data(_USER_ROLE)
        if (entry is not None and hasattr(entry, 'asset_type')
                and entry.asset_type != 'folder'):
            self.asset_selected.emit(entry)

    def _on_item_double_clicked(self, item):
        entry = item.data(_USER_ROLE)
        if entry is None or not hasattr(entry, 'asset_type'):
            return
        if entry.asset_type == 'folder' and entry.folder_path:
            self.folder_navigate_requested.emit(entry.folder_path)
            return
        if getattr(entry, 'locked', False):
            self.unlock_requested.emit()
            return
        self.load_requested.emit(entry)

    def _show_folder_context_menu(self, entry, pos):
        """Folder-specific right-click menu mirroring asset_tree's folder ops.
        Emits *folder_context_op_requested* with the chosen op so the panel can
        sync the nav-tree selection and dispatch to the existing handlers."""
        folder = entry.folder_path
        if not folder or not os.path.isdir(folder):
            return
        is_user_lib = is_writable_library(entry.library)
        is_root = (entry.library is not None and
                   os.path.normcase(os.path.normpath(folder))
                   == os.path.normcase(os.path.normpath(entry.library.root)))
        is_local_anchor = (getattr(entry.library, 'synthetic_local', False)
                           and os.path.normcase(os.path.normpath(os.path.dirname(folder)))
                           == os.path.normcase(os.path.normpath(entry.library.root)))

        menu = QMenu(self._list)
        act_open = menu.addAction('Open Folder')

        act_new_dir_sibling = act_new_subdir = None
        act_rename = act_delete = None
        if is_user_lib:
            menu.addSeparator()
            if not is_root and not is_local_anchor:
                act_new_dir_sibling = menu.addAction('New Directory…')
            act_new_subdir = menu.addAction('New Sub-Directory…')
            menu.addSeparator()
            if not is_local_anchor:
                act_rename = menu.addAction('Rename Directory…')
            if not is_root and not is_local_anchor:
                act_delete = menu.addAction('Delete Directory…')

        # Browse-mode tiles carry a real folder path in read-only libraries too, where the
        # nav tree's type/collection nodes have none — this is their only per-subfolder route.
        num_acts = {}
        if (getattr(entry.library, 'supports_numbered_override', False)
                and not getattr(entry.library, 'numbered_override_root_only', False)):
            menu.addSeparator()
            sub = menu.addMenu('Sequence Detection')
            _skin = active_theme_qss()
            if _skin:
                sub.setStyleSheet(_skin)   # the panel-root skin cascades into the context menu but not into its nested popup
            current = entry.library.numbered_override_mode(folder)
            for mode, label in (('auto',   'Use Browser Default'),
                                ('frames', 'Group as Sequences'),
                                ('files',  'Keep Files Separate')):
                act = sub.addAction(label)
                act.setCheckable(True)
                act.setChecked(mode == current)
                num_acts[act] = mode

        exec_fn = getattr(menu, 'exec', None) or menu.exec_
        action = exec_fn(self._list.mapToGlobal(pos))
        if action is None:
            return
        if action in num_acts:
            self.numbered_files_mode_changed.emit(folder, num_acts[action])
            return
        if action is act_open:
            fs_utils.open_in_file_manager(folder)
            return
        if act_new_subdir is not None and action is act_new_subdir:
            self.folder_context_op_requested.emit(folder, 'new_subdir')
        elif act_new_dir_sibling is not None and action is act_new_dir_sibling:
            self.folder_context_op_requested.emit(folder, 'new_sibling')
        elif act_rename is not None and action is act_rename:
            self.folder_context_op_requested.emit(folder, 'rename')
        elif act_delete is not None and action is act_delete:
            self.folder_context_op_requested.emit(folder, 'delete')

    def _delete_usd_caches(self, usd_cache_paths, usd_single_files):
        failed = []
        total = len(usd_cache_paths)
        with _usd_delete_progress(total, self.window()) as dlg:
            hou.hscript('texcache -c')
            for i, cached in enumerate(usd_cache_paths):
                # A material cache shares its folder with a model cache.
                cache_dir = cached if cached in usd_single_files else os.path.dirname(cached)
                try:
                    move_to_trash(cache_dir)
                except OSError as error:
                    failed.append('{}: {}'.format(cache_dir, error))
                else:
                    if cached not in usd_single_files:
                        self._delete_pack_cards(cached)
                if dlg is not None and total > 1:
                    dlg.setLabelText('Deleting USD caches ({:,}/{:,})…'.format(i + 1, total))
                    dlg.setValue(i + 1)
                    QApplication.processEvents()
        if failed:
            try:
                hou.ui.displayMessage(
                    'Some USD caches could not be moved to Recycle Bin:\n' + '\n'.join(failed),
                    severity=hou.severityType.Warning,
                )
            except Exception:
                pass
        self.usd_cache_deleted.emit()

    def _on_context_menu(self, pos):
        item = self._list.itemAt(pos)
        entry = item.data(_USER_ROLE) if item is not None else None
        if entry is not None and not hasattr(entry, 'asset_type'):
            entry = None

        # Folder tiles route to a folder-specific menu; '..' shows nothing.
        if entry is not None and getattr(entry, 'asset_type', None) == 'folder':
            if entry.name != '..':
                self._show_folder_context_menu(entry, pos)
            return

        # Gather every selected entry (plus the right-clicked one if any) for
        # selection-aware actions. Multi-select → right-click → action hits
        # the whole selection.
        selected_entries = []
        seen_keys = set()
        candidate_items = list(self._list.selectedItems())
        if item is not None and item not in candidate_items:
            candidate_items.append(item)
        for it in candidate_items:
            e = it.data(_USER_ROLE)
            if e is None:
                continue
            if getattr(e, 'asset_type', None) in (None, 'folder'):
                continue
            # Dedup key must distinguish co-located entries that share
            # folder_path. PBR material entries carry 'channels' instead
            # of 'file' (libraries/user.py PBR group block), so a fallback
            # to folder_path alone collapsed every material in the same
            # folder onto a single key — multi-asset move silently dropped
            # all but the first. Tuple of (file, folder, name, type)
            # disambiguates PBR groups (unique by prefix/name) without
            # affecting node_tree / texture entries.
            key = (e.metadata.get('file', ''),
                   e.folder_path, e.name, e.asset_type)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            selected_entries.append(e)

        # Selected user-lib assets (subset of selected_entries) — used by the
        # "New Directory and Move N Assets…" action.
        sel_user_assets = [e for e in selected_entries
                           if is_writable_library(getattr(e, 'library', None))]

        # Is the current grid view showing a user library at all? Probe the
        # whole list — needed for empty-selection right-click on empty area.
        view_has_user = False
        for i in range(self._list.count()):
            e = self._list.item(i).data(_USER_ROLE)
            if is_writable_library(getattr(e, 'library', None)):
                view_has_user = True
                break

        # Bail completely if there's nothing to offer (no entry under cursor,
        # no selection-aware actions applicable, no user-lib view).
        if entry is None and not selected_entries and not view_has_user:
            return

        menu = QMenu(self._list)

        act_new_subdir = None
        act_new_dir_sibling = None
        if sel_user_assets or view_has_user:
            n = len(sel_user_assets)
            if n == 1:
                sib_label = 'New Directory and Move 1 Asset…'
                sub_label = 'New Sub-Directory and Move 1 Asset…'
            elif n > 1:
                sib_label = 'New Directory and Move {} Assets…'.format(n)
                sub_label = 'New Sub-Directory and Move {} Assets…'.format(n)
            else:
                sib_label = 'New Directory…'
                sub_label = 'New Sub-Directory…'
            act_new_dir_sibling = menu.addAction(sib_label)
            act_new_subdir = menu.addAction(sub_label)
            menu.addSeparator()

        # The remaining menu items only make sense when there's an entry under
        # the cursor — they all operate on `entry` or its derivatives.
        act_folder = act_copy = act_copy_rel = act_copy_abs = act_mat_presets = None
        copy_path = ''
        if entry is not None:
            if entry.asset_type in ('material', 'pbr'):
                copy_path = entry.folder_path
            else:
                copy_path = entry.metadata.get('file', entry.folder_path)
            act_folder   = menu.addAction('Open Source Folder')
            act_copy     = menu.addAction('Copy Path')
            act_copy_abs = menu.addAction('Copy Absolute Path')
            if getattr(entry, 'asset_type', None) in ('material', 'node_tree'):
                act_mat_presets = menu.addAction('Presets / Configs…')

        act_favorite = None
        fav_already = []
        fav_missing = []
        if selected_entries:
            for e in selected_entries:
                if getattr(e, '_is_favorite', False):
                    fav_already.append(e)
                else:
                    fav_missing.append(e)
            menu.addSeparator()
            n_total = len(selected_entries)
            if not fav_missing:
                fav_label = ('Remove from Favorites' if n_total == 1
                             else 'Remove {} Assets from Favorites'.format(n_total))
            elif not fav_already:
                fav_label = ('Add to Favorites' if n_total == 1
                             else 'Add {} Assets to Favorites'.format(n_total))
            else:
                fav_label = 'Toggle Favorites ({} of {})'.format(
                    len(fav_already), n_total)
            act_favorite = menu.addAction(fav_label)

        act_delete = None
        # Only what asset_delete_kind can actually delete — a read-only library
        # used to get the action anyway and failed after the confirm dialog.
        deletable_entries = [e for e in selected_entries if asset_delete_kind(e)]
        if deletable_entries:
            menu.addSeparator()
            if len(deletable_entries) == 1:
                del_label = 'Delete Folder…' if getattr(deletable_entries[0], 'asset_type', None) == 'folder' else 'Delete Asset…'
                act_delete = menu.addAction(del_label)
            else:
                has_folder = any(getattr(e, 'asset_type', None) == 'folder' for e in deletable_entries)
                term = 'Items' if has_folder else 'Assets'
                act_delete = menu.addAction(
                    'Delete {} {}…'.format(len(deletable_entries), term))

        # Convert FBX to USD action for writable FBX assets
        def _entry_has_fbx(e):
            if not is_writable_library(getattr(e, 'library', None)):
                return False
            md = getattr(e, 'metadata', None) or {}
            f = md.get('file', '')
            if f and f.lower().endswith('.fbx') and os.path.isfile(f):
                return True
            folder = getattr(e, 'folder_path', None) or ''
            if folder and os.path.isdir(folder):
                try:
                    for name in os.listdir(folder):
                        if name.lower().endswith('.fbx'):
                            full = os.path.join(folder, name)
                            if os.path.isfile(full):
                                return True
                except OSError:
                    pass
            return False

        fbx_entries = [e for e in selected_entries if _entry_has_fbx(e)]
        act_convert_usd = None
        if fbx_entries:
            menu.addSeparator()
            fbx_lbl = 'Convert to USD' if len(fbx_entries) == 1 else f'Convert {len(fbx_entries)} Assets to USD'
            act_convert_usd = menu.addAction(fbx_lbl)

        act_clear_cache = None
        act_make_offline = None

        def _is_nas_cache(e):
            ce = getattr(getattr(e, 'library', None), '_cache_enabled', None)
            return bool(ce and ce())
        # cloud placeholders can be pulled but not evicted (no cross-platform API), so only NAS gets "online-only"
        def _is_remote_backed(e):
            rb = getattr(getattr(e, 'library', None), '_remote_backed', None)
            return bool(rb and rb())
        offline_entries = [e for e in selected_entries if _is_remote_backed(e)]
        cache_clear_entries = [e for e in offline_entries if _is_nas_cache(e)]
        if cache_clear_entries:
            menu.addSeparator()
            cc_label = ('Make Online-only' if len(cache_clear_entries) == 1
                        else 'Make {} Assets Online-only'.format(len(cache_clear_entries)))
            act_clear_cache = menu.addAction(cc_label)

        thumb_entries = []
        thumb_seen = set()
        for it in candidate_items:
            e = it.data(_USER_ROLE)
            if e is None:
                continue
            at = getattr(e, 'asset_type', None)
            # vars models render via the plant path, which the geo-thumb
            # pipeline can't bake — exclude them like plants
            if (at in ('model', 'hdri', 'node_tree', 'material', 'pbr', 'texture', 'atlas')
                    and not e.uses_plant_geo()):
                # full identity tuple — a bare (file or folder) collapses co-located
                # PBR materials (see KNOWN_ISSUES)
                key = ((e.metadata or {}).get('file', ''), e.folder_path, e.name, at)
            else:
                continue
            if key in thumb_seen:
                continue
            thumb_seen.add(key)
            thumb_entries.append(e)

        act_thumb = None
        act_set_thumb = None
        if thumb_entries:
            menu.addSeparator()
            label = ('Generate Thumbnail' if len(thumb_entries) == 1
                     else 'Generate {} Thumbnails'.format(len(thumb_entries)))
            act_thumb = menu.addAction(label)
            # Single asset only; materials key on renderer+cache_key, so skip them.
            if len(thumb_entries) == 1:
                e = thumb_entries[0]
                at = getattr(e, 'asset_type', None)
                md = e.metadata or {}
                is_geo_tree = at == 'node_tree' and not md.get('node_tree_meta', {}).get('renderer')
                has_source = bool(md.get('file') or (md.get('channels') or {}).get('basecolor'))
                if has_source and (at in ('model', 'hdri', 'texture', 'atlas') or is_geo_tree):
                    act_set_thumb = menu.addAction('Set Thumbnail…')

        # Generated-thumbnail entries: those whose preview_path lives under
        # a generated preview cache. Offer "Open Thumbnail Folder" + "Delete".
        gen_thumb_entries = []
        gen_seen = set()
        from .hdri_preview import is_generated_preview
        for it in candidate_items:
            e = it.data(_USER_ROLE)
            if e is None:
                continue
            pp = getattr(e, 'preview_path', None)
            if not pp or not os.path.isfile(pp):
                continue
            if not is_generated_preview(pp, self._cache_root):
                continue
            key = os.path.normpath(pp)
            if key in gen_seen:
                continue
            gen_seen.add(key)
            gen_thumb_entries.append(e)

        act_open_thumb_dir = None
        act_delete_thumb   = None
        if gen_thumb_entries:
            menu.addSeparator()
            act_open_thumb_dir = menu.addAction('Open Thumbnail Folder')
            del_label = ('Delete Thumbnail' if len(gen_thumb_entries) == 1
                         else 'Delete {} Thumbnails'.format(len(gen_thumb_entries)))
            act_delete_thumb = menu.addAction(del_label)

        # USD bake cache: each asset type has its own cache-path rule.
        # Every variant writes to ``<base>/usd/<stem>/<stem>.usd`` plus
        # sidecars (payload/geo/mtl/thumbnail), so the whole `<stem>`
        # subfolder is the deletion unit.
        usd_cache_paths = []
        usd_seen = set()
        usd_single_files = set()   # material bakes: one file, no sidecar folder to nuke
        try:
            from . import usd_baker
        except Exception:
            usd_baker = None

        for it in candidate_items:
            e = it.data(_USER_ROLE)
            if e is None or usd_baker is None:
                continue
            # Collect every existing cache for this entry across BOTH candidate
            # roots — survives `_usd_cache_to_hip` toggles and Save-As, and
            # one Delete-USD-Cache click cleans up duplicates.
            try:
                md = e.metadata or {}
                atype = getattr(e, 'asset_type', None)
                lods = md.get('lods', [])
                # gltf packs every LOD in one file, so its `lods` entries carry
                # no `fbx` — that's a single-file (model-layout) cache.
                lods_multifile = len(lods) > 1 and any(l.get('fbx') for l in lods)
                # Mirror AssetLoader._load: a 'plant' with a single source file
                # (no vars/usd_vars) and every 'atlas' bake through the *model*
                # path, so their caches use the model layout, not the plant one.
                # Keying discovery off asset_type alone orphans those caches.
                if atype == 'plant' and md.get('usd_vars'):
                    continue  # usd plants reference USD directly — no bake cache
                if md.get('vars'):
                    bake_style = 'plant'
                elif atype in ('model', 'atlas') or (atype == 'plant' and md.get('file')):
                    bake_style = 'model'
                elif atype == 'material':
                    bake_style = 'material'   # standalone gallery-material bake
                else:
                    continue
                if bake_style in ('plant', 'material'):
                    src_dir = e.folder_path or ''
                elif lods_multifile:
                    src_dir = os.path.dirname(lods[0].get('fbx', '') or '')
                else:
                    src_dir = os.path.dirname(md.get('file', '') or '')
                for root in self._candidate_cache_roots(src_dir):
                    if bake_style == 'material':
                        for _c in usd_baker.material_cache_candidates(
                                root, e.name, usd_baker.material_identity(
                                    getattr(e.library, 'name', ''), e.folder_path)):
                            _key = os.path.normpath(_c)
                            if os.path.isfile(_c) and _key not in usd_seen:
                                usd_seen.add(_key)
                                usd_cache_paths.append(_c)
                                usd_single_files.add(_c)
                        continue
                    elif bake_style == 'plant':
                        cand = usd_baker.any_plant_cache(
                            e.folder_path, e.name, cache_root=root)
                    elif lods_multifile:
                        # Shared-stem cache (all LODs baked together via
                        # cache_path_for_lods) AND per-LOD caches (created
                        # when a specific LOD was selected at load time,
                        # which narrows lods_abs to one entry and falls
                        # through to cache_path_for — keeping the _LODN
                        # suffix in the stem rather than stripping it).
                        _cands = []
                        shared = usd_baker.any_lods_cache(lods, cache_root=root)
                        if shared and os.path.isfile(shared):
                            _cands.append(shared)
                        for _lod in lods:
                            _lod_src = _lod.get('fbx', '')
                            if _lod_src:
                                per = usd_baker.any_model_cache(
                                    _lod_src, cache_root=root)
                                if per and os.path.isfile(per):
                                    _cands.append(per)
                        for _c in _cands:
                            _key = os.path.normpath(_c)
                            if _key not in usd_seen:
                                usd_seen.add(_key)
                                usd_cache_paths.append(_c)
                        continue
                    else:
                        src = md.get('file', '')
                        cand = (usd_baker.any_model_cache(src, cache_root=root)
                                if src else None)
                    if not cand or not os.path.isfile(cand):
                        continue
                    key = os.path.normpath(cand)
                    if key in usd_seen:
                        continue
                    usd_seen.add(key)
                    usd_cache_paths.append(cand)
                    if bake_style == 'material':
                        usd_single_files.add(cand)
            except Exception:
                continue

        act_delete_usd = None
        if usd_cache_paths:
            menu.addSeparator()
            usd_label = ('Delete USD Cache' if len(usd_cache_paths) == 1
                         else 'Delete {} USD Caches'.format(len(usd_cache_paths)))
            act_delete_usd = menu.addAction(usd_label)

        if menu.isEmpty():
            return
        exec_fn = getattr(menu, 'exec', None) or menu.exec_
        action = exec_fn(self._list.mapToGlobal(pos))

        if action is None:
            return
        if act_new_subdir is not None and action == act_new_subdir:
            self.new_directory_requested.emit(sel_user_assets, 0)
        elif act_new_dir_sibling is not None and action == act_new_dir_sibling:
            self.new_directory_requested.emit(sel_user_assets, 1)
        elif act_folder is not None and action == act_folder:
            folder = os.path.normpath(entry.folder_path)
            if not os.path.isdir(folder):
                # online-only asset: the local cache folder doesn't exist yet —
                # the source lives on the remote, open that instead
                try:
                    remote = entry.library.to_remote_path(folder)
                except Exception:
                    remote = None
                if remote and os.path.isdir(remote):
                    folder = os.path.normpath(remote)
            fs_utils.open_in_file_manager(folder)
        elif act_copy is not None and (action == act_copy or action == act_copy_rel):
            from .library_folder_dialog import relativize_path_to_library_var
            var_path = self._relativize_fn(copy_path) if hasattr(self, '_relativize_fn') and self._relativize_fn else relativize_path_to_library_var(copy_path)
            if not var_path.startswith('$'):
                rel = relativize_path_to_library_var(copy_path)
                if rel.startswith('$'):
                    var_path = rel
            QGuiApplication.clipboard().setText(var_path.replace('\\', '/'))
            try:
                import hou
                if hasattr(hou, 'ui') and hasattr(hou.ui, 'setStatusMessage'):
                    hou.ui.setStatusMessage(f'Copied: {var_path}', hou.severityType.Message)
            except Exception:
                pass
        elif act_copy_abs is not None and action == act_copy_abs:
            abs_p = os.path.normpath(copy_path).replace('\\', '/')
            QGuiApplication.clipboard().setText(abs_p)
            try:
                import hou
                if hasattr(hou, 'ui') and hasattr(hou.ui, 'setStatusMessage'):
                    hou.ui.setStatusMessage(f'Copied: {abs_p}', hou.severityType.Message)
            except Exception:
                pass
        elif act_favorite is not None and action == act_favorite:
            self.favorite_toggle_requested.emit(list(selected_entries))
        elif act_delete is not None and action == act_delete:
            self.asset_delete_requested.emit(deletable_entries)
        elif act_make_offline is not None and action == act_make_offline:
            self.cache_hydrate_requested.emit(offline_entries)
        elif act_clear_cache is not None and action == act_clear_cache:
            self.cache_clear_requested.emit(cache_clear_entries)
        elif act_thumb is not None and action == act_thumb:
            self.thumbnail_generate_requested.emit(thumb_entries)
        elif act_set_thumb is not None and action == act_set_thumb:
            self.thumbnail_set_requested.emit(thumb_entries[0])
        elif act_open_thumb_dir is not None and action == act_open_thumb_dir:
            fs_utils.open_in_file_manager(os.path.dirname(os.path.normpath(
                gen_thumb_entries[0].preview_path)))
        elif act_delete_thumb is not None and action == act_delete_thumb:
            self.thumbnail_delete_requested.emit(gen_thumb_entries)
        elif act_delete_usd is not None and action == act_delete_usd:
            self._delete_usd_caches(usd_cache_paths, usd_single_files)
        elif act_convert_usd is not None and action == act_convert_usd:
            self.convert_fbx_requested.emit(fbx_entries)
        elif act_mat_presets is not None and action == act_mat_presets:
            self.material_presets_requested.emit(entry)


if __name__ == '__main__':
    assert 'unreachable' in _cache_stuck_reason(False, ['x.exr'], 'hdri')
    assert 'UDIM' in _cache_stuck_reason(True, ['t_<UDIM>.exr'], 'material')
    assert 'sequence' in _cache_stuck_reason(True, ['f.$F4.exr'], 'hdri')
    assert 'referenced' in _cache_stuck_reason(True, ['a.usdc'], 'model')
    assert 'referenced' in _cache_stuck_reason(True, [], 'node_tree')
    assert 'first load' in _cache_stuck_reason(True, ['$FAB_LIBRARY_ROOT/t.png'], 'texture')
    assert 'first load' in _cache_stuck_reason(True, [], 'material')
    print('ok')

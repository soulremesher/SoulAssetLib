"""Native SoulAssetLib Poly Haven mini-library catalog browser."""
from collections import OrderedDict
import http.client
import os
from pathlib import Path
import threading
import time
import webbrowser

try:
    from PySide6 import QtCore, QtGui, QtWidgets
    _QT6 = True
except ImportError:
    from PySide2 import QtCore, QtGui, QtWidgets
    _QT6 = False

from . import polyhaven as ph
from .theme import theme, active_theme_qss, _derive_native_tokens
from .ui_helpers import micro_hdr, sep, scaled_font
from soul_ui_theme import theme_qcolor

_ACTIVE = set()  # QThreads outlive a panel destroyed during a blocking network read.

if _QT6:
    _ROLE_USER = QtCore.Qt.ItemDataRole.UserRole
    _ROLE_DISP = QtCore.Qt.ItemDataRole.DisplayRole
    _ROLE_DECOR = QtCore.Qt.ItemDataRole.DecorationRole
    _ROLE_TOOLTIP = QtCore.Qt.ItemDataRole.ToolTipRole
    _ICON_MODE = QtWidgets.QListView.ViewMode.IconMode
    _LIST_STATIC = QtWidgets.QListView.Movement.Static
    _LIST_ADJUST = QtWidgets.QListView.ResizeMode.Adjust
    _BATCHED = QtWidgets.QListView.LayoutMode.Batched
    _HORIZ = QtCore.Qt.Orientation.Horizontal
    _QUEUED = QtCore.Qt.ConnectionType.QueuedConnection
    _KEEP_AR = QtCore.Qt.AspectRatioMode.KeepAspectRatio
    _SMOOTH = QtCore.Qt.TransformationMode.SmoothTransformation
    _AA = QtGui.QPainter.RenderHint.Antialiasing
    _SMOOTH_PIX = QtGui.QPainter.RenderHint.SmoothPixmapTransform
    _NO_PEN = QtCore.Qt.PenStyle.NoPen
    _NO_BRUSH = QtCore.Qt.BrushStyle.NoBrush
    _NO_FRAME = QtWidgets.QFrame.Shape.NoFrame
    _ALIGN_L = QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter
    _ALIGN_R = QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter
    _ALIGN_C = QtCore.Qt.AlignmentFlag.AlignCenter
    _ELIDE_R = QtCore.Qt.TextElideMode.ElideRight
    _STATE_SEL = QtWidgets.QStyle.StateFlag.State_Selected
    _STATE_OVER = QtWidgets.QStyle.StateFlag.State_MouseOver
    _CTX_CUSTOM = QtCore.Qt.ContextMenuPolicy.CustomContextMenu
    _SCROLL_OFF = QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    _SCROLL_AS_NEEDED = QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded
    _SP_EXP = QtWidgets.QSizePolicy.Policy.Expanding
    _SP_PREF = QtWidgets.QSizePolicy.Policy.Preferred
    _SP_IGN = QtWidgets.QSizePolicy.Policy.Ignored
    _HAND_CURSOR = QtCore.Qt.CursorShape.PointingHandCursor
    _INTERSECT_CLIP = QtCore.Qt.ClipOperation.IntersectClip
    _NO_DRAG_DROP = QtWidgets.QAbstractItemView.DragDropMode.NoDragDrop
    _BTN_BACK = QtCore.Qt.MouseButton.BackButton
    _BTN_FWD = QtCore.Qt.MouseButton.ForwardButton
else:
    _ROLE_USER = QtCore.Qt.UserRole
    _ROLE_DISP = QtCore.Qt.DisplayRole
    _ROLE_DECOR = QtCore.Qt.DecorationRole
    _ROLE_TOOLTIP = QtCore.Qt.ToolTipRole
    _ICON_MODE = QtWidgets.QListView.IconMode
    _LIST_STATIC = QtWidgets.QListView.Static
    _LIST_ADJUST = QtWidgets.QListView.Adjust
    _BATCHED = QtWidgets.QListView.Batched
    _HORIZ = QtCore.Qt.Horizontal
    _QUEUED = QtCore.Qt.QueuedConnection
    _KEEP_AR = QtCore.Qt.KeepAspectRatio
    _SMOOTH = QtCore.Qt.SmoothTransformation
    _AA = QtGui.QPainter.Antialiasing
    _SMOOTH_PIX = QtGui.QPainter.SmoothPixmapTransform
    _NO_PEN = QtCore.Qt.NoPen
    _NO_BRUSH = QtCore.Qt.NoBrush
    _NO_FRAME = QtWidgets.QFrame.NoFrame
    _ALIGN_L = QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter
    _ALIGN_R = QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter
    _ALIGN_C = QtCore.Qt.AlignCenter
    _ELIDE_R = QtCore.Qt.ElideRight
    _STATE_SEL = QtWidgets.QStyle.State_Selected
    _STATE_OVER = QtWidgets.QStyle.State_MouseOver
    _CTX_CUSTOM = QtCore.Qt.CustomContextMenu
    _SCROLL_OFF = QtCore.Qt.ScrollBarAlwaysOff
    _SCROLL_AS_NEEDED = QtCore.Qt.ScrollBarAsNeeded
    _SP_EXP = QtWidgets.QSizePolicy.Expanding
    _SP_PREF = QtWidgets.QSizePolicy.Preferred
    _SP_IGN = QtWidgets.QSizePolicy.Ignored
    _HAND_CURSOR = QtCore.Qt.PointingHandCursor
    _INTERSECT_CLIP = QtCore.Qt.IntersectClip
    _NO_DRAG_DROP = QtWidgets.QAbstractItemView.NoDragDrop
    _BTN_BACK = QtCore.Qt.BackButton
    _BTN_FWD = QtCore.Qt.ForwardButton

_TYPE_LABELS = {0: 'HDRI', 1: 'MAT', 2: 'MODEL'}
_TYPE_FULL_NAMES = {0: 'HDRI Environment', 1: 'PBR Texture', 2: '3D Model'}
_TYPE_COLORS = {
    0: QtGui.QColor(72, 146, 214),
    1: QtGui.QColor(118, 178, 96),
    2: QtGui.QColor(224, 134, 52),
}
_SMART_DEFAULTS = {
    0: ('4K', ('EXR', 'HDR')),
    1: ('4K', ('EXR preferred', 'JPG preferred', 'PNG preferred')),
    2: ('4K', ('BLEND', 'GLTF', 'USD', 'FBX')),
}

_HOVER_SCALE_MAX = 0.04  # Subtle unified 4% zoom on card thumbnails (matches main grid)
_ANIM_INTERVAL = 16
_ANIM_IN_STEP = 0.14
_ANIM_OUT_STEP = 0.10


def _polyhaven_cache_dir() -> Path:
    """Return persistent writable cache folder for Poly Haven catalog & previews."""
    try:
        loc_enum = (QtCore.QStandardPaths.StandardLocation.CacheLocation
                    if _QT6 else QtCore.QStandardPaths.CacheLocation)
        base = QtCore.QStandardPaths.writableLocation(loc_enum)
        if base:
            return Path(base) / 'SoulAssetLib' / 'polyhaven'
    except Exception:
        pass
    import tempfile
    return Path(tempfile.gettempdir()) / 'SoulAssetLib' / 'polyhaven'


def _format_res(info: dict) -> str:
    mr = info.get('max_resolution')
    if isinstance(mr, (list, tuple)) and mr:
        mx = max((int(v) for v in mr if isinstance(v, (int, float))), default=0)
        return f'{mx // 1000}K' if mx >= 1000 else (f'{mx}px' if mx > 0 else '')
    return ''


def _grid_well_color(view) -> QtGui.QColor:
    if getattr(theme, 'grid_panel_bg', None):
        col = theme_qcolor(theme.grid_panel_bg)
        if col.isValid():
            return col
    if view is not None:
        vp = view.viewport()
        if vp is not None:
            return vp.palette().color(vp.backgroundRole())
    return QtGui.QColor(theme.window_bg)


class Job(QtCore.QThread):
    result = QtCore.Signal(object)
    failed = QtCore.Signal(str)
    progress = QtCore.Signal(object, object, str)

    def __init__(self, task):
        super().__init__()
        self.cancel = threading.Event()
        self.task = task
        self._last_progress = 0

    def report(self, current, total, name):
        now = time.monotonic()
        if now - self._last_progress > 0.1 or current == total:
            self._last_progress = now
            self.progress.emit(current, total, name)

    def run(self):
        try:
            value = self.task(ph.Client(self.cancel), self.report)
            self.result.emit(value)
        except ph.Cancelled as exc:
            self.failed.emit(str(exc))
        except Exception as exc:
            self.failed.emit(str(exc) or type(exc).__name__)


class _ThumbFetchTask(QtCore.QRunnable):
    def __init__(self, loader):
        super().__init__()
        self.setAutoDelete(True)
        self._loader = loader

    def run(self):
        self._loader._worker_loop()


class _PolyHavenThumbLoader(QtCore.QObject):
    """Viewport-prioritized LIFO async CDN thumbnail downloader + disk cache."""

    batch_ready = QtCore.Signal(list)  # [(generation, row, slug, edge, QImage)]
    _arm_flush_signal = QtCore.Signal()

    def __init__(self, thumbs_dir: Path, parent=None):
        super().__init__(parent)
        self._thumbs_dir = Path(thumbs_dir)
        self._cancel = threading.Event()
        self._pool = QtCore.QThreadPool(self)
        self._pool.setMaxThreadCount(8)
        self._lock = threading.Lock()
        self._stack = []
        self._in_flight = set()
        self._failed = set()
        self._ready = []
        self._active_workers = 0
        self._generation = 0
        self._flush_scheduled = False
        self._flush_timer = QtCore.QTimer(self)
        self._flush_timer.setSingleShot(True)
        self._flush_timer.setInterval(16)
        self._flush_timer.timeout.connect(self._flush)
        self._arm_flush_signal.connect(self._arm_flush_timer, _QUEUED)
        self._tls = threading.local()

    def set_generation(self, generation: int):
        with self._lock:
            self._generation = generation
            self._stack.clear()
            self._in_flight.clear()
            self._ready.clear()
            self._flush_scheduled = False

    def request(self, generation: int, row: int, slug: str, info: dict, edge: int):
        if not slug or self._cancel.is_set():
            return
        req_key = (slug, int(edge))
        with self._lock:
            if generation != self._generation or req_key in self._in_flight or slug in self._failed:
                return
            self._in_flight.add(req_key)
            self._stack.append((generation, row, slug, info, int(edge)))
            need_worker = self._active_workers < self._pool.maxThreadCount()
            if need_worker:
                self._active_workers += 1
        if need_worker:
            self._pool.start(_ThumbFetchTask(self))

    def resume(self):
        self._cancel.clear()

    def shutdown(self):
        self._cancel.set()
        with self._lock:
            self._stack.clear()
            self._ready.clear()
        self._flush_timer.stop()
        try:
            self._pool.waitForDone(1500)
        except Exception:
            pass

    def _client(self):
        cli = getattr(self._tls, 'client', None)
        if cli is None:
            cli = ph.Client(self._cancel)
            self._tls.client = cli
        return cli

    def _fetch_bytes_keepalive(self, url: str) -> bytes:
        parsed = ph.urlparse(url)
        host = parsed.hostname or 'cdn.polyhaven.com'
        path = parsed.path + (('?' + parsed.query) if parsed.query else '')
        conns = getattr(self._tls, 'conns', None)
        if conns is None:
            conns = {}
            self._tls.conns = conns
        headers = {'User-Agent': 'SoulAssetLib', 'Connection': 'keep-alive'}
        for attempt in range(2):
            if self._cancel.is_set():
                raise ph.Cancelled('Cancelled')
            conn = conns.get(host)
            try:
                if conn is None:
                    conn = http.client.HTTPSConnection(host, timeout=15)
                    conns[host] = conn
                conn.request('GET', path, headers=headers)
                resp = conn.getresponse()
                raw = resp.read(2 * 1024 * 1024 + 1)
                if 300 <= resp.status < 400:
                    loc = resp.getheader('Location', '')
                    if loc:
                        return self._client().read_bytes(ph.checked_url(loc), max_bytes=2 * 1024 * 1024)
                if resp.status == 200 and len(raw) <= 2 * 1024 * 1024:
                    return raw
                if resp.status not in (429, 500, 502, 503, 504):
                    raise RuntimeError('HTTP {}'.format(resp.status))
            except Exception:
                try:
                    if conn is not None:
                        conn.close()
                except Exception:
                    pass
                conns.pop(host, None)
                conn = None
                if attempt == 1:
                    return self._client().read_bytes(url, max_bytes=2 * 1024 * 1024)
        return self._client().read_bytes(url, max_bytes=2 * 1024 * 1024)

    def _arm_flush_timer(self):
        if not self._flush_timer.isActive() and not self._cancel.is_set():
            self._flush_timer.start()

    def _flush(self):
        with self._lock:
            self._flush_scheduled = False
            batch = list(self._ready)
            self._ready.clear()
        if batch and not self._cancel.is_set():
            self.batch_ready.emit(batch)

    @staticmethod
    def _decode_bytes(raw: bytes):
        img = QtGui.QImage.fromData(raw)
        if not img.isNull():
            return img
        try:
            import OpenImageIO as oiio
            import tempfile
            fd, tmp_p = tempfile.mkstemp(suffix='.img')
            try:
                os.write(fd, raw)
            finally:
                os.close(fd)
            try:
                buf = oiio.ImageBuf(tmp_p)
                if not buf.has_error:
                    tmp_png = tmp_p + '.png'
                    if buf.write(tmp_png):
                        img = QtGui.QImage(tmp_png)
                        if os.path.isfile(tmp_png):
                            os.remove(tmp_png)
                        if not img.isNull():
                            return img
            finally:
                if os.path.isfile(tmp_p):
                    os.remove(tmp_p)
        except Exception:
            pass
        return None

    def _disk_cache_path(self, slug: str, size: int = 256) -> Path:
        if size <= 256:
            return self._thumbs_dir / (slug + '.png')
        return self._thumbs_dir / f'{slug}_{int(size)}.png'

    def _fetch_one(self, slug: str, info: dict, edge: int, fetch_size: int = 256):
        if self._cancel.is_set():
            return None
        kind = info.get('type') if isinstance(info, dict) else None
        prefer_png = kind in (1, 2)
        img = None
        cands = (
            [self._disk_cache_path(slug, fetch_size), self._thumbs_dir / (slug + '_256.jpg')]
            if fetch_size > 256
            else [self._disk_cache_path(slug, 256), self._thumbs_dir / (slug + '_256.jpg')]
        )
        for cand in cands:
            if cand.is_file():
                try:
                    if cand.stat().st_size > 128:
                        loaded = QtGui.QImage(str(cand))
                        if not loaded.isNull():
                            # Both Materials (type 1) and Models (type 2) ship transparent PNGs on CDN;
                            # re-fetch stale opaque JPG caches or non-alpha PNGs once.
                            if prefer_png and (cand.suffix.lower() != '.png' or not loaded.hasAlphaChannel()):
                                continue
                            img = loaded
                            break
                except OSError:
                    pass
        if img is None:
            try:
                first_fmt = 'png' if prefer_png else 'jpg'
                fallback_fmt = 'jpg' if prefer_png else 'png'
                url = ph.thumbnail_url(slug, info, size=fetch_size, fmt=first_fmt)
                raw = self._fetch_bytes_keepalive(url)
                img = self._decode_bytes(raw)
                if img is None or img.isNull():
                    url_fb = ph.thumbnail_url(slug, info, size=fetch_size, fmt=fallback_fmt)
                    raw = self._fetch_bytes_keepalive(url_fb)
                    img = self._decode_bytes(raw)
                if img is None or img.isNull():
                    return None
                try:
                    disk_path = self._disk_cache_path(slug, fetch_size)
                    self._thumbs_dir.mkdir(parents=True, exist_ok=True)
                    tmp_path = disk_path.with_name(disk_path.name + '.tmp.png')
                    img.save(str(tmp_path), 'PNG')
                    os.replace(str(tmp_path), str(disk_path))
                except OSError:
                    pass
            except Exception:
                return None

        target = max(110, min(512, int(edge)))
        if max(img.width(), img.height()) > target:
            img = img.scaled(target, target, _KEEP_AR, _SMOOTH)
        return img

    def _worker_loop(self):
        while not self._cancel.is_set():
            with self._lock:
                if not self._stack:
                    self._active_workers = max(0, self._active_workers - 1)
                    return
                generation, row, slug, info, edge = self._stack.pop()
                if generation != self._generation:
                    self._in_flight.discard((slug, edge))
                    continue

            img = self._fetch_one(slug, info, edge, fetch_size=256)
            should_arm = False
            with self._lock:
                self._in_flight.discard((slug, edge))
                if img is None:
                    self._failed.add(slug)
                elif generation == self._generation and not self._cancel.is_set():
                    self._ready.append((generation, row, slug, edge, img))
                    if not self._flush_scheduled:
                        self._flush_scheduled = True
                        should_arm = True
            if should_arm:
                self._arm_flush_signal.emit()


class _CategoryRowDelegate(QtWidgets.QStyledItemDelegate):
    """Matches SoulAssetLib AssetNavTree row density and unified contrast."""

    def sizeHint(self, option, index):
        s = super().sizeHint(option, index)
        row_h = theme.nav_lib_row_h if not index.parent().isValid() else theme.nav_row_h
        s.setHeight(max(s.height(), row_h))
        return s

    def paint(self, painter, option, index):
        opt = QtWidgets.QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        tree = self.parent()
        is_sel = bool(option.state & _STATE_SEL)
        if isinstance(tree, QtWidgets.QTreeWidget) and not is_sel:
            sm = tree.selectionModel()
            if sm is not None:
                is_sel = sm.isRowSelected(index.row(), index.parent())
        if is_sel:
            tc = getattr(theme, 'text_on_accent_soft', theme.text_primary)
        elif index.column() == 1:
            tc = theme.text_muted
        else:
            tc = theme.text_primary
        painter.save()
        r = QtCore.QRect(opt.rect).adjusted(4, 0, -6, 0)
        if opt.icon is not None and not opt.icon.isNull() and index.column() == 0:
            ico_sz = 16
            iy = r.center().y() - ico_sz // 2
            opt.icon.paint(painter, r.left(), iy, ico_sz, ico_sz)
            r.setLeft(r.left() + ico_sz + 5)
        if opt.text:
            painter.setFont(opt.font)
            painter.setPen(theme_qcolor(tc))
            align = _ALIGN_R if index.column() == 1 else _ALIGN_L
            elided = painter.fontMetrics().elidedText(opt.text, _ELIDE_R, max(0, r.width()))
            painter.drawText(r, align, elided)
        painter.restore()


class CategoryTreeWidget(QtWidgets.QTreeWidget):
    """Unified SoulAssetLib-styled hierarchical navigation tree: Type > Category > Subcategory."""

    _COL_NAME = 0
    _COL_COUNT = 1

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setHeaderHidden(True)
        self.setColumnCount(2)
        self.setIndentation(theme.nav_indent)
        self.setItemDelegate(_CategoryRowDelegate(self))
        self.setMinimumWidth(195)
        self.setMaximumWidth(285)
        self.setUniformRowHeights(True)
        self.setDragEnabled(False)
        self.setAcceptDrops(False)
        self.setDragDropMode(_NO_DRAG_DROP)
        self._widest_count = ''
        hdr = self.header()
        if _QT6:
            hdr.setStretchLastSection(False)
            hdr.setSectionResizeMode(self._COL_NAME, QtWidgets.QHeaderView.ResizeMode.Stretch)
            hdr.setSectionResizeMode(self._COL_COUNT, QtWidgets.QHeaderView.ResizeMode.Fixed)
        else:
            hdr.setStretchLastSection(False)
            hdr.setSectionResizeMode(self._COL_NAME, QtWidgets.QHeaderView.Stretch)
            hdr.setSectionResizeMode(self._COL_COUNT, QtWidgets.QHeaderView.Fixed)
        self.setColumnWidth(self._COL_COUNT, 52)
        well = getattr(theme, 'nav_panel_bg', None) or theme.surface_canvas
        self.setStyleSheet(
            f'QTreeWidget {{ background: {well}; color: {theme.text_primary};'
            f' border: 1px solid {theme.border_subtle}; border-radius: {theme.radius_lg};'
            f' padding: 4px; outline: none; }}'
            'QTreeView::branch, QTreeView::item { background: transparent; border: none; }'
            'QTreeView::branch:hover, QTreeView::item:hover { background: transparent; }'
            'QTreeView::branch:selected, QTreeView::item:selected, '
            'QTreeView::branch:selected:hover, QTreeView::item:selected:hover '
            '{ background: transparent; }'
        )

    def size_count_column(self, widest_text: str):
        self._widest_count = widest_text or ''
        if self._widest_count:
            w = self.fontMetrics().horizontalAdvance(self._widest_count) + theme.gap_lg
            self.setColumnWidth(self._COL_COUNT, max(44, w))
        else:
            self.setColumnWidth(self._COL_COUNT, 0)

    def snapshot_expansion(self) -> set:
        expanded = set()

        def _walk(parent_item):
            for i in range(parent_item.childCount()):
                child = parent_item.child(i)
                if child.isExpanded():
                    key = child.data(0, _ROLE_USER)
                    if key is not None:
                        expanded.add(key)
                _walk(child)

        _walk(self.invisibleRootItem())
        return expanded

    def drawRow(self, painter, option, index):
        is_root = not index.parent().isValid()
        gutter = theme.nav_group_gap if is_root else 0
        row_rect = option.rect.adjusted(0, gutter, 0, 0) if gutter else option.rect
        well = getattr(theme, 'nav_panel_bg', None) or theme.surface_canvas
        painter.fillRect(option.rect, theme_qcolor(well))

        sm = self.selectionModel()
        is_sel = bool(option.state & _STATE_SEL) or (
            sm is not None and sm.isRowSelected(index.row(), index.parent())
        )
        if is_sel:
            painter.save()
            painter.setRenderHint(_AA, True)
            pill = QtCore.QRectF(row_rect).adjusted(4.0, 1.5, -4.0, -1.5)
            painter.setBrush(QtGui.QBrush(theme_qcolor(theme.accent_soft)))
            painter.setPen(QtGui.QPen(theme_qcolor(theme.accent_border_soft), 1.0))
            painter.drawRoundedRect(pill, 7.0, 7.0)
            painter.restore()

        col0_rect = self.visualRect(index.siblingAtColumn(0))
        branch_w = max(0, col0_rect.left() - row_rect.left())
        if branch_w > 0:
            self.drawBranches(
                painter,
                QtCore.QRect(row_rect.left(), row_rect.top(), branch_w, row_rect.height()),
                index,
            )

        delegate = self.itemDelegate()
        for c in range(self.columnCount()):
            col_idx = index.siblingAtColumn(c)
            col_rect = self.visualRect(col_idx)
            if col_rect.isValid() and col_rect.width() > 0:
                cell_opt = QtWidgets.QStyleOptionViewItem(option)
                cell_opt.rect = QtCore.QRect(col_rect.left(), row_rect.top(), col_rect.width(), row_rect.height())
                delegate.paint(painter, cell_opt, col_idx)

        if is_root and index.row() > 0:
            painter.save()
            painter.setPen(QtGui.QPen(theme_qcolor(theme.nav_group_divider), 1))
            y = option.rect.top() + gutter // 2
            x0 = option.rect.left() + theme.nav_indent - theme.nav_chevron_gap - 3
            painter.drawLine(x0, y, option.rect.right(), y)
            painter.restore()

    def drawBranches(self, painter, rect, index):
        item = self.itemFromIndex(index)
        if item is None or item.childCount() == 0:
            return
        painter.save()
        painter.setRenderHint(_AA, True)
        painter.setPen(_NO_PEN)
        painter.setBrush(QtGui.QBrush(theme_qcolor(theme.text_muted)))
        cx = rect.right() - theme.nav_chevron_gap
        cy = rect.center().y()
        if item.isExpanded():
            tri = [
                QtCore.QPointF(cx - 3.5, cy - 2),
                QtCore.QPointF(cx + 3.5, cy - 2),
                QtCore.QPointF(cx, cy + 3),
            ]
        else:
            tri = [
                QtCore.QPointF(cx - 2, cy - 3.5),
                QtCore.QPointF(cx - 2, cy + 3.5),
                QtCore.QPointF(cx + 3, cy),
            ]
        painter.drawPolygon(QtGui.QPolygonF(tri))
        painter.restore()


class _PolyHavenCatalogModel(QtCore.QAbstractListModel):
    """Virtualized grid model with Tier-1 RAM LRU pixmap cache."""

    def __init__(self, loader: _PolyHavenThumbLoader, parent=None):
        super().__init__(parent)
        self._items = []          # [(slug, info, subline, tooltip)]
        self._row_by_slug = {}
        self._generation = 0
        self._loader = loader
        self._pix_cache = OrderedDict()  # (slug, edge) -> QPixmap
        self._pix_by_slug = {}           # slug -> latest QPixmap (O(1) fallback)
        self._thumb_edge = 240
        self._downloaded_slugs = set()
        self._view = None
        self._loader.batch_ready.connect(self._on_thumbs_ready)

    def set_view(self, view):
        self._view = view

    def set_thumb_edge(self, edge: int):
        edge = max(110, min(240, int(edge)))
        if edge != self._thumb_edge:
            self._thumb_edge = edge

    def _decode_edge(self, edge: int = None) -> int:
        raw = self._thumb_edge if edge is None else int(edge)
        return 160 if raw <= 160 else 240

    def set_downloaded_slugs(self, slugs: set):
        self._downloaded_slugs = set(slugs or ())
        if self._items:
            top = self.index(0, 0)
            bot = self.index(len(self._items) - 1, 0)
            self.dataChanged.emit(top, bot, [_ROLE_USER + 3])

    def mark_downloaded(self, slug: str):
        if slug:
            self._downloaded_slugs.add(slug)
            row = self._row_by_slug.get(slug, -1)
            if 0 <= row < len(self._items):
                idx = self.index(row, 0)
                self.dataChanged.emit(idx, idx, [_ROLE_USER + 3])

    def set_items(self, items: list):
        self.beginResetModel()
        self._items = list(items)
        self._row_by_slug = {slug: i for i, (slug, _info, _sub, _tip) in enumerate(self._items)}
        self._generation += 1
        self._loader.set_generation(self._generation)
        self.endResetModel()

    def rowCount(self, parent=QtCore.QModelIndex()):
        if parent.isValid():
            return 0
        return len(self._items)

    def cached_pixmap(self, slug: str, edge: int = None):
        e = self._decode_edge(edge)
        pm = self._pix_cache.get((slug, e))
        if pm is not None:
            self._pix_cache.move_to_end((slug, e))
            return pm
        return self._pix_by_slug.get(slug)

    def _put_pixmap(self, slug: str, edge: int, pm: QtGui.QPixmap):
        if not slug or pm.isNull():
            return
        key = (slug, edge)
        self._pix_cache[key] = pm
        self._pix_cache.move_to_end(key)
        self._pix_by_slug[slug] = pm
        while len(self._pix_cache) > 800:
            ev_key, ev_pm = self._pix_cache.popitem(last=False)
            if self._pix_by_slug.get(ev_key[0]) is ev_pm:
                self._pix_by_slug.pop(ev_key[0], None)

    def data(self, index: QtCore.QModelIndex, role: int = _ROLE_DISP):
        if not index.isValid():
            return None
        row = index.row()
        if row < 0 or row >= len(self._items):
            return None
        slug, info, subline, tooltip = self._items[row]
        if role == _ROLE_DISP:
            return info.get('name') or slug
        if role == _ROLE_USER:
            return slug
        if role == _ROLE_TOOLTIP:
            return tooltip
        if role == _ROLE_DECOR:
            e = self._decode_edge()
            pm = self._pix_cache.get((slug, e))
            if pm is not None:
                self._pix_cache.move_to_end((slug, e))
                return pm
            self._loader.request(self._generation, row, slug, info, e)
            return self._pix_by_slug.get(slug)
        if role == _ROLE_USER + 1:
            return info
        if role == _ROLE_USER + 2:
            return subline
        if role == _ROLE_USER + 3:
            return slug in self._downloaded_slugs
        return None

    def _on_thumbs_ready(self, batch: list):
        view = self._view
        vp = view.viewport() if view is not None else None
        for generation, row, slug, edge, img in batch:
            if generation != self._generation:
                continue
            pm = QtGui.QPixmap.fromImage(img)
            self._put_pixmap(slug, edge, pm)
            actual_row = self._row_by_slug.get(slug, row)
            if 0 <= actual_row < len(self._items):
                idx = self.index(actual_row, 0)
                self.dataChanged.emit(idx, idx, [_ROLE_DECOR])
                if vp is not None:
                    vr = view.visualRect(idx)
                    if vr.isValid() and vp.rect().intersects(vr):
                        vp.update(vr)


class _PolyHavenCardDelegate(QtWidgets.QStyledItemDelegate):
    """Unified SoulAssetLib card delegate matching ThumbnailDelegate 1:1."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._card_edge = 240
        self._font_cache = {}
        self._local_bg = QtGui.QColor(30, 124, 72, 225)
        self._local_fg = QtGui.QColor('#e8fff0')

    def set_card_edge(self, edge: int):
        self._card_edge = max(110, min(240, int(edge)))

    def sizeHint(self, option, index):
        fm = option.fontMetrics
        badge_h = fm.height() + 2
        meta_h = theme.card_pad * 2 + fm.height() + theme.card_label_gap + badge_h
        return QtCore.QSize(self._card_edge, self._card_edge + meta_h)

    def paint(self, painter: QtGui.QPainter, option, index: QtCore.QModelIndex):
        painter.save()
        rect = option.rect
        is_selected = bool(option.state & _STATE_SEL)
        card_radius = theme.card_radius

        clip = QtGui.QPainterPath()
        clip.addRoundedRect(QtCore.QRectF(rect), card_radius, card_radius)
        painter.setClipPath(clip)

        well = _grid_well_color(option.widget)
        card_bg = theme_qcolor(theme.table_row_selected) if is_selected else well.lighter(120)
        painter.setPen(_NO_PEN)
        painter.setBrush(QtGui.QBrush(card_bg))
        painter.drawRoundedRect(QtCore.QRectF(rect), card_radius, card_radius)

        band_rect = QtCore.QRect(
            rect.left(),
            rect.top() + self._card_edge,
            self._card_edge,
            rect.height() - self._card_edge,
        )
        if not is_selected:
            painter.setBrush(QtGui.QBrush(well.lighter(theme.card_band_factor)))
            painter.drawRect(band_rect)

        icon_rect = QtCore.QRect(rect.left(), rect.top(), self._card_edge, self._card_edge)
        # Thumbnail well background behind letterboxed artwork
        if not is_selected:
            painter.setBrush(QtGui.QBrush(QtGui.QColor(theme.bg_sunken)))
            painter.drawRect(icon_rect)

        hover_prog = getattr(option.widget, '_hover_progress', {})
        raw_p = hover_prog.get(index.row(), 0.0)
        hover_t = 1.0 - (1.0 - raw_p) ** 3 if raw_p > 0.0 else 0.0

        if hover_t > 0.0 and not is_selected:
            band_wash = QtGui.QColor(theme.text_on_dark)
            band_wash.setAlpha(int(theme.hover_wash_alpha * 0.7 * hover_t))
            painter.setBrush(QtGui.QBrush(band_wash))
            painter.drawRect(band_rect)

        pm = index.data(_ROLE_DECOR)
        if isinstance(pm, QtGui.QPixmap) and not pm.isNull():
            pw, ph = pm.width(), pm.height()
            iw, ih = icon_rect.width(), icon_rect.height()
            if pw > 0 and ph > 0:
                ratio = min(iw / float(pw), ih / float(ph))
                tw, th = pw * ratio, ph * ratio
            else:
                tw, th = float(iw), float(ih)
            x = icon_rect.left() + (iw - tw) * 0.5
            y = icon_rect.top() + (ih - th) * 0.5
            painter.save()
            icon_path = QtGui.QPainterPath()
            icon_path.addRect(QtCore.QRectF(icon_rect))
            painter.setClipPath(icon_path, _INTERSECT_CLIP)
            painter.setRenderHint(_SMOOTH_PIX, True)
            if hover_t > 0.0:
                s = 1.0 + _HOVER_SCALE_MAX * hover_t
                cx = icon_rect.center().x()
                cy = icon_rect.center().y()
                painter.translate(cx, cy)
                painter.scale(s, s)
                painter.translate(-cx, -cy)
            painter.drawPixmap(QtCore.QRectF(x, y, tw, th), pm, QtCore.QRectF(0.0, 0.0, float(pw), float(ph)))
            painter.restore()
            if hover_t > 0.0 and not is_selected:
                wash = QtGui.QColor(theme.text_on_dark)
                wash.setAlpha(int(theme.hover_wash_icon_alpha * 0.65 * hover_t))
                painter.setPen(_NO_PEN)
                painter.setBrush(QtGui.QBrush(wash))
                painter.drawRect(icon_rect)
        else:
            painter.setFont(option.font)
            painter.setPen(QtGui.QColor(theme.text_muted))
            painter.drawText(icon_rect, _ALIGN_C, 'Loading…')

        # Fonts matching main browser cache
        fkey = (option.font.key(), theme.card_badge_scale)
        cached_fonts = self._font_cache.get(fkey)
        if cached_fonts is None:
            badge_font = scaled_font(option.font, theme.card_badge_scale)
            badge_fm = QtGui.QFontMetrics(badge_font)
            name_font = QtGui.QFont(option.font)
            name_font.setWeight(QtGui.QFont.Weight.Medium if _QT6 else QtGui.QFont.Medium)
            if len(self._font_cache) > 16:
                self._font_cache.clear()
            self._font_cache[fkey] = (badge_font, badge_fm, name_font)
        else:
            badge_font, badge_fm, name_font = cached_fonts

        fm = option.fontMetrics
        badge_h = fm.height() + 2

        # Downloaded local ownership badge (top-left on thumbnail)
        if bool(index.data(_ROLE_USER + 3)):
            dl_txt = '✓ LOCAL'
            painter.setFont(badge_font)
            dw = badge_fm.horizontalAdvance(dl_txt) + theme.chip_pad * 2
            dl_rect = QtCore.QRect(
                icon_rect.left() + theme.card_pad,
                icon_rect.top() + theme.card_pad,
                dw,
                badge_h,
            )
            painter.setRenderHint(_AA, True)
            painter.setPen(_NO_PEN)
            painter.setBrush(self._local_bg)
            painter.drawRoundedRect(dl_rect, theme.chip_radius, theme.chip_radius)
            painter.setPen(self._local_fg)
            painter.drawText(dl_rect, _ALIGN_C, dl_txt)

        # Bottom metadata band (matches ThumbnailDelegate exact layout)
        band_top = rect.top() + self._card_edge
        name_y = band_top + theme.card_pad
        badge_y = name_y + fm.height() + theme.card_label_gap
        name_rect = QtCore.QRect(
            rect.left() + theme.card_pad,
            name_y,
            self._card_edge - theme.card_pad * 2,
            fm.height(),
        )
        raw_text = str(index.data(_ROLE_DISP) or '')
        text_color = (
            QtGui.QColor(theme.text_on_accent)
            if is_selected
            else option.palette.text().color()
        )
        painter.setFont(name_font)
        painter.setPen(text_color)
        painter.drawText(
            name_rect,
            _ALIGN_L,
            fm.elidedText(raw_text, _ELIDE_R, name_rect.width()),
        )

        # Type badge + muted resolution/category meta on the badge row
        info = index.data(_ROLE_USER + 1) or {}
        kind = info.get('type')
        type_label = _TYPE_LABELS.get(kind, 'ASSET')
        bw = badge_fm.horizontalAdvance(type_label) + theme.chip_pad * 2
        bx = rect.left() + theme.card_pad
        badge_rect = QtCore.QRect(bx, badge_y, bw, badge_h)

        badge_bg = QtGui.QColor(theme.badge_outline)
        badge_bg.setAlpha(theme.badge_bg_alpha)
        badge_fg = QtGui.QColor(theme.text_on_dark)
        painter.setFont(badge_font)
        painter.setRenderHint(_AA, True)
        painter.setPen(_NO_PEN)
        painter.setBrush(badge_bg)
        painter.drawRoundedRect(badge_rect, theme.chip_radius, theme.chip_radius)
        painter.setPen(badge_fg)
        painter.drawText(badge_rect, _ALIGN_C, type_label)

        subline = str(index.data(_ROLE_USER + 2) or '')
        if subline:
            sub_left = badge_rect.right() + theme.gap_sm
            sub_w = rect.right() - theme.card_pad - sub_left
            if sub_w > 12:
                sub_col = (
                    QtGui.QColor(theme.text_on_accent)
                    if is_selected
                    else QtGui.QColor(theme.text_muted)
                )
                painter.setPen(sub_col)
                painter.drawText(
                    QtCore.QRect(sub_left, badge_y, sub_w, badge_h),
                    _ALIGN_L,
                    badge_fm.elidedText(subline, _ELIDE_R, sub_w),
                )

        # Card outline with smooth hover fade (matches ThumbnailDelegate)
        border_color = QtGui.QColor(theme.border_subtle)
        border_width = 1.0
        if is_selected:
            border_color = QtGui.QColor(theme.accent)
            border_width = 1.5
        elif hover_t > 0.0:
            hover_col = QtGui.QColor(theme.border_hover)
            base_col = QtGui.QColor(theme.border_subtle)
            border_color = QtGui.QColor(
                int(base_col.red() + (hover_col.red() - base_col.red()) * hover_t),
                int(base_col.green() + (hover_col.green() - base_col.green()) * hover_t),
                int(base_col.blue() + (hover_col.blue() - base_col.blue()) * hover_t),
            )
            border_width = 1.0 + 0.5 * hover_t
        painter.setRenderHint(_AA, True)
        painter.setPen(QtGui.QPen(border_color, border_width))
        painter.setBrush(_NO_BRUSH)
        painter.drawRoundedRect(
            QtCore.QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5),
            card_radius,
            card_radius,
        )
        painter.restore()


class PolyHavenCatalogGridView(QtWidgets.QListView):
    """Virtualized IconMode grid matching SoulAssetLib's smooth hover & card spacing."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setViewMode(_ICON_MODE)
        self.setMovement(_LIST_STATIC)
        self.setResizeMode(_LIST_ADJUST)
        self.setLayoutMode(_BATCHED)
        self.setBatchSize(64)
        self.setUniformItemSizes(True)
        self.setSpacing(theme.gap_lg)
        self.setMouseTracking(True)
        self.setContextMenuPolicy(_CTX_CUSTOM)
        self.setFrameShape(_NO_FRAME)
        self.setDragEnabled(False)
        self.setAcceptDrops(False)
        self.setDragDropMode(_NO_DRAG_DROP)
        well = getattr(theme, 'grid_panel_bg', None) or theme.surface_canvas
        self.setStyleSheet(
            f'QListView {{ background: {well}; border: 1px solid {theme.border_subtle};'
            f' border-radius: {theme.radius_lg}; }}'
        )

        self._hovered_row: int = -1
        self._hover_progress: dict = {}
        self._anim_timer = QtCore.QTimer(self)
        self._anim_timer.setInterval(_ANIM_INTERVAL)
        self._anim_timer.timeout.connect(self._anim_tick)
        if self.viewport() is not None:
            self.viewport().setMouseTracking(True)
            self.viewport().installEventFilter(self)

    def startDrag(self, supportedActions):
        # Catalog items must never spawn Houdini drag-ghost windows.
        return

    def _anim_tick(self):
        still_going = False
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
        m = self.model()
        if m is not None:
            for row in dirty_rows:
                idx = m.index(row, 0)
                if idx.isValid():
                    r = self.visualRect(idx)
                    if not r.isEmpty():
                        update_rect = r if update_rect is None else update_rect.united(r)
        if update_rect is not None and self.viewport() is not None:
            self.viewport().update(update_rect)
        if not still_going:
            self._anim_timer.stop()

    def eventFilter(self, obj, event):
        if obj is self.viewport():
            et = event.type()
            evt_move = QtCore.QEvent.Type.MouseMove if _QT6 else QtCore.QEvent.MouseMove
            evt_leave = QtCore.QEvent.Type.Leave if _QT6 else QtCore.QEvent.Leave
            if et == evt_move:
                pos = event.position().toPoint() if hasattr(event, 'position') else event.pos()
                new_row = self.indexAt(pos).row()
                if new_row != self._hovered_row:
                    self._hovered_row = new_row
                    if new_row >= 0 and new_row not in self._hover_progress:
                        self._hover_progress[new_row] = 0.0
                    if not self._anim_timer.isActive():
                        self._anim_timer.start()
            elif et == evt_leave:
                if self._hovered_row != -1:
                    self._hovered_row = -1
                    if self._hover_progress and not self._anim_timer.isActive():
                        self._anim_timer.start()
        return super().eventFilter(obj, event)


class _PolyHavenInspectorSidebar(QtWidgets.QScrollArea):
    """Right-hand preview sidebar matching SoulAssetLib's PreviewPanel quiet hierarchy with carousel."""

    closed = QtCore.Signal()
    copy_id_requested = QtCore.Signal(str)
    open_web_requested = QtCore.Signal(str)
    maps_selection_changed = QtCore.Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(_NO_FRAME)
        self.setHorizontalScrollBarPolicy(_SCROLL_OFF)
        self.setVerticalScrollBarPolicy(_SCROLL_AS_NEEDED)
        self.setMinimumWidth(240)
        self.setMaximumWidth(380)
        self._slug = ''
        self._pixmap = None
        self._slides = []          # list[QPixmap | None]
        self._slide_buttons = []   # clickable mini-thumb QToolButtons
        self._slide_index = 0
        self._map_checks = {}      # channel -> QCheckBox
        self._map_channels_key = None

        content = QtWidgets.QWidget()
        self._root_layout = QtWidgets.QVBoxLayout(content)
        self._root_layout.setContentsMargins(theme.panel_margin, theme.panel_margin, theme.panel_margin, theme.panel_margin)
        self._root_layout.setSpacing(theme.gap_lg)

        # Header strip with micro header and collapse button
        top_row = QtWidgets.QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.addWidget(micro_hdr('PREVIEW'))
        top_row.addStretch(1)
        self.btn_close = QtWidgets.QToolButton()
        self.btn_close.setText('×')
        self.btn_close.setAutoRaise(True)
        self.btn_close.setFixedSize(24, 24)
        self.btn_close.setStyleSheet(theme.disclosure_style())
        self.btn_close.setCursor(_HAND_CURSOR)
        self.btn_close.setToolTip('Hide preview sidebar')
        self.btn_close.clicked.connect(self._on_close)
        top_row.addWidget(self.btn_close)
        self._root_layout.addLayout(top_row)

        # Large square thumbnail preview + carousel prev/next overlay row (click for full screen)
        self.preview_label = QtWidgets.QLabel()
        self.preview_label.setMinimumSize(180, 180)
        self.preview_label.setAlignment(_ALIGN_C)
        self.preview_label.setStyleSheet(theme.thumbnail_style())
        self.preview_label.setText('Select an asset')
        self.preview_label.setCursor(_HAND_CURSOR)
        self.preview_label.setToolTip('Click image to view full screen')
        self.preview_label.installEventFilter(self)
        self._lightbox = None
        self._root_layout.addWidget(self.preview_label, 0, _ALIGN_C)

        nav_row = QtWidgets.QHBoxLayout()
        nav_row.setContentsMargins(0, 0, 0, 0)
        nav_row.setSpacing(theme.gap_sm)
        self.btn_prev_img = QtWidgets.QPushButton('‹')
        self.btn_prev_img.setProperty('iconOnly', True)
        self.btn_prev_img.setFixedSize(28, 28)
        self.btn_prev_img.setStyleSheet(theme.secondary_btn_style())
        self.btn_prev_img.setToolTip('Previous preview image')
        self.btn_prev_img.clicked.connect(lambda: self.step_slide(-1))
        self.carousel_counter = QtWidgets.QLabel('1 / 1')
        self.carousel_counter.setAlignment(_ALIGN_C)
        self.carousel_counter.setStyleSheet(theme.muted_label_style())
        self.btn_next_img = QtWidgets.QPushButton('›')
        self.btn_next_img.setProperty('iconOnly', True)
        self.btn_next_img.setFixedSize(28, 28)
        self.btn_next_img.setStyleSheet(theme.secondary_btn_style())
        self.btn_next_img.setToolTip('Next preview image')
        self.btn_next_img.clicked.connect(lambda: self.step_slide(1))
        nav_row.addWidget(self.btn_prev_img)
        nav_row.addWidget(self.carousel_counter, 1)
        nav_row.addWidget(self.btn_next_img)
        self._carousel_nav_widget = QtWidgets.QWidget()
        self._carousel_nav_widget.setLayout(nav_row)
        self._carousel_nav_widget.setFixedHeight(28)
        self._root_layout.addWidget(self._carousel_nav_widget)

        # Fixed-height clickable filmstrip slot so extra renders never pop/jump the sidebar layout
        self._filmstrip_widget = QtWidgets.QWidget()
        self._filmstrip_widget.setFixedHeight(42)
        self._filmstrip_layout = QtWidgets.QHBoxLayout(self._filmstrip_widget)
        self._filmstrip_layout.setContentsMargins(0, 0, 0, 0)
        self._filmstrip_layout.setSpacing(4)
        self._root_layout.addWidget(self._filmstrip_widget)

        # Title + Slug
        self.name_label = QtWidgets.QLabel('')
        self.name_label.setWordWrap(True)
        name_font = scaled_font(self.name_label.font(), theme.preview_name_scale)
        name_font.setBold(True)
        self.name_label.setFont(name_font)
        self._root_layout.addWidget(self.name_label)

        self.slug_label = QtWidgets.QLabel('')
        self.slug_label.setStyleSheet(theme.muted_label_style())
        self._root_layout.addWidget(self.slug_label)

        # Quiet DETAILS section
        self._root_layout.addWidget(sep())
        self._root_layout.addWidget(micro_hdr('DETAILS'))
        grid_w = QtWidgets.QWidget()
        self._grid = QtWidgets.QGridLayout(grid_w)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(theme.gap_lg)
        self._grid.setVerticalSpacing(theme.gap_xs)
        self._grid.setColumnStretch(1, 1)
        self._meta_rows = {}
        for row_idx, key in enumerate(('Type', 'Max Res', 'Status', 'Categories', 'Tags', 'License')):
            k_lbl = QtWidgets.QLabel(key)
            k_lbl.setStyleSheet(theme.muted_label_style())
            v_lbl = QtWidgets.QLabel('—')
            v_lbl.setWordWrap(True)
            self._grid.addWidget(k_lbl, row_idx, 0)
            self._grid.addWidget(v_lbl, row_idx, 1)
            self._meta_rows[key] = v_lbl
        self._root_layout.addWidget(grid_w)

        # Quiet TEXTURE MAPS section (populated dynamically for Models & Materials)
        self._maps_section_wrap = QtWidgets.QWidget()
        maps_vl = QtWidgets.QVBoxLayout(self._maps_section_wrap)
        maps_vl.setContentsMargins(0, 0, 0, 0)
        maps_vl.setSpacing(theme.gap_xs)
        maps_vl.addWidget(sep())
        maps_hdr = QtWidgets.QHBoxLayout()
        maps_hdr.addWidget(micro_hdr('TEXTURE MAPS'))
        maps_hdr.addStretch(1)
        btn_all_m = QtWidgets.QToolButton()
        btn_all_m.setText('All')
        btn_all_m.setAutoRaise(True)
        btn_all_m.setCursor(_HAND_CURSOR)
        btn_all_m.clicked.connect(lambda: self._set_all_maps(True))
        btn_none_m = QtWidgets.QToolButton()
        btn_none_m.setText('None')
        btn_none_m.setAutoRaise(True)
        btn_none_m.setCursor(_HAND_CURSOR)
        btn_none_m.clicked.connect(lambda: self._set_all_maps(False))
        maps_hdr.addWidget(btn_all_m)
        maps_hdr.addWidget(btn_none_m)
        maps_vl.addLayout(maps_hdr)
        self._maps_box = QtWidgets.QWidget()
        self._maps_grid = QtWidgets.QGridLayout(self._maps_box)
        self._maps_grid.setContentsMargins(0, 2, 0, 0)
        self._maps_grid.setHorizontalSpacing(theme.gap_md)
        self._maps_grid.setVerticalSpacing(2)
        maps_vl.addWidget(self._maps_box)
        self._maps_section_wrap.setVisible(False)
        self._root_layout.addWidget(self._maps_section_wrap)

        # Links / actions strip
        self._root_layout.addWidget(sep())
        act_row = QtWidgets.QHBoxLayout()
        act_row.setSpacing(theme.gap_sm)
        self.btn_copy_id = QtWidgets.QPushButton('Copy ID')
        self.btn_copy_id.setStyleSheet(theme.secondary_btn_style())
        self.btn_copy_id.clicked.connect(lambda: self.copy_id_requested.emit(self._slug) if self._slug else None)
        self.btn_open_web = QtWidgets.QPushButton('Open on Poly Haven')
        self.btn_open_web.setStyleSheet(theme.secondary_btn_style())
        self.btn_open_web.clicked.connect(lambda: self.open_web_requested.emit(self._slug) if self._slug else None)
        act_row.addWidget(self.btn_copy_id)
        act_row.addWidget(self.btn_open_web, 1)
        self._root_layout.addLayout(act_row)
        self._root_layout.addStretch(1)

        self.setWidget(content)

    def _on_close(self):
        self.setVisible(False)
        self.closed.emit()

    def reset_carousel(self, initial_pixmap: QtGui.QPixmap = None):
        self._slides = [initial_pixmap] if (initial_pixmap is not None and not initial_pixmap.isNull()) else []
        self._slide_index = 0
        self._rebuild_filmstrip()
        self._sync_slide_display()

    def set_carousel_slide(self, idx: int, total: int, pm: QtGui.QPixmap):
        if total <= 0:
            return
        while len(self._slides) < total:
            self._slides.append(None)
        if 0 <= idx < len(self._slides):
            self._slides[idx] = pm
        self._rebuild_filmstrip()
        if idx == self._slide_index or self._pixmap is None or self._pixmap.isNull():
            self._sync_slide_display()
        else:
            self.carousel_counter.setText(f'{self._slide_index + 1} / {len(self._slides)}')
        if self._lightbox is not None:
            self._lightbox.set_slides(self._slides)

    def step_slide(self, delta: int):
        if len(self._slides) <= 1:
            return
        self._slide_index = (self._slide_index + delta) % len(self._slides)
        self._sync_slide_display()

    def select_slide(self, idx: int):
        if 0 <= idx < len(self._slides):
            self._slide_index = idx
            self._sync_slide_display()

    def _rebuild_filmstrip(self):
        while self._filmstrip_layout.count():
            item = self._filmstrip_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        self._slide_buttons.clear()
        total = len(self._slides)
        multi = total > 1
        self.btn_prev_img.setEnabled(multi)
        self.btn_next_img.setEnabled(multi)
        if not multi:
            return
        for i, spm in enumerate(self._slides):
            btn = QtWidgets.QToolButton()
            btn.setFixedSize(40, 40)
            btn.setCursor(_HAND_CURSOR)
            btn.setIconSize(QtCore.QSize(34, 34))
            if spm is not None and not spm.isNull():
                btn.setIcon(QtGui.QIcon(spm))
            else:
                btn.setText(str(i + 1))
            btn.clicked.connect(lambda _=False, idx=i: self.select_slide(idx))
            self._filmstrip_layout.addWidget(btn)
            self._slide_buttons.append(btn)
        self._filmstrip_layout.addStretch(1)

    def _sync_slide_display(self):
        total = len(self._slides)
        if total > 0:
            self._slide_index = max(0, min(total - 1, self._slide_index))
            self.carousel_counter.setText(f'{self._slide_index + 1} / {total}')
            pm = self._slides[self._slide_index]
            if pm is not None and not pm.isNull():
                self.set_pixmap(pm)
            for i, btn in enumerate(self._slide_buttons):
                active = (i == self._slide_index)
                edge = theme.accent if active else theme.border_subtle
                bw = '2px' if active else '1px'
                btn.setStyleSheet(
                    f'QToolButton {{ background: {theme.bg_sunken}; border: {bw} solid {edge}; border-radius: 3px; padding: 1px; }}'
                )
        else:
            self.carousel_counter.setText('1 / 1')

    def set_asset(self, slug: str, info: dict, is_local: bool):
        self._slug = slug or ''
        self._map_channels_key = None
        name = (info.get('name') or slug) if isinstance(info, dict) else slug
        self.name_label.setText(str(name))
        self.slug_label.setText(slug)

        kind = info.get('type') if isinstance(info, dict) else None
        self._meta_rows['Type'].setText(_TYPE_FULL_NAMES.get(kind, 'Asset'))
        self._meta_rows['Max Res'].setText(_format_res(info) or '—')
        if is_local:
            self._meta_rows['Status'].setText('<span style="color:#6cbf6c;">Downloaded locally</span>')
        else:
            self._meta_rows['Status'].setText('Available online (CC0)')
        cats = [c.title() for c in (info.get('categories') or ()) if isinstance(c, str) and c != 'all' and not c.startswith('collection:')]
        self._meta_rows['Categories'].setText(', '.join(cats[:6]) or '—')
        tags = [str(t) for t in (info.get('tags') or ()) if t]
        self._meta_rows['Tags'].setText(', '.join(tags[:10]) or '—')
        self._meta_rows['License'].setText('CC0 1.0 Public Domain')

    def set_available_maps(self, channels: list, preferred_maps=None):
        key = (self._slug, tuple(channels or ()))
        if key == self._map_channels_key:
            return
        self._map_channels_key = key
        while self._maps_grid.count():
            item = self._maps_grid.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        self._map_checks.clear()
        if not channels:
            self._maps_section_wrap.setVisible(False)
            return
        label_map = dict(ph.PREFERRED_MAP_CHOICES)
        pref_set = set(preferred_maps) if preferred_maps is not None else None
        for idx, ch in enumerate(channels):
            nice = label_map.get(ch, ch.replace('_', ' ').title())
            chk = QtWidgets.QCheckBox(nice)
            chk.setStyleSheet(theme.checkbox_style())
            checked = True if pref_set is None else (ch in pref_set)
            chk.setChecked(checked)
            chk.toggled.connect(lambda _=False: self.maps_selection_changed.emit())
            self._maps_grid.addWidget(chk, idx // 2, idx % 2)
            self._map_checks[ch] = chk
        self._maps_section_wrap.setVisible(True)

    def _set_all_maps(self, state: bool):
        if not self._map_checks:
            return
        for chk in self._map_checks.values():
            chk.blockSignals(True)
            chk.setChecked(bool(state))
            chk.blockSignals(False)
        self.maps_selection_changed.emit()

    def selected_map_channels(self):
        if not self._map_checks:
            return None
        return {ch for ch, chk in self._map_checks.items() if chk.isChecked()}

    def set_pixmap(self, pm: QtGui.QPixmap):
        self._pixmap = pm
        if pm is None or pm.isNull():
            self.preview_label.setPixmap(QtGui.QPixmap())
            self.preview_label.setText('Loading preview…')
            return
        self._rescale()

    def _rescale(self):
        side = max(180, min(280, self.viewport().width() - theme.panel_margin * 2))
        self.preview_label.setFixedSize(side, side)
        if self._pixmap is not None and not self._pixmap.isNull():
            scaled = self._pixmap.scaled(side - 2, side - 2, _KEEP_AR, _SMOOTH)
            self.preview_label.setPixmap(scaled)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._pixmap is not None and not self._pixmap.isNull():
            self._rescale()

    def eventFilter(self, obj, event):
        if obj is self.preview_label:
            et = event.type()
            evt_rel = QtCore.QEvent.Type.MouseButtonRelease if _QT6 else QtCore.QEvent.MouseButtonRelease
            left_btn = QtCore.Qt.MouseButton.LeftButton if _QT6 else QtCore.Qt.LeftButton
            if et == evt_rel and event.button() == left_btn:
                if self._slides or (self._pixmap is not None and not self._pixmap.isNull()):
                    self.open_lightbox()
                return True
        return super().eventFilter(obj, event)

    def _overlay_host(self):
        w = self.parentWidget()
        while w is not None:
            if isinstance(w, PolyHavenDialog):
                return w
            w = w.parentWidget()
        return self.window()

    def open_lightbox(self):
        slides = [s for s in self._slides if s is not None and not s.isNull()]
        if not slides and self._pixmap is not None and not self._pixmap.isNull():
            slides = [self._pixmap]
        if not slides:
            return
        self.close_lightbox()
        host = self._overlay_host() or self
        ov = _PolyHavenLightboxOverlay(
            title=self.name_label.text() or self._slug,
            slides=list(self._slides) if self._slides else slides,
            index=self._slide_index,
            parent=host,
        )
        ov.slide_changed.connect(self.select_slide)
        ov.closed.connect(lambda: setattr(self, '_lightbox', None))
        if host is not None:
            ov.installEventFilter(host)
        self._lightbox = ov
        ov.setGeometry(host.rect())
        ov.raise_()
        ov.show()
        ov.setFocus()

    def close_lightbox(self):
        if self._lightbox is not None:
            try:
                self._lightbox.close()
                self._lightbox.deleteLater()
            except Exception:
                pass
            self._lightbox = None


class _PolyHavenLightboxOverlay(QtWidgets.QFrame):
    """In-window fullscreen image preview overlay with always-visible Prev / Next / Close controls."""

    slide_changed = QtCore.Signal(int)
    closed = QtCore.Signal()

    _BTN_CSS = (
        'QPushButton {'
        ' background-color: #2b2f3a; color: #f0f3f8;'
        ' border: 1px solid #596070; border-radius: 6px;'
        ' padding: 7px 18px; min-width: 96px; min-height: 30px; font-weight: bold;'
        '}'
        'QPushButton:hover { background-color: #3a404f; border-color: #ea8200; color: #ffffff; }'
        'QPushButton:pressed { background-color: #1f222b; }'
        'QPushButton:disabled { background-color: #1c1f26; color: #676e7d; border-color: #303440; }'
    )

    def __init__(self, title: str, slides: list, index: int = 0, parent=None):
        super().__init__(parent)
        self.setObjectName('polyhaven_lightbox_overlay')
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus if _QT6 else QtCore.Qt.StrongFocus)
        self.setStyleSheet(
            'QFrame#polyhaven_lightbox_overlay { background-color: rgba(16, 18, 22, 244); border: none; }'
        )
        self._slides = list(slides or ())
        self._index = max(0, min(len(self._slides) - 1, int(index))) if self._slides else 0

        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(20, 14, 20, 16)
        root.setSpacing(10)

        # Top header strip: Title + Close CTA
        top = QtWidgets.QHBoxLayout()
        self.lbl_title = QtWidgets.QLabel(title)
        tf = QtGui.QFont(self.lbl_title.font())
        tf.setBold(True)
        tf.setPointSize(max(11, tf.pointSize() + 2))
        self.lbl_title.setFont(tf)
        self.lbl_title.setStyleSheet('color: #eceff4; background: transparent;')
        self.btn_close = QtWidgets.QPushButton('Close (Esc)')
        self.btn_close.setCursor(_HAND_CURSOR)
        self.btn_close.setStyleSheet(self._BTN_CSS)
        self.btn_close.clicked.connect(self.dismiss)
        top.addWidget(self.lbl_title, 1)
        top.addWidget(self.btn_close)
        root.addLayout(top)

        # Center canvas filling remaining window area cleanly
        self.image_label = QtWidgets.QLabel()
        self.image_label.setAlignment(_ALIGN_C)
        self.image_label.setSizePolicy(_SP_EXP, _SP_EXP)
        self.image_label.setMinimumHeight(180)
        self.image_label.setStyleSheet('background: transparent; border: none;')
        root.addWidget(self.image_label, 1)

        # Bottom controls bar: always visible & crisp
        nav_bar = QtWidgets.QFrame()
        nav_bar.setStyleSheet(
            'QFrame { background-color: rgba(28, 31, 38, 235); border: 1px solid #3c414e; border-radius: 8px; }'
        )
        bot = QtWidgets.QHBoxLayout(nav_bar)
        bot.setContentsMargins(12, 8, 12, 8)
        bot.setSpacing(12)

        self.btn_prev = QtWidgets.QPushButton('‹ Prev')
        self.btn_prev.setCursor(_HAND_CURSOR)
        self.btn_prev.setStyleSheet(self._BTN_CSS)
        self.btn_prev.clicked.connect(lambda: self.step(-1))

        self.lbl_counter = QtWidgets.QLabel('1 / 1')
        self.lbl_counter.setAlignment(_ALIGN_C)
        self.lbl_counter.setMinimumWidth(68)
        self.lbl_counter.setStyleSheet('color: #d8dee9; font-weight: bold; background: transparent;')

        self.btn_next = QtWidgets.QPushButton('Next ›')
        self.btn_next.setCursor(_HAND_CURSOR)
        self.btn_next.setStyleSheet(self._BTN_CSS)
        self.btn_next.clicked.connect(lambda: self.step(1))

        bot.addWidget(self.btn_prev)
        bot.addWidget(self.lbl_counter)
        bot.addWidget(self.btn_next)
        root.addWidget(nav_bar, 0, _ALIGN_C)

        self._render_current()

    def dismiss(self):
        self.hide()
        self.closed.emit()
        self.deleteLater()

    def set_slides(self, slides: list):
        self._slides = list(slides or ())
        if self._slides:
            self._index = max(0, min(len(self._slides) - 1, self._index))
        self._render_current()

    def step(self, delta: int):
        if len(self._slides) <= 1:
            return
        self._index = (self._index + delta) % len(self._slides)
        self._render_current()
        self.slide_changed.emit(self._index)

    def _render_current(self):
        total = len(self._slides)
        multi = total > 1
        self.btn_prev.setEnabled(multi)
        self.btn_next.setEnabled(multi)
        if total == 0:
            self.lbl_counter.setText('0 / 0')
            self.image_label.setPixmap(QtGui.QPixmap())
            return
        self.lbl_counter.setText(f'{self._index + 1} / {total}')
        pm = self._slides[self._index]
        if pm is not None and not pm.isNull():
            avail = self.image_label.size()
            host = self.parentWidget()
            max_w = (host.width() - 80) if host is not None else 800
            max_h = (host.height() - 160) if host is not None else 600
            w = max(256, avail.width() - 16 if avail.width() > 64 else max_w)
            h = max(256, avail.height() - 16 if avail.height() > 64 else max_h)
            self.image_label.setPixmap(pm.scaled(w, h, _KEEP_AR, _SMOOTH))
        else:
            self.image_label.setPixmap(QtGui.QPixmap())
            self.image_label.setText('Loading…')

    def showEvent(self, event):
        super().showEvent(event)
        QtCore.QTimer.singleShot(0, self._render_current)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._render_current()

    def keyPressEvent(self, event):
        key = event.key()
        k_esc = QtCore.Qt.Key.Key_Escape if _QT6 else QtCore.Qt.Key_Escape
        k_left = QtCore.Qt.Key.Key_Left if _QT6 else QtCore.Qt.Key_Left
        k_right = QtCore.Qt.Key.Key_Right if _QT6 else QtCore.Qt.Key_Right
        if key == k_esc:
            self.dismiss()
            return
        if key == k_left:
            self.step(-1)
            return
        if key == k_right:
            self.step(1)
            return
        super().keyPressEvent(event)


_PolyHavenLightboxDialog = _PolyHavenLightboxOverlay


class PolyHavenDialog(QtWidgets.QDialog):
    downloaded = QtCore.Signal(str, str)
    download_and_import_requested = QtCore.Signal(str, str, str)  # root, folder, slug
    _thumb_ready_single = QtCore.Signal(str, object)
    _gallery_slide_ready = QtCore.Signal(str, int, int, int, object)  # slug, gen, idx, total, QImage

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('SoulAssetLib — Poly Haven')
        self.resize(1320, 840)
        self._job = None
        self._meta_job = None
        self._details = None
        self._options = []
        self._pending = None
        self._select_gen = 0
        self._gallery_gen = 0
        self._gallery_slug = ''
        self._close_pending = False
        self._catalog = {}
        self._catalog_index = []  # precomputed tuples for < 5ms filtering
        self._downloading = False
        self._syncing_filters = False
        self._syncing_combos = False
        self._active_category = ''
        self._active_subcategory = ''
        self._selecting_slug = None
        self._auto_catalog_done = False
        self._inspector_was_opened = False
        self._cache_dir = _polyhaven_cache_dir()
        self.settings = QtCore.QSettings('SoulAssetLib', 'PolyHaven')
        self._preferred_res = str(self.settings.value('resolution', '4K'))
        self._preferred_fmt = str(self.settings.value('format', ''))
        self._preferred_model_fmt = 'USD'
        self._preferred_tex_res = '4K'
        self._preferred_maps = None  # None = all checked; list/set of channel strings from Preferences
        self._nav_history = []
        self._nav_hist_idx = -1
        self._nav_hist_suppress = False

        _derive_native_tokens(theme)
        self.setObjectName('SoulThemedDialog')
        chrome = theme.panel_chrome_qss() + (active_theme_qss() or '')
        if chrome:
            self.setStyleSheet(chrome)

        self._thumb_loader = _PolyHavenThumbLoader(self._cache_dir / 'polyhaven_thumbs', parent=self)
        self._filter_timer = QtCore.QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(75)
        self._filter_timer.timeout.connect(self._filter)
        self._thumb_ready_single.connect(self._on_single_thumb_loaded)
        self._gallery_slide_ready.connect(self._on_gallery_slide_loaded)

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(theme.panel_margin, theme.panel_margin, theme.panel_margin, theme.panel_margin)
        layout.setSpacing(theme.gap_md)

        # Direct native Catalog browser (no Website tab, no address bar, no QTabWidget)
        self._build_catalog(layout)

        # Redesigned studio footer export bar matching SoulAssetLib styling
        self._build_bottom_bar(layout)

    def _build_catalog(self, parent_layout):
        # Top Catalog toolbar matching SoulAssetLib toolbar chrome
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(theme.gap_md)

        self.search = QtWidgets.QLineEdit()
        self.search.setPlaceholderText('Search Poly Haven names, categories, tags or IDs…')
        self.search.setClearButtonEnabled(True)

        self.type_pills = {}
        self._pill_group = QtWidgets.QButtonGroup(self)
        self._pill_group.setExclusive(True)
        pill_box = QtWidgets.QHBoxLayout()
        pill_box.setSpacing(theme.gap_sm)
        pill_style = (
            f'QPushButton {{ padding: 4px 10px; border-radius: {theme.chip_radius + 2}px;'
            f' background: {theme.button_bg}; border: 1px solid {theme.border_field};'
            f' color: {theme.text_secondary}; }}'
            f'QPushButton:hover {{ background: {theme.button_hover}; border-color: {theme.border_hover}; color: {theme.text_primary}; }}'
            f'QPushButton:checked {{ background: {theme.accent}; border-color: {theme.accent};'
            f' color: {theme.text_on_accent}; font-weight: bold; }}'
        )
        for text, value in (('All', None), ('HDRIs', 0), ('Textures', 1), ('Models', 2)):
            btn = QtWidgets.QPushButton(text)
            btn.setCheckable(True)
            btn.setChecked(value is None)
            btn.setStyleSheet(pill_style)
            btn.clicked.connect(lambda checked, v=value: self._on_type_pill_clicked(v))
            self._pill_group.addButton(btn)
            self.type_pills[value] = btn
            pill_box.addWidget(btn)

        self.kind = QtWidgets.QComboBox()
        for text, value in [('All Types', None), ('HDRIs', 0), ('Textures', 1), ('Models', 2)]:
            self.kind.addItem(text, value)
        self.kind.setVisible(False)

        self.sort_combo = QtWidgets.QComboBox()
        for text, key in [('Most Popular', 'popular'), ('Newest', 'newest'), ('Name A–Z', 'name'), ('Resolution', 'res')]:
            self.sort_combo.addItem(text, key)

        self.card_size_slider = QtWidgets.QSlider(_HORIZ)
        self.card_size_slider.setRange(110, 240)
        self.card_size_slider.setValue(240)
        self.card_size_slider.setFixedWidth(88)
        self.card_size_slider.setToolTip('Card thumbnail size')
        self.card_size_slider.valueChanged.connect(self._on_card_size_changed)

        self.catalog_count = QtWidgets.QLabel('0 assets')
        self.catalog_count.setStyleSheet(theme.muted_label_style())
        badge_ph = QtWidgets.QLabel(
            f'<a href="https://polyhaven.com" style="color:{theme.text_muted};text-decoration:none;">Powered by Poly Haven</a>'
        )
        badge_ph.setOpenExternalLinks(True)
        refresh = QtWidgets.QPushButton('Refresh Catalog')
        refresh.setStyleSheet(theme.secondary_btn_style())
        refresh.setToolTip('Fetch latest Poly Haven catalog metadata from api.polyhaven.com')
        refresh.clicked.connect(lambda: self._catalog_load(force=True))

        row.addWidget(self.search, 1)
        row.addLayout(pill_box)
        row.addWidget(self.kind)
        row.addWidget(self.sort_combo)
        row.addWidget(self.card_size_slider)
        row.addWidget(self.catalog_count)
        row.addWidget(badge_ph)
        row.addWidget(refresh)
        parent_layout.addLayout(row)

        # 3-pane SoulAssetLib Browser Splitter: Left Category Tree | Center Grid | Right Preview Sidebar
        self.main_splitter = QtWidgets.QSplitter(_HORIZ)
        self.main_splitter.setChildrenCollapsible(False)

        self.cat_tree = CategoryTreeWidget(self)
        self.cat_tree.currentItemChanged.connect(self._on_category_selected)
        self.main_splitter.addWidget(self.cat_tree)

        self._catalog_model = _PolyHavenCatalogModel(self._thumb_loader, parent=self)
        self._card_delegate = _PolyHavenCardDelegate(self)
        self.results = PolyHavenCatalogGridView(self)
        self._catalog_model.set_view(self.results)
        self.results.setModel(self._catalog_model)
        self.results.setItemDelegate(self._card_delegate)
        self.results.clicked.connect(self._on_card_clicked)
        self.results.doubleClicked.connect(self._on_card_double_clicked)
        self.results.customContextMenuRequested.connect(self._on_grid_context_menu)
        if self.results.selectionModel() is not None:
            self.results.selectionModel().selectionChanged.connect(self._on_grid_selection_changed)
        self.main_splitter.addWidget(self.results)

        self.preview_sidebar = _PolyHavenInspectorSidebar(self)
        self.preview_sidebar.setVisible(False)
        self.preview_sidebar.copy_id_requested.connect(self._copy_slug_to_clipboard)
        self.preview_sidebar.open_web_requested.connect(lambda s: webbrowser.open(ph.WEBSITE + '/a/' + s))
        self.preview_sidebar.maps_selection_changed.connect(self._plan)
        self.main_splitter.addWidget(self.preview_sidebar)

        for w in (self, self.cat_tree.viewport(), self.results.viewport(), self.preview_sidebar.viewport()):
            if w is not None:
                w.installEventFilter(self)

        self.main_splitter.setStretchFactor(0, 0)
        self.main_splitter.setStretchFactor(1, 1)
        self.main_splitter.setStretchFactor(2, 0)
        self.main_splitter.setSizes([230, 820, 0])
        parent_layout.addWidget(self.main_splitter, 1)

        self.search.textChanged.connect(lambda: self._filter_timer.start())
        self.kind.currentIndexChanged.connect(self._on_kind_combo_changed)
        self.sort_combo.currentIndexChanged.connect(self._filter)

    def _build_bottom_bar(self, parent_layout):
        parent_layout.addWidget(sep())

        footer = QtWidgets.QFrame()
        footer.setObjectName('polyhaven_footer')
        footer.setFrameShape(_NO_FRAME)
        footer.setStyleSheet(
            f'QFrame#polyhaven_footer {{'
            f' background: {theme.card_bg};'
            f' border: 1px solid {theme.section_border};'
            f' border-radius: {theme.card_radius}px;'
            f'}}'
        )
        fl = QtWidgets.QVBoxLayout(footer)
        fl.setContentsMargins(theme.gap_lg, theme.gap_md, theme.gap_lg, theme.gap_md)
        fl.setSpacing(theme.gap_md)

        # Row 1: Asset Selection Info + Resolution + Format + Save Directory
        cfg_row = QtWidgets.QHBoxLayout()
        cfg_row.setSpacing(theme.gap_md)

        sel_strip = QtWidgets.QHBoxLayout()
        sel_strip.setSpacing(theme.gap_sm)
        self.preview_thumb = QtWidgets.QLabel()
        self.preview_thumb.setFixedSize(34, 34)
        self.preview_thumb.setAlignment(_ALIGN_C)
        self.preview_thumb.setStyleSheet(theme.thumbnail_style())
        self.preview_thumb.setVisible(False)
        title_col = QtWidgets.QVBoxLayout()
        title_col.setSpacing(1)
        self.title = QtWidgets.QLabel('Select an asset to configure export')
        title_font = QtGui.QFont(self.title.font())
        title_font.setBold(True)
        self.title.setFont(title_font)
        self.asset_meta = QtWidgets.QLabel('')
        self.asset_meta.setStyleSheet(theme.muted_label_style())
        title_col.addWidget(self.title)
        title_col.addWidget(self.asset_meta)
        sel_strip.addWidget(self.preview_thumb)
        sel_strip.addLayout(title_col)
        cfg_row.addLayout(sel_strip)
        cfg_row.addStretch(0)

        lbl_res = micro_hdr('RES')
        self.resolution = QtWidgets.QComboBox()
        self.resolution.setMinimumWidth(68)
        self.resolution.currentTextChanged.connect(self._on_user_resolution_changed)

        lbl_fmt = micro_hdr('FORMAT')
        self.format = QtWidgets.QComboBox()
        self.format.setMinimumWidth(116)
        self.format.currentIndexChanged.connect(self._on_user_format_changed)

        lbl_dest = micro_hdr('SAVE TO')
        self.save_dir_edit = QtWidgets.QLineEdit()
        self.save_dir_edit.setPlaceholderText('Target folder within your SoulAssetLib libraries…')
        self.save_dir_edit.setToolTip('Target folder within your asset libraries where downloaded assets will be saved.')
        self.save_dir_edit.textChanged.connect(self._on_save_dir_changed)

        self.btn_browse_save_dir = QtWidgets.QPushButton('Browse…')
        self.btn_browse_save_dir.setStyleSheet(theme.secondary_btn_style())
        self.btn_browse_save_dir.setToolTip('Browse asset libraries and folders.')
        self.btn_browse_save_dir.clicked.connect(self._browse_save_dir)

        cfg_row.addWidget(lbl_res)
        cfg_row.addWidget(self.resolution)
        cfg_row.addWidget(lbl_fmt)
        cfg_row.addWidget(self.format)
        cfg_row.addWidget(lbl_dest)
        cfg_row.addWidget(self.save_dir_edit, 1)
        cfg_row.addWidget(self.btn_browse_save_dir)
        fl.addLayout(cfg_row)

        # Keep compatibility hidden widgets for existing programmatic callers
        self.destination = QtWidgets.QComboBox()
        self.destination.setVisible(False)
        self.folder_combo = QtWidgets.QComboBox()
        self.folder_combo.setVisible(False)
        self.btn_browse_folder = self.btn_browse_save_dir
        self.dest_preview = QtWidgets.QLabel('')
        self.dest_preview.setVisible(False)

        # Row 2: Progress + Status/Summary + Primary Action Buttons
        act_row = QtWidgets.QHBoxLayout()
        act_row.setSpacing(theme.gap_md)

        info_col = QtWidgets.QVBoxLayout()
        info_col.setSpacing(3)
        stat_line = QtWidgets.QHBoxLayout()
        stat_line.setSpacing(theme.gap_md)
        self.summary = QtWidgets.QLabel('')
        self.status = QtWidgets.QLabel('Click any Poly Haven card to inspect details & download.')
        self.status.setStyleSheet(theme.muted_label_style())
        stat_line.addWidget(self.summary)
        stat_line.addWidget(self.status, 1)
        info_col.addLayout(stat_line)

        self.bar = QtWidgets.QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setValue(0)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(5)
        self.bar.setStyleSheet(
            f'QProgressBar {{ background: {theme.bg_sunken}; border: none; border-radius: 2px; }}'
            f'QProgressBar::chunk {{ background: {theme.accent}; border-radius: 2px; }}'
        )
        info_col.addWidget(self.bar)
        act_row.addLayout(info_col, 1)

        self.cancel = QtWidgets.QPushButton('Cancel')
        self.cancel.setStyleSheet(theme.secondary_btn_style())
        self.cancel.setEnabled(False)
        self.cancel.clicked.connect(self._cancel)

        self.btn_download_import = QtWidgets.QPushButton('Download && Import')
        self.btn_download_import.setStyleSheet(theme.secondary_btn_style())
        self.btn_download_import.setEnabled(False)
        self.btn_download_import.setToolTip('Download to target library and immediately import into active Houdini network.')
        self.btn_download_import.clicked.connect(lambda: self._download(auto_import=True))

        self.save = QtWidgets.QPushButton('Download to Library')
        self.save.setStyleSheet(theme.primary_btn_style())
        self.save.setEnabled(False)
        self.save.clicked.connect(lambda: self._download(auto_import=False))

        act_row.addWidget(self.cancel)
        act_row.addWidget(self.btn_download_import)
        act_row.addWidget(self.save)
        fl.addLayout(act_row)

        parent_layout.addWidget(footer)

    def _open_preview_sidebar_if_needed(self):
        if self.preview_sidebar.isHidden():
            self.preview_sidebar.setVisible(True)
            if not self._inspector_was_opened:
                self._inspector_was_opened = True
                sizes = self.main_splitter.sizes()
                total = sum(sizes) if sum(sizes) > 0 else max(900, self.width())
                left_w = sizes[0] if sizes else 230
                right_w = 285
                center_w = max(360, total - left_w - right_w)
                self.main_splitter.setSizes([left_w, center_w, right_w])

    def _copy_slug_to_clipboard(self, slug: str):
        cb = QtWidgets.QApplication.clipboard()
        if cb is not None and slug:
            cb.setText(slug)
            self.status.setText(f'Copied asset ID "{slug}" to clipboard.')

    def _on_card_size_changed(self, value: int):
        self._card_delegate.set_card_edge(value)
        self._catalog_model.set_thumb_edge(value)
        self.results.scheduleDelayedItemsLayout()
        self.results.viewport().update()

    def _on_type_pill_clicked(self, kind_val):
        if self._syncing_filters:
            return
        idx = self.kind.findData(kind_val)
        if idx >= 0:
            self.kind.setCurrentIndex(idx)

    def _sync_type_pills(self, kind_val):
        btn = self.type_pills.get(kind_val)
        if btn is not None and not btn.isChecked():
            btn.setChecked(True)

    def _busy(self, busy):
        self.cancel.setEnabled(busy)
        can_dl = (not busy) and bool(self._options) and not self._downloading
        self.save.setEnabled(can_dl)
        self.btn_download_import.setEnabled(can_dl)
        for widget in (self.resolution, self.format, self.save_dir_edit, self.btn_browse_save_dir):
            widget.setEnabled(not self._downloading)

    def _start(self, task, handler, text):
        if self._job is not None:
            return False
        job = Job(task)
        self._job = job
        self._handler = handler
        _ACTIVE.add(job)
        job.result.connect(self._handle_result)
        job.failed.connect(self.status.setText)
        job.progress.connect(self._progress)
        job.finished.connect(self._finished)
        job.finished.connect(lambda: _ACTIVE.discard(job))
        job.finished.connect(job.deleteLater)
        self._busy(True)
        self.status.setText(text)
        self.bar.setRange(0, 0)
        job.start()
        return True

    @QtCore.Slot(object)
    def _handle_result(self, value):
        self._handler(value)

    def _finished(self):
        self._job = None
        self._downloading = False
        self._busy(False)
        self.bar.setRange(0, 100)
        if self._close_pending:
            self.close()
        elif self._pending:
            slug, self._pending = self._pending, None
            self._select(slug)

    def _on_card_clicked(self, index: QtCore.QModelIndex):
        if index.isValid():
            slug = index.data(_ROLE_USER)
            if slug:
                self._select(slug)

    def _on_grid_selection_changed(self, selected, _deselected):
        indexes = selected.indexes() if hasattr(selected, 'indexes') else []
        if indexes:
            slug = indexes[0].data(_ROLE_USER)
            if slug:
                self._select(slug)

    def _on_card_double_clicked(self, index: QtCore.QModelIndex):
        if not index.isValid() or self._downloading:
            return
        slug = index.data(_ROLE_USER)
        if not slug:
            return
        if not self._details or self._details[0] != slug or not self._options:
            self._select(slug)
            self._pending_download_after_select = (slug, False)
            return
        self._download(auto_import=False)

    def _on_grid_context_menu(self, pos: QtCore.QPoint):
        idx = self.results.indexAt(pos)
        if not idx.isValid():
            return
        slug = idx.data(_ROLE_USER)
        if not slug:
            return
        if not self._details or self._details[0] != slug:
            self._select(slug)
        menu = QtWidgets.QMenu(self.results)
        act_dl = menu.addAction('Download to Library')
        act_dl_imp = menu.addAction('Download && Import into Scene')
        menu.addSeparator()
        act_web = menu.addAction('Open on Poly Haven Website')
        act_copy = menu.addAction('Copy Asset ID')
        exec_fn = getattr(menu, 'exec', None) or menu.exec_
        action = exec_fn(self.results.mapToGlobal(pos))
        if action is None:
            return
        if action is act_dl:
            if self._details and self._details[0] == slug and self._options:
                self._download(auto_import=False)
            else:
                self._pending_download_after_select = (slug, False)
        elif action is act_dl_imp:
            if self._details and self._details[0] == slug and self._options:
                self._download(auto_import=True)
            else:
                self._pending_download_after_select = (slug, True)
        elif action is act_web:
            webbrowser.open(ph.WEBSITE + '/a/' + slug)
        elif action is act_copy:
            self._copy_slug_to_clipboard(slug)

    def _update_selected_preview(self, slug: str, info: dict):
        # Immediately display cached grid thumbnail while fetching sharp 512px inspector preview & carousel
        pm = self._catalog_model.cached_pixmap(slug)
        if pm is not None and not pm.isNull():
            self.preview_thumb.setPixmap(pm.scaled(32, 32, _KEEP_AR, _SMOOTH))
            self.preview_thumb.setVisible(True)
        else:
            self.preview_thumb.setText('…')
            self.preview_thumb.setVisible(True)

        hi_path = self._thumb_loader._disk_cache_path(slug, 512)
        hi_pm = None
        kind = info.get('type') if isinstance(info, dict) else None
        prefer_png = kind in (1, 2)
        if hi_path.is_file():
            loaded = QtGui.QPixmap(str(hi_path))
            if not loaded.isNull() and (not prefer_png or loaded.hasAlphaChannel()):
                hi_pm = loaded
                self.preview_thumb.setPixmap(loaded.scaled(32, 32, _KEEP_AR, _SMOOTH))

        if self._gallery_slug != slug:
            self._gallery_slug = slug
            self._gallery_gen += 1
            g_gen = self._gallery_gen
            self.preview_sidebar.reset_carousel(hi_pm or pm)

            def _fetch_all():
                from concurrent.futures import ThreadPoolExecutor
                if hi_pm is None:
                    img0 = self._thumb_loader._fetch_one(slug, info, 512, fetch_size=512)
                    if img0 is not None and not img0.isNull():
                        self._thumb_ready_single.emit(slug, img0)
                if self._thumb_loader._cancel.is_set() or g_gen != self._gallery_gen:
                    return
                gallery_urls = ph.fetch_preview_gallery(slug, info=info, cache_dir=str(self._cache_dir))
                total = len(gallery_urls)
                gallery_dir = self._thumb_loader._thumbs_dir / 'gallery'

                def _fetch_slide(idx_url):
                    idx, url = idx_url
                    if self._thumb_loader._cancel.is_set() or g_gen != self._gallery_gen:
                        return
                    slide_img = None
                    cache_file = gallery_dir / f'{slug}_{idx}.png'
                    needs_alpha = (kind == 2) or (kind == 1 and '/thumbs/' in url)
                    if cache_file.is_file():
                        try:
                            if cache_file.stat().st_size > 128:
                                loaded_s = QtGui.QImage(str(cache_file))
                                if not loaded_s.isNull() and (not needs_alpha or loaded_s.hasAlphaChannel()):
                                    slide_img = loaded_s
                        except OSError:
                            pass
                    if slide_img is None:
                        try:
                            raw = self._thumb_loader._fetch_bytes_keepalive(url)
                            slide_img = self._thumb_loader._decode_bytes(raw)
                            if slide_img is not None and not slide_img.isNull():
                                gallery_dir.mkdir(parents=True, exist_ok=True)
                                tmp_s = cache_file.with_name(cache_file.name + '.tmp.png')
                                slide_img.save(str(tmp_s), 'PNG')
                                os.replace(str(tmp_s), str(cache_file))
                        except Exception:
                            slide_img = None
                    if slide_img is not None and not slide_img.isNull() and g_gen == self._gallery_gen:
                        if max(slide_img.width(), slide_img.height()) > 512:
                            slide_img = slide_img.scaled(512, 512, _KEEP_AR, _SMOOTH)
                        self._gallery_slide_ready.emit(slug, g_gen, idx, total, slide_img)

                with ThreadPoolExecutor(max_workers=4) as pool:
                    list(pool.map(_fetch_slide, enumerate(gallery_urls)))

            threading.Thread(target=_fetch_all, daemon=True).start()

    @QtCore.Slot(str, int, int, int, object)
    def _on_gallery_slide_loaded(self, slug: str, gen: int, idx: int, total: int, img):
        if gen == self._gallery_gen and self._gallery_slug == slug and isinstance(img, QtGui.QImage) and not img.isNull():
            pm = QtGui.QPixmap.fromImage(img)
            self.preview_sidebar.set_carousel_slide(idx, total, pm)
            if idx == 0:
                self.preview_thumb.setPixmap(pm.scaled(32, 32, _KEEP_AR, _SMOOTH))

    @QtCore.Slot(str, object)
    def _on_single_thumb_loaded(self, slug: str, img):
        active_match = (self._details and self._details[0] == slug) or (getattr(self, '_selecting_slug', None) == slug)
        if active_match and isinstance(img, QtGui.QImage) and not img.isNull():
            pm = QtGui.QPixmap.fromImage(img)
            self.preview_thumb.setPixmap(pm.scaled(32, 32, _KEEP_AR, _SMOOTH))
            if not self.preview_sidebar._slides:
                self.preview_sidebar.set_pixmap(pm)

    def _apply_instant_type_defaults(self, slug: str, info: dict):
        """Show smart resolution/format defaults right on card click before /files arrives."""
        kind = info.get('type') if isinstance(info, dict) else None
        def_res, def_fmts = _SMART_DEFAULTS.get(kind, ('4K', ('EXR', 'JPG')))
        prev_sync = self._syncing_combos
        self._syncing_combos = True
        b_res = QtCore.QSignalBlocker(self.resolution)
        b_fmt = QtCore.QSignalBlocker(self.format)
        try:
            self.resolution.clear()
            self.resolution.addItems(['1K', '2K', '4K', '8K'])
            idx_r = self.resolution.findText(self._preferred_res)
            if idx_r < 0:
                idx_r = self.resolution.findText(def_res)
            if idx_r >= 0:
                self.resolution.setCurrentIndex(idx_r)
            self.format.clear()
            for fmt in def_fmts:
                self.format.addItem(fmt, None)
            if self._preferred_fmt:
                idx_f = self.format.findText(self._preferred_fmt)
                if idx_f >= 0:
                    self.format.setCurrentIndex(idx_f)
        finally:
            del b_fmt, b_res
            self._syncing_combos = prev_sync

    def _manifest_cache_dir(self) -> str:
        dest = self.get_destination_folder()
        lib = self._find_library_for_path(dest) if dest else None
        if lib and lib[1] and os.path.isdir(lib[1]):
            return os.path.join(lib[1], '.soulassetlib', 'polyhaven', 'manifest_cache')
        return str(self._cache_dir / 'manifest_cache')

    def _select(self, slug):
        if self._downloading:
            return
        cat_info = self._catalog.get(slug) if isinstance(self._catalog, dict) else None
        is_local = slug in self._catalog_model._downloaded_slugs

        if isinstance(cat_info, dict):
            self._open_preview_sidebar_if_needed()
            self.preview_sidebar.set_asset(slug, cat_info, is_local)

        if self._details and self._details[0] == slug and self._options:
            if isinstance(cat_info, dict):
                self._update_selected_preview(slug, cat_info)
            return

        self._select_gen += 1
        gen = self._select_gen
        self._selecting_slug = slug
        self._options = []
        self._details = None
        self.save.setEnabled(False)
        self.btn_download_import.setEnabled(False)

        if isinstance(cat_info, dict):
            self.title.setText((cat_info.get('name') or slug) + ' (loading…)')
            self._apply_instant_type_defaults(slug, cat_info)
            self._update_selected_preview(slug, cat_info)
            cats = [c for c in (cat_info.get('categories') or ()) if not c.startswith('collection:')]
            parts = [_TYPE_LABELS.get(cat_info.get('type'), 'ASSET')]
            res_str = _format_res(cat_info)
            if res_str:
                parts.append('up to ' + res_str)
            if cats:
                parts.append(', '.join(cats[:3]))
            self.asset_meta.setText(' · '.join(parts))
        else:
            self.resolution.clear()
            self.format.clear()
            self.title.setText('Loading ' + slug + '…')

        self.summary.setText('Fetching variants…')
        manifest_dir = self._manifest_cache_dir()

        if self._job is not None:
            self._pending = slug
            return

        if self._meta_job is not None:
            try:
                self._meta_job.cancel.set()
            except Exception:
                pass
            self._meta_job = None

        job = Job(lambda client, report: client.details(slug, known_info=cat_info, manifest_cache_dir=manifest_dir))
        self._meta_job = job
        _ACTIVE.add(job)
        job.result.connect(lambda val, g=gen, j=job: self._on_meta_loaded(val, g, j))
        job.failed.connect(lambda err, g=gen: self.status.setText(err) if g == self._select_gen else None)
        job.finished.connect(lambda j=job: self._on_meta_finished(j))
        job.finished.connect(lambda j=job: _ACTIVE.discard(j))
        job.finished.connect(job.deleteLater)
        self.status.setText('Reading available files…')
        job.start()

    def _on_meta_loaded(self, details, gen: int, job):
        if gen != self._select_gen:
            return
        self._loaded(details)
        pending_dl = getattr(self, '_pending_download_after_select', None)
        if pending_dl and pending_dl[0] == details[0]:
            self._pending_download_after_select = None
            self._download(auto_import=pending_dl[1])

    def _on_meta_finished(self, job):
        if self._meta_job is job:
            self._meta_job = None

    def _loaded(self, details):
        self._details = details
        slug, info, self._options = details
        self._open_preview_sidebar_if_needed()
        is_local = slug in self._catalog_model._downloaded_slugs
        self.preview_sidebar.set_asset(slug, info if isinstance(info, dict) else {}, is_local)

        self.title.setText(info.get('name') or slug)
        cats = [c for c in (info.get('categories') or []) if not c.startswith('collection:')]
        parts = [_TYPE_LABELS.get(info.get('type'), 'asset')]
        res_str = _format_res(info)
        if res_str:
            parts.append('up to ' + res_str)
        if cats:
            parts.append(', '.join(cats[:3]))
        self.asset_meta.setText(' · '.join(parts))
        self._update_selected_preview(slug, info)

        prev_sync = self._syncing_combos
        self._syncing_combos = True
        b_res = QtCore.QSignalBlocker(self.resolution)
        try:
            self.resolution.clear()
            res_items = list(dict.fromkeys(o.resolution.upper() for o in self._options))
            self.resolution.addItems(res_items)
            kind = info.get('type') if isinstance(info, dict) else None
            def_res = _SMART_DEFAULTS.get(kind, ('4K', ()))[0]
            pref_res = self._preferred_tex_res if kind in (1, 2) and self._preferred_tex_res else self._preferred_res
            idx = self.resolution.findText(self._preferred_res) if self._preferred_res else -1
            if idx < 0:
                idx = self.resolution.findText(pref_res)
            if idx < 0:
                idx = self.resolution.findText(def_res)
            if idx < 0:
                idx = self.resolution.findText('2K')
            if idx >= 0:
                self.resolution.setCurrentIndex(idx)
        finally:
            del b_res
            self._syncing_combos = prev_sync

        self._formats()
        can_dl = bool(self._options) and not self._downloading
        self.save.setEnabled(can_dl)
        self.btn_download_import.setEnabled(can_dl)
        self.status.setText('Ready to download.')

    def apply_preferences(self, model_fmt: str = '', tex_res: str = '', preferred_maps=None):
        """Apply global SoulAssetLib Poly Haven preferences cleanly without clobbering mid-download state."""
        if model_fmt:
            self._preferred_model_fmt = str(model_fmt).upper()
        if tex_res:
            self._preferred_tex_res = str(tex_res).upper()
            if not self._preferred_res:
                self._preferred_res = self._preferred_tex_res
        if preferred_maps is not None:
            self._preferred_maps = set(preferred_maps)
        if self._details and not self._downloading:
            raw_opt = self._raw_option()
            if raw_opt is not None:
                self.preview_sidebar._map_channels_key = None
                self.preview_sidebar.set_available_maps(ph.option_channels(raw_opt), self._preferred_maps)
                self._plan()

    def _on_user_resolution_changed(self, text: str):
        if not self._syncing_combos and text:
            self._preferred_res = text
            self.settings.setValue('resolution', text)
        self._formats()

    def _on_user_format_changed(self, *args):
        if not self._syncing_combos:
            fmt_txt = self.format.currentText()
            if fmt_txt:
                self._preferred_fmt = fmt_txt
                self.settings.setValue('format', fmt_txt)
        self._plan()

    def _match_preferred_model_format_index(self, pref_fmt: str) -> int:
        if not pref_fmt:
            return -1
        p = pref_fmt.upper()
        aliases = ('USDC', 'USDZ', 'USD') if p in ('USD', 'USDC', 'USDZ') else (p,)
        for a in aliases:
            idx = self.format.findText(a)
            if idx >= 0:
                return idx
        return -1

    def _formats(self, *args):
        prev_sync = self._syncing_combos
        self._syncing_combos = True
        b_fmt = QtCore.QSignalBlocker(self.format)
        try:
            self.format.clear()
            cur_res = self.resolution.currentText()
            for index, option in enumerate(self._options):
                if option.resolution.upper() == cur_res:
                    self.format.addItem(option.format, index)
            if self.format.count() > 0:
                kind = (self._details[1] or {}).get('type') if self._details else None
                idx = -1
                if kind == 2 and self._preferred_model_fmt:
                    idx = self._match_preferred_model_format_index(self._preferred_model_fmt)
                if idx < 0 and self._preferred_fmt:
                    idx = self.format.findText(self._preferred_fmt)
                if idx < 0 and self._details:
                    for fallback_fmt in _SMART_DEFAULTS.get(kind, ('4K', ()))[1]:
                        idx = self.format.findText(fallback_fmt)
                        if idx >= 0:
                            break
                if idx >= 0:
                    self.format.setCurrentIndex(idx)
        finally:
            del b_fmt
            self._syncing_combos = prev_sync
        self._plan()

    def _raw_option(self):
        index = self.format.currentData()
        return self._options[index] if index is not None and index < len(self._options) else None

    def _option(self):
        raw = self._raw_option()
        if raw is None:
            return None
        selected_maps = self.preview_sidebar.selected_map_channels()
        if selected_maps is not None and self.preview_sidebar._slug == (self._details[0] if self._details else None):
            return ph.filter_option_files(raw, selected_maps)
        if self._preferred_maps is not None:
            return ph.filter_option_files(raw, self._preferred_maps)
        return raw

    def _plan(self, *args):
        raw = self._raw_option()
        if raw is None:
            self.preview_sidebar.set_available_maps([], self._preferred_maps)
            self.summary.setText('')
            return
        if self._details and self.preview_sidebar._slug == self._details[0]:
            self.preview_sidebar.set_available_maps(ph.option_channels(raw), self._preferred_maps)
        option = self._option()
        if not option:
            self.summary.setText('')
            return
        total_bytes = sum(f.size for f in option.files)
        text = '{} files · {:.1f} MB'.format(len(option.files), total_bytes / 1048576)
        if option.format == 'BLEND':
            text += ' · Blender-to-USD conversion on import'
        elif 'preferred' in option.format:
            text += ' · Preferred map format when available'
        self.summary.setText(text)
        self.summary.setToolTip('\n'.join(f.path for f in option.files))

    @staticmethod
    def _find_subfolders(lib_root: str, max_depth: int = 4):
        from . import fs_utils
        return fs_utils.find_subfolders(lib_root, max_depth)

    def get_destination_folder(self) -> str:
        from .library_folder_dialog import expand_library_var_path
        from . import library_paths
        raw = self.save_dir_edit.text().strip()
        if not raw:
            return ''
        user_libs = getattr(self, '_user_libs', [])
        expanded = expand_library_var_path(raw, user_libs)
        if not expanded:
            return ''
        if not os.path.isabs(expanded):
            if user_libs:
                root = library_paths.root(user_libs[0])
                if root:
                    expanded = os.path.join(root, expanded)
            elif getattr(self, '_libraries', []):
                expanded = os.path.join(self._libraries[0][1], expanded)
        return str(Path(expanded).resolve())

    def _find_library_for_path(self, folder: str):
        if not folder:
            return None
        c_folder = os.path.normcase(os.path.normpath(folder))
        from . import library_paths
        for lib in getattr(self, '_user_libs', []):
            if not isinstance(lib, dict) or lib.get('read_only', False):
                continue
            root = library_paths.root(lib)
            if not root:
                continue
            c_root = os.path.normcase(os.path.normpath(root))
            c_root_sep = c_root if c_root.endswith(os.sep) else c_root + os.sep
            if c_folder == c_root or c_folder.startswith(c_root_sep):
                return lib.get('name', ''), root
        for name, root in getattr(self, '_libraries', []):
            if not root:
                continue
            c_root = os.path.normcase(os.path.normpath(root))
            c_root_sep = c_root if c_root.endswith(os.sep) else c_root + os.sep
            if c_folder == c_root or c_folder.startswith(c_root_sep):
                return name, root
        return None

    def _on_save_dir_changed(self, *args):
        dest = self.get_destination_folder()
        if dest:
            lib_info = self._find_library_for_path(dest)
            if lib_info:
                self.save_dir_edit.setToolTip(f"Destination: {dest}\nLibrary: {lib_info[0]}")
                idx = self.destination.findText(lib_info[0])
                if idx >= 0:
                    self.destination.blockSignals(True)
                    self.destination.setCurrentIndex(idx)
                    self.destination.blockSignals(False)
                self._refresh_downloaded_badges([lib_info[1]])
            else:
                self.save_dir_edit.setToolTip(f"Destination: {dest}\nWarning: Not inside an asset library")
        else:
            self.save_dir_edit.setToolTip('')

    def _refresh_downloaded_badges(self, roots=None):
        roots = roots or [r for _, r in getattr(self, '_libraries', ()) if r]
        slugs = ph.scan_downloaded_slugs(roots)
        self._catalog_model.set_downloaded_slugs(slugs)

    def _browse_save_dir(self):
        from .library_folder_dialog import pick_library_folder
        cur = self.save_dir_edit.text().strip()
        chosen = pick_library_folder(
            self,
            getattr(self, '_user_libs', []),
            current_path=cur,
            title='Select Save Directory',
            prompt='Choose an existing folder or create a new folder within your asset libraries:',
        )
        if chosen:
            self.save_dir_edit.setText(chosen)
            self._on_save_dir_changed()

    def _browse_dest_folder(self):
        self._browse_save_dir()

    def _update_dest_preview(self, *args):
        self._on_save_dir_changed()

    def _library_changed(self, *args, target_subfolder=None):
        pass

    def set_libraries(self, libraries, current_folder=None, user_libs=None):
        from .library_folder_dialog import relativize_path_to_library_var
        parsed_libs = []
        for item in (libraries or []):
            if isinstance(item, (tuple, list)) and len(item) == 2:
                parsed_libs.append((item[0], item[1]))
            elif isinstance(item, dict):
                parsed_libs.append((item.get('name', ''), item.get('path', '')))
            elif isinstance(item, str):
                parsed_libs.append((os.path.basename(item) or item, item))
        self._libraries = parsed_libs
        if user_libs is not None:
            self._user_libs = list(user_libs)
        elif getattr(self.parent(), '_user_libs', None) is not None:
            self._user_libs = list(self.parent()._user_libs)
        else:
            self._user_libs = [{'name': name, 'path': root} for name, root in self._libraries]

        self.destination.blockSignals(True)
        self.destination.clear()
        for name, root in self._libraries:
            self.destination.addItem(name, root)
        self.destination.blockSignals(False)

        if not self._libraries and not self._user_libs:
            self.status.setText('No writable libraries are registered. Configure one in Libraries first.')
            self.save_dir_edit.setEnabled(False)
            self.btn_browse_save_dir.setEnabled(False)
            return

        self.save_dir_edit.setEnabled(True)
        self.btn_browse_save_dir.setEnabled(True)

        saved_dir = str(self.settings.value('save_directory', ''))
        path_to_show = ''

        if current_folder and os.path.isdir(str(current_folder)):
            if self._find_library_for_path(str(current_folder)):
                path_to_show = relativize_path_to_library_var(str(current_folder), self._user_libs)

        if not path_to_show and saved_dir:
            dest = self.get_destination_folder()
            if self._find_library_for_path(dest):
                path_to_show = saved_dir

        if not path_to_show:
            legacy_lib = str(self.settings.value('library', ''))
            legacy_sub = str(self.settings.value('subfolder', ''))
            for name, root in self._libraries:
                if name == legacy_lib and root:
                    target = os.path.join(root, legacy_sub) if legacy_sub else root
                    path_to_show = relativize_path_to_library_var(target, self._user_libs)
                    break

        if not path_to_show and self._libraries:
            first_root = self._libraries[0][1]
            if first_root:
                path_to_show = relativize_path_to_library_var(first_root, self._user_libs)

        self.save_dir_edit.setText(path_to_show)
        self._on_save_dir_changed()
        self._refresh_downloaded_badges()

    def _download(self, auto_import: bool = False):
        option = self._option()
        if not option or not self._details:
            return
        dest_folder = self.get_destination_folder()
        if not dest_folder:
            self.status.setText('Please choose a save directory.')
            return

        lib_match = self._find_library_for_path(dest_folder)
        if not lib_match:
            self.status.setText('Save directory must be inside an enabled, writable asset library.')
            return
        lib_name, lib_root = lib_match

        try:
            os.makedirs(dest_folder, exist_ok=True)
        except OSError as exc:
            self.status.setText('Could not create destination folder: ' + str(exc))
            return

        slug, info, _ = self._details
        self.settings.setValue('save_directory', self.save_dir_edit.text().strip())
        self.settings.setValue('library', lib_name)
        try:
            rel = os.path.relpath(dest_folder, lib_root).replace('\\', '/')
            self.settings.setValue('subfolder', '' if rel == '.' else rel)
        except Exception:
            pass
        if self.resolution.currentText():
            self._preferred_res = self.resolution.currentText()
            self.settings.setValue('resolution', self._preferred_res)
        if self.format.currentText():
            self._preferred_fmt = self.format.currentText()
            self.settings.setValue('format', self._preferred_fmt)
        self._pending = None
        self._downloading = True
        self._start(lambda client, report: ph.download(client, slug, info, option, dest_folder, report),
                    lambda folder: self._saved(lib_root, folder, slug, auto_import=auto_import),
                    'Downloading ' + slug + '…')

    def _saved(self, root, folder, slug='', auto_import: bool = False):
        self.bar.setRange(0, 100)
        self.bar.setValue(100)
        if slug:
            self._catalog_model.mark_downloaded(slug)
            info = self._catalog.get(slug) if isinstance(self._catalog, dict) else {}
            if not self.preview_sidebar.isHidden() and self.preview_sidebar._slug == slug:
                self.preview_sidebar.set_asset(slug, info or {}, True)
        if auto_import and slug:
            self.status.setText('Saved to ' + folder + '. Importing into Houdini…')
            self.download_and_import_requested.emit(root, folder, slug)
        else:
            self.status.setText('Saved to ' + folder + '. Refreshing the asset library…')
            self.downloaded.emit(root, folder)

    def _progress(self, current, total, name):
        if total:
            self.bar.setRange(0, 100)
            self.bar.setValue(min(99, int(current * 100 / total)))
        self.status.setText('Downloading {} · {:.1f} MB'.format(name, current / 1048576))

    def _cancel(self):
        if self._job:
            self._pending = None
            self._job.cancel.set()
            self.status.setText('Cancelling… waiting for the current network read to return.')

    def _catalog_load(self, force: bool = False):
        if not force:
            cached = ph.load_cached_catalog(self._cache_dir)
            if cached:
                self._catalog_loaded(cached, save_disk=False)
                return

        def _fetch(client, report):
            assets = client.json('/assets')
            ph.save_cached_catalog(self._cache_dir, assets)
            return assets

        self._start(_fetch, lambda assets: self._catalog_loaded(assets, save_disk=False),
                    'Loading Poly Haven catalog…')

    def _build_catalog_index(self):
        indexed = []
        for slug, info in self._catalog.items():
            if not isinstance(info, dict):
                continue
            cats = frozenset(c for c in (info.get('categories') or ()) if isinstance(c, str) and c)
            tags = frozenset(t.lower() for t in (info.get('tags') or ()) if isinstance(t, str) and t)
            name = info.get('name') or slug
            blob = ' '.join([slug, name, *cats, *tags]).casefold()
            dl_cnt = int(info.get('download_count') or 0)
            pub_ts = int(info.get('date_published') or 0)
            mr = info.get('max_resolution')
            max_px = max((int(v) for v in mr if isinstance(v, (int, float))), default=0) if isinstance(mr, (list, tuple)) else 0
            indexed.append((slug, info, cats, tags, blob, dl_cnt, pub_ts, max_px, name.lower()))
        self._catalog_index = indexed

    def _catalog_loaded(self, assets, save_disk: bool = True):
        self._catalog = assets or {}
        if save_disk and self._catalog:
            ph.save_cached_catalog(self._cache_dir, self._catalog)
        self._build_catalog_index()
        self._rebuild_category_tree()
        self._refresh_downloaded_badges()
        self._filter()
        self.status.setText('Catalog ready ({:,} assets). Click any card to inspect & download.'.format(len(self._catalog_index)))

    def _make_tree_node(self, parent_or_tree, label: str, count: int, depth: int, key) -> QtWidgets.QTreeWidgetItem:
        count_txt = f'{count:,}' if count >= 0 else ''
        item = QtWidgets.QTreeWidgetItem(parent_or_tree, [label, count_txt])
        item.setData(0, _ROLE_USER, key)
        item.setTextAlignment(1, _ALIGN_R)
        muted_brush = QtGui.QBrush(theme_qcolor(theme.text_muted))
        item.setForeground(1, muted_brush)
        font = QtGui.QFont(self.cat_tree.font())
        if depth == 0:
            font.setBold(True)
            _pct = QtGui.QFont.SpacingType.PercentageSpacing if _QT6 else QtGui.QFont.PercentageSpacing
            font.setLetterSpacing(_pct, 103)
        elif depth >= 2:
            item.setForeground(0, muted_brush)
        item.setFont(0, font)
        if len(count_txt) > len(self.cat_tree._widest_count):
            self.cat_tree._widest_count = count_txt
        return item

    def _rebuild_category_tree(self):
        expanded_keys = self.cat_tree.snapshot_expansion()
        prev_item = self.cat_tree.currentItem()
        prev_key = prev_item.data(0, _ROLE_USER) if prev_item is not None else None

        self._syncing_filters = True
        try:
            self.cat_tree.clear()
            self.cat_tree._widest_count = ''
            all_count = len(self._catalog_index)
            root_all = self._make_tree_node(self.cat_tree, 'All Assets', all_count, 0, (None, '', ''))

            tree_data = ph.extract_category_tree(self._catalog)
            select_item = root_all

            for kind_val, label in ((0, 'HDRIs'), (1, 'Textures'), (2, 'Models')):
                t_info = tree_data.get(kind_val) or {'count': 0, 'categories': [], 'collections': []}
                t_key = (kind_val, '', '')
                t_node = self._make_tree_node(self.cat_tree, label, t_info['count'], 0, t_key)
                if t_key == prev_key:
                    select_item = t_node

                for cat_info in t_info['categories']:
                    cat = cat_info['name']
                    cnt = cat_info['count']
                    c_key = (kind_val, cat, '')
                    c_node = self._make_tree_node(t_node, cat.title(), cnt, 1, c_key)
                    if c_key == prev_key:
                        select_item = c_node
                    for subcat, sub_cnt in cat_info.get('subcategories', ()):
                        s_key = (kind_val, cat, subcat)
                        s_node = self._make_tree_node(c_node, subcat.title(), sub_cnt, 2, s_key)
                        if s_key == prev_key:
                            select_item = s_node
                    if c_key in expanded_keys:
                        c_node.setExpanded(True)

                collections = t_info['collections']
                if collections:
                    col_key = (kind_val, '__collections__', '')
                    col_parent = self._make_tree_node(t_node, 'Collections', len(collections), 1, col_key)
                    for col_cat, col_cnt in collections:
                        nice = col_cat.split(':', 1)[1].strip().replace('_', ' ').title()
                        item_key = (kind_val, col_cat, '')
                        c_node = self._make_tree_node(col_parent, nice, col_cnt, 2, item_key)
                        if item_key == prev_key:
                            select_item = c_node
                    if col_key in expanded_keys:
                        col_parent.setExpanded(True)

                if not expanded_keys or t_key in expanded_keys:
                    t_node.setExpanded(True)

            self.cat_tree.size_count_column(self.cat_tree._widest_count)
            self.cat_tree.setCurrentItem(select_item)
        finally:
            self._syncing_filters = False
        if select_item is not None and not self._nav_history:
            k = select_item.data(0, _ROLE_USER)
            if isinstance(k, tuple):
                self._record_nav_history(k)

    def _on_category_selected(self, current, _previous):
        if self._syncing_filters or current is None:
            return
        data = current.data(0, _ROLE_USER)
        if not isinstance(data, tuple) or len(data) != 3:
            return
        kind_val, cat, subcat = data
        self._active_category = '' if cat == '__collections__' else cat
        self._active_subcategory = subcat
        self._syncing_filters = True
        try:
            idx = self.kind.findData(kind_val)
            if idx >= 0 and self.kind.currentIndex() != idx:
                self.kind.setCurrentIndex(idx)
            self._sync_type_pills(kind_val)
        finally:
            self._syncing_filters = False
        self._record_nav_history((kind_val, cat, subcat))
        self._filter()

    def _record_nav_history(self, nav_key: tuple):
        if self._nav_hist_suppress or not isinstance(nav_key, tuple):
            return
        if self._nav_hist_idx >= 0 and self._nav_hist_idx < len(self._nav_history):
            if self._nav_history[self._nav_hist_idx] == nav_key:
                return
            self._nav_history = self._nav_history[:self._nav_hist_idx + 1]
        self._nav_history.append(nav_key)
        if len(self._nav_history) > 50:
            self._nav_history = self._nav_history[-50:]
        self._nav_hist_idx = len(self._nav_history) - 1

    def _apply_nav_history_key(self, nav_key: tuple):
        kind_val, cat, subcat = nav_key
        self._nav_hist_suppress = True
        try:
            target = None
            def _find(parent_item):
                for i in range(parent_item.childCount()):
                    c = parent_item.child(i)
                    if c.data(0, _ROLE_USER) == nav_key:
                        return c
                    found = _find(c)
                    if found is not None:
                        return found
                return None
            target = _find(self.cat_tree.invisibleRootItem())
            if target is not None:
                self.cat_tree.setCurrentItem(target)
                return True
        finally:
            self._nav_hist_suppress = False
        return False

    def navigate_back(self) -> bool:
        lb = getattr(self.preview_sidebar, '_lightbox', None)
        if lb is not None and lb.isVisible():
            lb.step(-1)
            return True
        if self._nav_hist_idx > 0:
            self._nav_hist_idx -= 1
            return self._apply_nav_history_key(self._nav_history[self._nav_hist_idx])
        return False

    def navigate_forward(self) -> bool:
        lb = getattr(self.preview_sidebar, '_lightbox', None)
        if lb is not None and lb.isVisible():
            lb.step(1)
            return True
        if 0 <= self._nav_hist_idx < len(self._nav_history) - 1:
            self._nav_hist_idx += 1
            return self._apply_nav_history_key(self._nav_history[self._nav_hist_idx])
        return False

    def eventFilter(self, obj, event):
        et = event.type()
        evt_press = QtCore.QEvent.Type.MouseButtonPress if _QT6 else QtCore.QEvent.MouseButtonPress
        if et == evt_press:
            btn = event.button()
            if btn == _BTN_BACK:
                if self.navigate_back():
                    return True
            elif btn == _BTN_FWD:
                if self.navigate_forward():
                    return True
        return super().eventFilter(obj, event)

    def _on_kind_combo_changed(self, *args):
        if self._syncing_filters:
            return
        kind_val = self.kind.currentData()
        self._active_category = ''
        self._active_subcategory = ''
        self._syncing_filters = True
        try:
            self._sync_type_pills(kind_val)
            for i in range(self.cat_tree.topLevelItemCount()):
                item = self.cat_tree.topLevelItem(i)
                if item.data(0, _ROLE_USER) == (kind_val, '', ''):
                    self.cat_tree.setCurrentItem(item)
                    break
        finally:
            self._syncing_filters = False
        self._record_nav_history((kind_val, '', ''))
        self._filter()

    def _filter(self, *args):
        query = self.search.text().casefold().split()
        kind = self.kind.currentData()
        active_cat = self._active_category
        active_sub = self._active_subcategory
        sort_mode = self.sort_combo.currentData() or 'popular'

        matched = []
        for row_tuple in self._catalog_index:
            slug, info, cats, tags, blob, dl_cnt, pub_ts, max_px, name_low = row_tuple
            if kind is not None and info.get('type') != kind:
                continue
            if active_cat and active_cat not in cats:
                continue
            if active_sub and active_sub not in cats and active_sub.lower() not in tags:
                continue
            if query and not all(word in blob for word in query):
                continue
            matched.append(row_tuple)

        if sort_mode == 'popular':
            matched.sort(key=lambda r: (-r[5], r[8]))
        elif sort_mode == 'newest':
            matched.sort(key=lambda r: (-r[6], r[8]))
        elif sort_mode == 'res':
            matched.sort(key=lambda r: (-r[7], r[8]))
        else:
            matched.sort(key=lambda r: r[8])

        model_items = []
        for slug, info, cats, _tags, _blob, _dl, _pub, max_px, _nlow in matched:
            cat_list = [c for c in (info.get('categories') or ()) if c != 'all' and not c.startswith('collection:')]
            res_str = f'{max_px // 1000}K' if max_px >= 1000 else (f'{max_px}px' if max_px > 0 else '')
            cat_str = ', '.join(cat_list[:2])
            subline = ' · '.join(p for p in (res_str, cat_str) if p)
            name = info.get('name') or slug
            tag_list = ', '.join((info.get('tags') or ())[:8])
            tip = f'{name} ({slug})\nType: {_TYPE_LABELS.get(info.get("type"), "ASSET")}'
            if cat_list:
                tip += '\nCategories: ' + ', '.join(cat_list)
            if tag_list:
                tip += '\nTags: ' + tag_list
            model_items.append((slug, info, subline, tip))

        self._catalog_model.set_items(model_items)
        self.catalog_count.setText('{:,} / {:,} assets'.format(len(model_items), len(self._catalog_index)))

    def reject(self):
        self.close()

    def showEvent(self, event):
        self._close_pending = False
        self._thumb_loader.resume()
        super().showEvent(event)
        if not self._auto_catalog_done and not self._catalog and self._job is None:
            self._auto_catalog_done = True
            QtCore.QTimer.singleShot(0, lambda: self._catalog_load(force=False))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        lb = getattr(self.preview_sidebar, '_lightbox', None)
        if lb is not None and lb.isVisible():
            lb.setGeometry(self.rect())
            lb.raise_()

    def shutdown(self):
        """Called before Houdini destroys the containing panel."""
        self._pending = None
        self._gallery_gen += 1
        self.preview_sidebar.close_lightbox()
        self._thumb_loader.shutdown()
        if self._meta_job:
            self._meta_job.cancel.set()
            self._meta_job.wait()
        if self._job:
            self._job.cancel.set()
            self._job.wait()

    def closeEvent(self, event):
        if self._job:
            self._close_pending = True
            self._cancel()
            event.ignore()
        else:
            self._gallery_gen += 1
            self.preview_sidebar.close_lightbox()
            if self._meta_job:
                self._meta_job.cancel.set()
            self._thumb_loader.shutdown()
            event.accept()

from functools import lru_cache
import hashlib
import os
import threading
from .background_jobs import run_ordered

from . import debug_log
from .hdri_preview import _tmp_path, _remove_quiet, jpeg_complete

try:
    from PySide6.QtCore import QThread, Signal, Qt, QSize
    from PySide6.QtGui import QImage, QImageReader, QPainter, QImageWriter
    _PYSIDE6 = True
except ImportError:
    from PySide2.QtCore import QThread, Signal, Qt, QSize
    from PySide2.QtGui import QImage, QImageReader, QPainter, QImageWriter
    _PYSIDE6 = False

_KEEP_AR = Qt.AspectRatioMode.KeepAspectRatio        if _PYSIDE6 else Qt.KeepAspectRatio
_SMOOTH  = Qt.TransformationMode.SmoothTransformation if _PYSIDE6 else Qt.SmoothTransformation
_RGB888  = QImage.Format.Format_RGB888                if _PYSIDE6 else QImage.Format_RGB888

_JPEG_QUALITY = 88
_CACHE_FORMAT = 'JPEG' if b'jpg' in [bytes(f) for f in QImageWriter.supportedImageFormats()] else 'PNG'


_CACHE_LOCK = threading.Lock()
_CACHE_MAX_MEMO = 32768
_VALID_CACHED_MTIMES = {}
_KNOWN_CACHED_PAIRS = {}


def _set_memo(mapping: dict, key, val) -> None:
    with _CACHE_LOCK:
        if len(mapping) >= _CACHE_MAX_MEMO:
            mapping.clear()
        mapping[key] = val


@lru_cache(maxsize=8192)
def cache_path_for(preview_path: str, cache_root: str) -> str:
    """Return the cache file path for a given preview image."""
    key = hashlib.md5(preview_path.encode('utf-8')).hexdigest()
    return os.path.join(cache_root, key + ('.jpg' if _CACHE_FORMAT == 'JPEG' else '.png'))


def _complete(path):
    if path.lower().endswith('.jpg'):
        return jpeg_complete(path)
    try:
        with open(path, 'rb') as stream:
            if stream.read(8) != b'\x89PNG\r\n\x1a\n': return False
            stream.seek(-12, os.SEEK_END)
            return stream.read() == b'\x00\x00\x00\x00IEND\xaeB`\x82'
    except OSError:
        return False


def _cached_thumb_with_mtime(preview_path: str, cache_root: str):
    if not cache_root or not preview_path:
        return None, None
    cached = cache_path_for(preview_path, cache_root)
    try:
        st = os.stat(cached)
        mtime = st.st_mtime
        if st.st_size <= 128:
            _remove_quiet(cached)
            with _CACHE_LOCK:
                _VALID_CACHED_MTIMES.pop(cached, None)
            return None, None
    except OSError:
        with _CACHE_LOCK:
            _VALID_CACHED_MTIMES.pop(cached, None)
        return None, None
    if _VALID_CACHED_MTIMES.get(cached) == mtime:
        return cached, mtime
    if not _complete(cached):
        with _CACHE_LOCK:
            _VALID_CACHED_MTIMES.pop(cached, None)
        _remove_quiet(cached)
        return None, None
    _set_memo(_VALID_CACHED_MTIMES, cached, mtime)
    return cached, mtime


def cached_thumb_if_valid(preview_path: str, cache_root: str):
    """Pre-scaled cache path iff it exists and is a complete JPEG — never stats
    the (possibly remote) source. A truncated hit is removed so the worker retries."""
    cached, _mtime = _cached_thumb_with_mtime(preview_path, cache_root)
    return cached


def is_cached(preview_path: str, cache_root: str) -> bool:
    cached, cached_mtime = _cached_thumb_with_mtime(preview_path, cache_root)
    if cached is None or cached_mtime is None:
        return False
    pair = (preview_path, cache_root)
    if _KNOWN_CACHED_PAIRS.get(pair) == cached_mtime:
        return True
    try:
        fresh = cached_mtime >= os.path.getmtime(preview_path)
    except OSError:
        return False
    if fresh:
        _set_memo(_KNOWN_CACHED_PAIRS, pair, cached_mtime)
    return fresh


def invalidate_cached_thumb(preview_path: str, cache_root: str, delete_file: bool = False) -> None:
    """Drop in-memory validity memo (and optionally the disk file) for *preview_path*."""
    if not preview_path or not cache_root:
        return
    cached = cache_path_for(preview_path, cache_root)
    with _CACHE_LOCK:
        _VALID_CACHED_MTIMES.pop(cached, None)
        _KNOWN_CACHED_PAIRS.pop((preview_path, cache_root), None)
    if delete_file:
        _remove_quiet(cached)


class ThumbnailCacheWorker(QThread):
    """
    Background thread that pre-scales preview images and saves them as
    small JPEGs in the cache folder. Uses QImage (thread-safe) throughout —
    QPixmap must never be used off the main thread.

    Signals:
        progress(current, total)  — emitted after each file is processed
        finished_ok()             — emitted when the run completes
    """

    progress    = Signal(int, int)
    finished_ok = Signal()

    def __init__(self, jobs: list, cache_root: str, thumb_size: int, parent=None):
        """
        Args:
            jobs:       List of preview_path strings to process.
            cache_root: Folder where cached thumbnails are written.
            thumb_size: Target thumbnail edge size in pixels.
        """
        super().__init__(parent)
        self._jobs       = jobs
        self._cache_root = cache_root
        self._thumb_size = thumb_size
        self._cancelled  = False
        self.error = None

    def cancel(self):
        self._cancelled = True

    def _process_one(self, preview_path, force: bool = False):
        if self._cancelled:
            return
        try:
            if os.path.isfile(preview_path) and os.path.getsize(preview_path) <= 128:
                return
        except OSError:
            pass
        if force:
            invalidate_cached_thumb(preview_path, self._cache_root, delete_file=True)
        elif is_cached(preview_path, self._cache_root):
            return
        reader = QImageReader(preview_path)
        orig = reader.size()
        if orig.isValid() and (orig.width() > self._thumb_size * 2 or orig.height() > self._thumb_size * 2):
            reader.setScaledSize(orig.scaled(self._thumb_size * 2, self._thumb_size * 2, _KEEP_AR))
        src = reader.read()
        if src.isNull() or (src.width() <= 2 and src.height() <= 2):
            src = QImage(preview_path)
        if src.isNull() or (src.width() <= 2 and src.height() <= 2):
            # Fall back when Houdini's Qt lacks a decoder (or EXR/linear image).
            from .hdri_preview import _find_hoiiotool, _run_tool
            decoded = _tmp_path(cache_path_for(preview_path, self._cache_root)) + '.png'
            try:
                from .image_convert import render
                ext = os.path.splitext(preview_path)[1].lower()
                if not render(preview_path, decoded, self._thumb_size,
                              linear=(ext in ('.exr', '.tx')),
                              environment=(ext in ('.hdr', '.hdri')),
                              abort=lambda: self._cancelled):
                    command = [_find_hoiiotool(), preview_path, '--resize',
                               '{}x{}'.format(self._thumb_size, self._thumb_size), '-d', 'uint8', '-o', decoded]
                    if _run_tool(command, lambda: self._cancelled) != 0: return
                src = QImage(decoded)
            finally:
                _remove_quiet(decoded)
            if src.isNull() or (src.width() <= 2 and src.height() <= 2): return
        scaled = src.scaled(self._thumb_size, self._thumb_size, _KEEP_AR, _SMOOTH)
        canvas = QImage(self._thumb_size, self._thumb_size, _RGB888)
        canvas.fill(0x1e1e1e)
        painter = QPainter(canvas)
        x = (self._thumb_size - scaled.width())  // 2
        y = (self._thumb_size - scaled.height()) // 2
        painter.drawImage(x, y, scaled)
        painter.end()
        final = cache_path_for(preview_path, self._cache_root)
        tmp = _tmp_path(final)
        if not canvas.save(tmp, _CACHE_FORMAT, _JPEG_QUALITY) or not _complete(tmp):
            _remove_quiet(tmp)
            return
        try:
            st = os.stat(tmp)
            if st.st_size <= 128:
                _remove_quiet(tmp)
                return
            os.replace(tmp, final)
            mtime = os.path.getmtime(final)
            _set_memo(_VALID_CACHED_MTIMES, final, mtime)
            _set_memo(_KNOWN_CACHED_PAIRS, (preview_path, self._cache_root), mtime)
        except OSError:
            _remove_quiet(tmp)

    def run(self):
        try:
            os.makedirs(self._cache_root, exist_ok=True)
            total = len(self._jobs)
            # Bounded queue; progress is still a completed input prefix.
            for current, error in run_ordered(
                    self._jobs, self._process_one, lambda: self._cancelled,
                    workers=min(8, os.cpu_count() or 4)):
                if error is not None:
                    self.error = str(error) or type(error).__name__
                    debug_log.log('thumbnail_cache_error', error=self.error)
                self.progress.emit(current, total)
        except Exception as exc:
            self.error = str(exc) or type(exc).__name__
            debug_log.exc('thumbnail_cache', always=True, path=self._cache_root)
        else:
            if not self._cancelled and self.error is None:
                self.finished_ok.emit()

"""Generate missing image previews in parallel before caching and queue 3D/material renders."""
import os
import threading
try:
    from PySide6.QtCore import Signal
except ImportError:
    from PySide2.QtCore import Signal
from . import hdri_preview, texture_preview, fs_utils, debug_log
from .background_jobs import run_ordered
from .external_drop import _is_env_image
from .thumbnail_cache import ThumbnailCacheWorker, is_cached


_PLACEHOLDER_BASENAMES = frozenset(('networkthumb.png', 'camerathumb.png', 'nothumb.png'))


def _is_placeholder_preview(preview: str) -> bool:
    if not preview:
        return True
    p_str = str(preview)
    if p_str.startswith('virtual:'):
        return True
    return os.path.basename(p_str).lower() in _PLACEHOLDER_BASENAMES


class LibraryThumbnailWorker(ThumbnailCacheWorker):
    item_cached = Signal(int, str)

    def __init__(self, jobs, cache_root, thumb_size, parent=None):
        super().__init__([], cache_root, thumb_size, parent)
        self.jobs, self.results, self.render_indices, self.details = jobs, {}, [], []
        self.stats = dict(cached=0, failed=0, skipped=0)
        self._state_lock = threading.Lock()

    def _cache_image(self, preview):
        if not preview or _is_placeholder_preview(preview) or not os.path.isfile(preview) or fs_utils.is_online_only(preview):
            return False
        self._process_one(preview)
        return is_cached(preview, self._cache_root)

    def _run_job(self, job):
        if self._cancelled:
            return
        index, source = job['index'], job.get('source', '')
        try:
            preview = job.get('preview', '')
            jtype = job['type']

            if jtype in ('hdri', 'texture', 'atlas', 'pbr'):
                already_generated = (
                    preview
                    and not _is_placeholder_preview(preview)
                    and os.path.isfile(preview)
                    and not fs_utils.is_online_only(preview)
                    and (hdri_preview.is_generated_preview(preview, self._cache_root)
                         or (source and os.path.normcase(preview) != os.path.normcase(source)
                             and os.path.splitext(preview)[1].lower() in ('.jpg', '.jpeg', '.png', '.webp')))
                )
                if jtype == 'hdri' and already_generated and not hdri_preview.is_generated_preview(preview, self._cache_root):
                    source_stem = os.path.splitext(os.path.basename(source))[0].lower() if source else ''
                    prev_stem = os.path.splitext(os.path.basename(preview))[0].lower()
                    already_generated = bool(source_stem and prev_stem.startswith(source_stem))

                if already_generated and self._cache_image(preview):
                    with self._state_lock:
                        self.results[index] = preview
                        self.stats['cached'] += 1
                    self.item_cached.emit(index, preview)
                    return

                if source:
                    if not os.path.isfile(source) or fs_utils.is_online_only(source):
                        with self._state_lock:
                            self.stats['skipped'] += 1
                            self.details.append(job['name'] + ': source unavailable or online-only')
                        return
                    module = hdri_preview if jtype == 'hdri' or _is_env_image(source) else texture_preview
                    image = module.ensure_preview(
                        source, self._cache_root, job['library'], job['root'],
                        abort=lambda: self._cancelled,
                    )
                    if image and os.path.isfile(image):
                        self._cache_image(image)
                        with self._state_lock:
                            self.results[index] = image
                            self.stats['cached'] += 1
                        self.item_cached.emit(index, image)
                        return
                    if not self._cancelled:
                        with self._state_lock:
                            self.stats['failed'] += 1
                            self.details.append(job['name'] + ': image conversion/decoding failed; check OpenImageIO / hoiiotool')
                        return
                elif preview and not _is_placeholder_preview(preview) and self._cache_image(preview):
                    with self._state_lock:
                        self.results[index] = preview
                        self.stats['cached'] += 1
                    self.item_cached.emit(index, preview)
                    return
                if jtype == 'pbr':
                    with self._state_lock:
                        self.render_indices.append(index)
                    return
                with self._state_lock:
                    self.stats['skipped'] += 1
            elif jtype in ('model', 'plant', 'node_tree', 'material', 'hda', 'preset'):
                if preview and not _is_placeholder_preview(preview) and self._cache_image(preview):
                    with self._state_lock:
                        self.results[index] = preview
                        self.stats['cached'] += 1
                    self.item_cached.emit(index, preview)
                else:
                    with self._state_lock:
                        self.render_indices.append(index)
            else:
                with self._state_lock:
                    self.stats['skipped'] += 1
        except Exception as exc:
            with self._state_lock:
                self.stats['failed'] += 1
                self.details.append(job['name'] + ': ' + str(exc))

    def run(self):
        try:
            os.makedirs(self._cache_root, exist_ok=True)
            total = len(self.jobs)
            workers = min(8, os.cpu_count() or 4)
            for current, error in run_ordered(
                    self.jobs, self._run_job, lambda: self._cancelled, workers=workers):
                if error is not None:
                    with self._state_lock:
                        self.stats['failed'] += 1
                        self.details.append(str(error))
                self.progress.emit(current, total)
            self.render_indices.sort()
        except Exception as exc:
            self.error = str(exc)
        finally:
            for detail in self.details:
                debug_log.log('thumbnail_batch', reason=detail)

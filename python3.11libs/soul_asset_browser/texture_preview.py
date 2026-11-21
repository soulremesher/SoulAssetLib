import os
import threading
from typing import Dict, List, Optional, Tuple

from .hdri_preview import (
    _find_hoiiotool, _run_tool, _tmp_path, _remove_quiet, publish_preview,
    _is_fresh, _meta_path, _fail_path, _drop_fail, source_identity,
)
from .hdri_preview import cache_path_for as _shared_cache_path_for

_MAX_WIDTH = 512
_LINEAR_EXTS = {'.exr', '.tx'}


def cache_path_for(source_path: str, cache_root: str,
                   library_name: str = '', library_root: str = '',
                   source_id: str = '') -> str:
    return _shared_cache_path_for(source_path, cache_root, library_name,
                                  library_root, subdir='texture_previews',
                                  source_id=source_id)


def _command_variants(tool: str, source_path: str, output_path: str,
                      ext: str) -> List[List[str]]:
    size = '{}x0'.format(_MAX_WIDTH)
    pre = [tool, source_path, '--unpremult']
    tail = ['--resize', size, '-d', 'uint8', '-o', output_path]
    cc = ['--colorconvert', 'linear', 'sRGB']
    if ext in _LINEAR_EXTS:
        return [
            pre + cc + tail,
            pre + ['--ch', 'R,G,B'] + cc + tail,
            pre + tail,
            pre + ['--ch', 'R,G,B'] + tail,
        ]
    return [
        pre + tail,
        pre + ['--ch', 'R,G,B'] + tail,
    ]


def _render_one(source_path: str, output_path: str, abort=None,
                source_id: str = '') -> bool:
    ext = os.path.splitext(source_path)[1].lower()
    tmp = _tmp_path(output_path)
    try:
        from .image_convert import render
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        if render(source_path, tmp, _MAX_WIDTH, linear=ext in _LINEAR_EXTS, abort=abort):
            if publish_preview(tmp, output_path, source_path, source_id=source_id):
                return True
        _remove_quiet(tmp)
        if abort and abort(): return False
        tool = _find_hoiiotool()
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        for cmd in _command_variants(tool, source_path, tmp, ext):
            try:
                rc = _run_tool(cmd, abort)
            except Exception:
                continue
            if rc == 0 and publish_preview(
                    tmp, output_path, source_path, source_id=source_id):
                return True
            _remove_quiet(tmp)
            if abort is not None and abort():
                return False   # don't walk the remaining fallback variants
    except Exception:
        _remove_quiet(tmp)
    return False


def ensure_preview(source_path: str, cache_root: str,
                   library_name: str = '', library_root: str = '',
                   force: bool = False, abort=None) -> Optional[str]:
    return ensure_previews_batch(
        [(source_path, library_name, library_root)], cache_root, force=force,
        abort=abort,
    ).get(source_path)


def ensure_previews_batch(jobs: List[Tuple[str, str, str]],
                          cache_root: str,
                          force: bool = False,
                          abort=None) -> Dict[str, Optional[str]]:
    if not cache_root:
        return {}

    results: Dict[str, Optional[str]] = {}
    lock = threading.Lock()

    def _process_job(job):
        source_path, library_name, library_root = job
        if abort is not None and abort():
            with lock:
                results[source_path] = None
            return
        if not source_path or not os.path.isfile(source_path):
            with lock:
                results[source_path] = None
            return

        source_id = source_identity(source_path, library_name, library_root)
        jpg_path = cache_path_for(
            source_path, cache_root, library_name, library_root, source_id)
        if not force and _is_fresh(jpg_path, source_path, source_id):
            with lock:
                results[source_path] = jpg_path
            return

        stale_paths = (jpg_path, _meta_path(jpg_path), _fail_path(jpg_path))
        for stale_path in stale_paths if force else (_fail_path(jpg_path),):
            try:
                if os.path.isfile(stale_path):
                    os.remove(stale_path)
            except OSError:
                pass

        if _render_one(os.path.normpath(os.path.abspath(source_path)), jpg_path,
                       abort, source_id):
            with lock:
                results[source_path] = jpg_path
        else:
            if abort is None or not abort():
                _drop_fail(jpg_path)
            with lock:
                results[source_path] = None

    if len(jobs) <= 1:
        for j in jobs:
            _process_job(j)
        return results

    from .background_jobs import run_ordered
    cancelled = abort if abort is not None else (lambda: False)
    workers = min(8, os.cpu_count() or 4)
    for _idx, _err in run_ordered(jobs, _process_job, cancelled, workers=workers):
        pass
    for source_path, _ln, _lr in jobs:
        if source_path not in results:
            results[source_path] = None
    return results

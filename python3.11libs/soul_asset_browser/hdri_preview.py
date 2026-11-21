import functools
import hashlib
import json
import os
import re
import subprocess
import threading
import time
from typing import Dict, List, Optional, Tuple


_hoiiotool_path = ''
_MAX_WIDTH = 1024
_META_VERSION = 4
_CACHE_KEY_VERSION = 2
_SANITIZE_SEGMENT_RE = re.compile(r'[^A-Za-z0-9_.\-]')


@functools.lru_cache(maxsize=4096)
def _sanitize_segment(s: str) -> str:
    s = s.replace(':', '')
    return _SANITIZE_SEGMENT_RE.sub('_', s)


def _portable_path(path: str) -> str:
    return path.replace('\\', '/')


def _relative_source_path(source_path: str, library_root: str) -> str:
    try:
        rel = os.path.relpath(
            os.path.normpath(os.path.abspath(source_path)),
            os.path.normpath(os.path.abspath(library_root)),
        )
    except (OSError, ValueError):
        return ''
    if rel == os.pardir or rel.startswith(os.pardir + os.sep) or os.path.isabs(rel):
        return ''
    return _portable_path(rel)


def source_identity(source_path: str, library_name: str = '',
                    library_root: str = '') -> str:
    rel = _relative_source_path(source_path, library_root) if library_name and library_root else ''
    if rel:
        return 'library\0{}\0{}'.format(library_name, rel)
    source = os.path.normpath(os.path.abspath(source_path))
    return 'loose\0{}'.format(_portable_path(source))


def _identity_digest(identity: str) -> str:
    return hashlib.sha256(identity.encode('utf-8')).hexdigest()[:32]


_GENERATED_SUBDIRS = ('geo_previews', 'hdri_previews', 'mat_previews', 'texture_previews', 'shared_thumbs')
_GENERATED_SUBDIRS_SET = frozenset(_GENERATED_SUBDIRS)
_REALPATH_CACHE: dict = {}
_VALID_GENERATED_SIGS: dict = {}


def _cached_realpath(path: str) -> str:
    res = _REALPATH_CACHE.get(path)
    if res is None:
        res = os.path.realpath(path)
        if len(_REALPATH_CACHE) >= 8192:
            _REALPATH_CACHE.clear()
        _REALPATH_CACHE[path] = res
    return res


def is_shared_category_preview(path: str, cache_root: str) -> bool:
    """True if *path* is a shared category-level thumbnail under ``<cache_root>/shared_thumbs/``."""
    if not path or not cache_root:
        return False
    try:
        rel = os.path.relpath(_cached_realpath(path), _cached_realpath(cache_root))
    except (OSError, ValueError):
        return False
    parts = os.path.normcase(rel).split(os.sep)
    return len(parts) >= 2 and parts[0] == 'shared_thumbs'


def is_generated_preview(path: str, cache_root: str) -> bool:
    """True only for a file SoulAssetLib rendered itself: strictly below
    ``<cache_root>/<one of _GENERATED_SUBDIRS>/``. A vendor preview whose path
    merely contains the word (``.../geo_previews_archive/hero.jpg``) is NOT
    ours, and the destructive callers must refuse it."""
    if not path or not cache_root:
        return False
    try:
        rel = os.path.relpath(_cached_realpath(path), _cached_realpath(cache_root))
    except (OSError, ValueError):
        return False
    parts = os.path.normcase(rel).split(os.sep)
    return len(parts) >= 2 and parts[0] in _GENERATED_SUBDIRS_SET


def clear_generated_previews(cache_root: str) -> Tuple[int, int]:
    removed = 0
    failed = 0
    for subdir in _GENERATED_SUBDIRS:
        family_root = os.path.join(cache_root, subdir)
        if not os.path.isdir(family_root):
            continue
        for dirpath, dirnames, filenames in os.walk(
                family_root, topdown=False, followlinks=False):
            for filename in filenames:
                path = os.path.join(dirpath, filename)
                if not is_generated_preview(path, cache_root):
                    continue
                try:
                    os.remove(path)
                    lower_name = filename.lower()
                    if lower_name.endswith('.jpg') and not lower_name.endswith('.tmp.jpg'):
                        removed += 1
                except OSError:
                    failed += 1
            for dirname in dirnames:
                path = os.path.join(dirpath, dirname)
                if not is_generated_preview(path, cache_root):
                    continue
                try:
                    os.rmdir(path)
                except OSError:
                    pass
    return removed, failed


def cache_path_for(source_path: str, cache_root: str,
                   library_name: str = '', library_root: str = '',
                   subdir: str = 'hdri_previews', source_id: str = '') -> str:
    src = os.path.normpath(os.path.abspath(source_path))
    base = os.path.join(cache_root, subdir, 'v{}'.format(_CACHE_KEY_VERSION))
    identity = source_id or source_identity(source_path, library_name, library_root)
    digest = _identity_digest(identity)

    if library_name and library_root:
        rel = _relative_source_path(src, library_root)
        if rel:
            rel_parts = [p for p in rel.split('/') if p]
            parents = [_sanitize_segment(p) or '_' for p in rel_parts[:-1]]
            leaf = _sanitize_segment(rel_parts[-1]) or '_'
            parts = [_sanitize_segment(library_name) or '_'] + parents
            return os.path.join(base, *parts, '{}--{}.jpg'.format(leaf, digest))

    drive, rest = os.path.splitdrive(src)
    drive_seg = _sanitize_segment(drive) or '_'
    path_parts = [p for p in _portable_path(rest).split('/') if p]
    parents = [_sanitize_segment(p) or '_' for p in path_parts[:-1]]
    leaf = _sanitize_segment(path_parts[-1]) if path_parts else '_'
    return os.path.join(base, '_loose', drive_seg, *parents,
                        '{}--{}.jpg'.format(leaf or '_', digest))


def _meta_path(jpg_path: str) -> str:
    return jpg_path + '.meta'


def _fail_path(jpg_path: str) -> str:
    return jpg_path + '.fail'


def _tmp_path(jpg_path: str, tag: str = '') -> str:
    return '%s.%d-%d%s.tmp.jpg' % (jpg_path, os.getpid(), threading.get_ident(), tag)


def jpeg_complete(path: str) -> bool:
    """A JPEG that was fully written ends with the EOI marker; a zero-byte or
    truncated one (killed writer, full disk) does not."""
    # ponytail: trailer peek, not a decode — runs on the UI thread per tile; a corrupt-but-stamped file only shows blank until Regenerate. Decode at publish time if that ever happens in practice.
    try:
        with open(path, 'rb') as f:
            f.seek(0, os.SEEK_END)
            if f.tell() < 4:
                return False
            f.seek(-2, os.SEEK_END)
            return f.read(2) == b'\xff\xd9'
    except OSError:
        return False


def _remove_quiet(path: str):
    _VALID_GENERATED_SIGS.pop(path, None)
    try:
        if os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass


def read_meta(jpg_path: str) -> dict:
    try:
        with open(_meta_path(jpg_path), 'r', encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def generated_if_valid(jpg_path: str) -> str:
    """*jpg_path* if it exists and is a complete JPEG, else '' — the display
    lookup; a truncated file (and its meta) is removed so the next request re-renders.
    Meta is NOT required to display: Set Thumbnail deleted the sidecar before v4, so
    meta-less files at these paths are user-set thumbnails. Meta gates re-rendering
    (`_is_fresh`), not showing."""
    try:
        st = os.stat(jpg_path)
    except OSError:
        _VALID_GENERATED_SIGS.pop(jpg_path, None)
        return ''
    if st.st_size < 4:
        _remove_quiet(jpg_path)
        _remove_quiet(_meta_path(jpg_path))
        return ''
    sig = (st.st_mtime_ns, st.st_size)
    if _VALID_GENERATED_SIGS.get(jpg_path) == sig:
        return jpg_path
    if not jpeg_complete(jpg_path):
        _remove_quiet(jpg_path)
        _remove_quiet(_meta_path(jpg_path))
        return ''
    if len(_VALID_GENERATED_SIGS) >= 16384:
        _VALID_GENERATED_SIGS.clear()
    _VALID_GENERATED_SIGS[jpg_path] = sig
    return jpg_path


def _is_fresh(jpg_path: str, source_path: str, source_id: str = '',
              render_source_id: str = '') -> bool:
    if not generated_if_valid(jpg_path):
        return False
    data = read_meta(jpg_path)
    if not data:
        return False
    if data.get('kind') == 'custom':
        return True
    try:
        # geo wrote unversioned meta before v4 — still a valid generated preview
        if int(data.get('version', 3)) < 3:
            return False
        expected = source_id or source_identity(source_path)
        if data.get('source') != expected:
            return False
        if render_source_id and data.get('render_source') != render_source_id:
            return False
        return int(data.get('mtime', -1)) == int(os.path.getmtime(source_path))
    except Exception:
        return False


def _write_meta(jpg_path: str, source_path: str, kind: str = 'generated',
                meta_path: str = '', source_id: str = '',
                render_source_id: str = '') -> bool:
    data = {'kind': kind, 'version': _META_VERSION}
    if kind == 'generated':
        try:
            data.update({
                'mtime': int(os.path.getmtime(source_path)),
                'source': source_id or source_identity(source_path),
            })
            if render_source_id:
                data['render_source'] = render_source_id
        except OSError:
            return False
    try:
        with open(meta_path or _meta_path(jpg_path), 'w', encoding='utf-8') as f:
            json.dump(data, f)
        return True
    except Exception:
        return False


def publish_preview(tmp_path: str, jpg_path: str, source_path: str,
                    kind: str = 'generated', source_id: str = '',
                    render_source_id: str = '') -> bool:
    """Move a finished render from its temp file onto *jpg_path* atomically
    and stamp its meta. A truncated temp file is discarded, never published;
    a failed publish leaves any existing jpg + meta pair untouched."""
    meta = _meta_path(jpg_path)
    staged_meta = tmp_path + '.meta'
    if not jpeg_complete(tmp_path) or not _write_meta(
            jpg_path, source_path, kind, staged_meta, source_id, render_source_id):
        _remove_quiet(tmp_path)
        _remove_quiet(staged_meta)
        return False
    # ponytail: rename-aside is lock-safe (AV/Syncthing on the sidecar) but not crash-proof — a crash between the two renames strands the old jpg in .bak and costs one re-render; a crash before the meta rename leaves the new render under the old meta, which describes the same source.
    bak = jpg_path + '.bak'
    _remove_quiet(bak)
    had_old = os.path.isfile(jpg_path)
    try:
        if had_old:
            os.replace(jpg_path, bak)
        os.replace(tmp_path, jpg_path)
    except OSError:
        _remove_quiet(tmp_path)
        _remove_quiet(staged_meta)
        if had_old and os.path.isfile(bak):
            os.replace(bak, jpg_path)
        return False
    try:
        os.replace(staged_meta, meta)
    except OSError:
        # the old meta is intact precisely because this replace failed — put its jpg back
        _remove_quiet(staged_meta)
        if had_old:
            os.replace(bak, jpg_path)
        else:
            _remove_quiet(jpg_path)
        return False
    _remove_quiet(bak)
    return True


def _drop_fail(jpg_path: str, token: str = ''):
    """*token*: what the renderer was when this failed. A caller that versions
    its output writes one so it can tell its own stale markers from current
    ones — without it a render that only failed under the OLD renderer is
    skipped for good."""
    try:
        os.makedirs(os.path.dirname(jpg_path), exist_ok=True)
        with open(_fail_path(jpg_path), 'w') as f:
            f.write(token)
    except Exception:
        pass


def fail_token(jpg_path: str) -> str:
    try:
        with open(_fail_path(jpg_path), 'r') as f:
            return f.read().strip()
    except OSError:
        return ''


def _find_hoiiotool() -> str:
    global _hoiiotool_path
    if _hoiiotool_path and os.path.isfile(_hoiiotool_path):
        return _hoiiotool_path
    hfs = os.environ.get('HFS', '')
    if not hfs:
        try:
            import hou
            hfs = hou.text.expandString('$HFS')
        except Exception:
            hfs = ''
    for name in ('hoiiotool.exe', 'hoiiotool'):
        candidate = os.path.join(hfs, 'bin', name) if hfs else ''
        if candidate and os.path.isfile(candidate):
            _hoiiotool_path = candidate
            return candidate
    raise FileNotFoundError('hoiiotool not found under $HFS/bin')


def _command_variants(tool: str, source_path: str, output_path: str) -> List[List[str]]:
    size = '{}x0'.format(_MAX_WIDTH)
    base = [tool, source_path, '--ch', 'R,G,B']
    srgb_spaces = ('sRGB', 'srgb')
    color_managed = []
    for srgb in srgb_spaces:
        color_managed.extend([
            base + ['--rangecompress', '--colorconvert', 'linear', srgb,
                    '--resize', size, '-d', 'uint8', '-o', output_path],
            base + ['--rangecompress', '--colorconvert', 'Linear', srgb,
                    '--resize', size, '-d', 'uint8', '-o', output_path],
        ])
    unmanaged = [
        base + ['--rangecompress', '--powc', '0.454545',
                '--resize', size, '-d', 'uint8', '-o', output_path],
        base + ['--rangecompress', '--resize', size, '-d', 'uint8', '-o', output_path],
        base + ['--resize', size, '--rangecompress', '-d', 'uint8', '-o', output_path],
        base + ['--resize', size, '-d', 'uint8', '-o', output_path],
    ]
    if _uses_minimal_ocio(tool):
        return unmanaged + color_managed
    return color_managed + unmanaged


def _subprocess_kwargs() -> dict:
    kwargs = {
        'capture_output': True,
        'timeout': 60,
        'env': os.environ.copy(),
    }
    if os.name == 'nt':
        kwargs['creationflags'] = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    return kwargs


def _run_tool(cmd: List[str], abort=None) -> int:
    """`subprocess.run` can't be cancelled, so one conversion blocked panel close
    for up to its 60s timeout. Mirrors `geo_preview._run_batch`; non-zero on kill."""
    kwargs = _subprocess_kwargs()
    timeout = kwargs.pop('timeout')
    kwargs.pop('capture_output', None)
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, **kwargs)
    deadline = time.monotonic() + timeout
    while True:
        try:
            return proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            if (abort is not None and abort()) or time.monotonic() > deadline:
                proc.kill()
                proc.wait()   # Windows: the file handle closes on reap, not on kill — cleanup would hit a sharing violation
                return -1


@functools.cache
def _uses_minimal_ocio(tool: str) -> bool:
    try:
        proc = subprocess.run([tool, '--help'], **_subprocess_kwargs())
        text = ((proc.stdout or b'') + (proc.stderr or b'')).decode(
            'utf-8', errors='ignore')
        return (
            'color config: built-in' in text
            or 'OpenImageIO 2.3.' in text
            or 'OIIO 2.3.' in text
        )
    except Exception:
        return False


def _render_one(source_path: str, output_path: str, abort=None,
                source_id: str = '') -> bool:
    tmp = _tmp_path(output_path)
    try:
        from .image_convert import render
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        if render(source_path, tmp, _MAX_WIDTH, environment=True, abort=abort):
            if publish_preview(tmp, output_path, source_path, source_id=source_id):
                return True
        _remove_quiet(tmp)
        if abort and abort(): return False
        tool = _find_hoiiotool()
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        for cmd in _command_variants(tool, source_path, tmp):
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


def ensure_preview(source_path: str,
                   cache_root: str,
                   library_name: str = '',
                   library_root: str = '',
                   force: bool = False,
                   abort=None) -> Optional[str]:
    results = ensure_previews_batch(
        [(source_path, library_name, library_root)],
        cache_root,
        force=force,
        abort=abort,
    )
    return results.get(source_path)


def ensure_previews_batch(
        jobs: List[Tuple[str, str, str]],
        cache_root: str,
        force: bool = False,
        abort=None,
) -> Dict[str, Optional[str]]:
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
            source_path, cache_root, library_name, library_root,
            source_id=source_id)
        if not force and _is_fresh(jpg_path, source_path, source_id):
            with lock:
                results[source_path] = jpg_path
            return

        stale_paths = (jpg_path, _meta_path(jpg_path), _fail_path(jpg_path)) if force else (_fail_path(jpg_path),)
        for stale_path in stale_paths:
            _remove_quiet(stale_path)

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


def texture_source(meta) -> str:
    def _valid_file(path) -> bool:
        if not path or not isinstance(path, str):
            return False
        try:
            return os.path.isfile(path) and os.path.getsize(path) > 128
        except OSError:
            return False

    src = (meta or {}).get('file', '')
    if _valid_file(src):
        return src
    channels = (meta or {}).get('channels') or {}
    preferred = ('basecolor', 'albedo', 'diffuse', 'color', 'BaseColor', 'Albedo', 'Diffuse')
    for ch in preferred:
        bc = channels.get(ch)
        vals = bc.values() if isinstance(bc, dict) else ([bc] if isinstance(bc, str) else ())
        for cand in vals:
            if _valid_file(cand):
                return cand
    for ch, bc in channels.items():
        if ch in preferred:
            continue
        vals = bc.values() if isinstance(bc, dict) else ([bc] if isinstance(bc, str) else ())
        for cand in vals:
            if _valid_file(cand):
                return cand
    for cand in ((meta or {}).get('members') or ()):
        if _valid_file(cand):
            return cand
    return ''


def thumb_source_for(entry):
    """(source, lib_name, lib_root) the mirrored cache keys on — textures fall
    back to their basecolor channel."""
    meta = entry.metadata or {}
    # thumb_file: a secondary geometry format (`Crate (OBJ)`) shares the primary's render
    src = texture_source(meta) if entry.asset_type in ('texture', 'atlas', 'material', 'pbr') else (meta.get('thumb_file') or meta.get('file', ''))
    if not src and getattr(entry, 'asset_type', None) == 'plant':
        for var in meta.get('vars') or []:
            for lod in var.get('lods') or []:
                cand = lod.get('fbx') or lod.get('file') or ''
                if cand:
                    src = cand
                    break
            if src:
                break
    if src:
        try:
            if os.path.isfile(src) and os.path.getsize(src) <= 128:
                src = ''
        except OSError:
            pass
    if getattr(entry, 'asset_type', None) == 'hdri' and not src:
        fp = getattr(entry, 'folder_path', '')
        fn = getattr(entry, 'name', '')
        if fp and fn:
            for ext in ('.hdr', '.exr', '.hdri'):
                cand = os.path.join(fp, fn + ext)
                if os.path.isfile(cand):
                    src = cand
                    break
    if not src and getattr(entry, 'asset_type', None) in ('node_tree', 'material', 'hda'):
        fp = getattr(entry, 'folder_path', '')
        fn = getattr(entry, 'name', '')
        src = os.path.join(fp, fn) if fp and fn else (fp or fn or '')
    lib = getattr(entry, 'library', None)
    return src, (getattr(lib, 'name', '') if lib else ''), (getattr(lib, 'root', '') if lib else '')


def thumb_module_for(asset_type, metadata):
    """Preview module owning the mirrored JPG for this asset, or None — a
    node_tree carrying a renderer is a material tree keyed by mat_preview."""
    if asset_type in ('texture', 'atlas', 'pbr'):
        from . import texture_preview as m
    elif asset_type == 'hdri':
        import sys
        m = sys.modules[__name__]
    elif asset_type in ('model', 'plant', 'hda') or (asset_type == 'node_tree' and not (
            (metadata or {}).get('node_tree_meta', {}).get('renderer'))):
        from . import geo_preview as m
    else:
        return None
    return m


def mirrored_thumb_path(entry, cache_root) -> str:
    """Cache JPG that Generate/Set Thumbnail write and the grid backfill / gallery read, or ''."""
    mod = thumb_module_for(getattr(entry, 'asset_type', None), getattr(entry, 'metadata', None))
    if mod is None or not cache_root:
        return ''
    src, name, root = thumb_source_for(entry)
    if not src:
        return ''
    try:
        return mod.cache_path_for(src, cache_root, library_name=name, library_root=root)
    except Exception:
        return ''

"""Filesystem helpers shared across the panel."""

from functools import lru_cache
import os
import re
import stat
import sys

_VENDOR_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '_vendor')
if _VENDOR_DIR not in sys.path:
    sys.path.insert(0, _VENDOR_DIR)

from send2trash import send2trash as _send2trash  # noqa: E402
from soul_path_utils import is_backup_dir_name, is_backup_file_name, is_backup_path



GEO_EXT_TOKENS = ('fbx', 'obj', 'abc', 'bgeo', 'usd', 'usda', 'usdc', 'usdz')
_EXT_TAIL_RE = re.compile(r'_(?:' + '|'.join(GEO_EXT_TOKENS) + r')$', re.IGNORECASE)
_LOD_SUFFIX_RE = re.compile(r'_LOD\d+$', re.IGNORECASE)
_NON_WORD_RE = re.compile(r'[^A-Za-z0-9_]')


@lru_cache(maxsize=8192)
def safe_stem(src: str, strip_lod: bool = False) -> str:
    """``usd/<stem>/`` bake-cache folder name for a geometry source — the ONE
    rule usd_baker writes with and the scanner suppresses/probes with. Non-FBX
    formats carry the extension so OBJ and FBX bakes of one asset don't
    overwrite each other; FBX stays bare so every existing cache keeps resolving,
    except an FBX whose stem already ends in a format token (`Foo_obj.fbx`)
    — that one is suffixed too, so it can never share `Foo.obj`'s folder."""
    base = os.path.basename(src)
    if base.lower().endswith('.bgeo.sc'):
        stem, ext = base[:-8], 'bgeo'
    else:
        stem, ext = os.path.splitext(base)
        ext = ext.lstrip('.').lower()
    if strip_lod:
        stem = _LOD_SUFFIX_RE.sub('', stem)
    stem = _NON_WORD_RE.sub('_', stem) or 'asset'
    if ext and (ext != 'fbx' or _EXT_TAIL_RE.search(stem)):
        stem += '_' + ext
    return stem


_FILE_ATTRIBUTE_OFFLINE = 0x1000
_FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x40000
_FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x400000
_SF_DATALESS = 0x40000000

if sys.platform == 'win32':
    import ctypes
    from ctypes import wintypes

    _GetFileAttributesW = ctypes.windll.kernel32.GetFileAttributesW
    _GetFileAttributesW.argtypes = [wintypes.LPCWSTR]
    _GetFileAttributesW.restype = wintypes.DWORD
    _INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF
    _RECALL_MASK = (
        _FILE_ATTRIBUTE_OFFLINE
        | _FILE_ATTRIBUTE_RECALL_ON_OPEN
        | _FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
    )
    _LONG_PATH_THRESHOLD = 248

    def _win_extended(path: str) -> str:
        # GetFileAttributesW / os.stat return INVALID / raise for paths past
        # MAX_PATH without the \\?\ prefix; a long cloud placeholder would then
        # read as not-online-only and the scan would hydrate it. The prefix
        # needs an absolute, separator-normalized path. Short absolute paths
        # (the scan norm) skip the abspath syscall on this per-file hot path.
        if path.startswith('\\\\?\\'):
            return path
        if len(path) < _LONG_PATH_THRESHOLD and os.path.isabs(path):
            return path
        abs_path = os.path.abspath(path)
        if len(abs_path) < _LONG_PATH_THRESHOLD:
            return abs_path
        if abs_path.startswith('\\\\'):
            return '\\\\?\\UNC\\' + abs_path[2:]
        return '\\\\?\\' + abs_path


def is_online_only(path: str) -> bool:
    """True if *path* is a cloud placeholder whose data isn't local yet.

    Metadata-only probe — never opens or reads the file, so it cannot trigger a
    hydration (download) of the payload. Used to gate heavy scan-time reads so a
    cloud library (Dropbox/Drive/OneDrive/iCloud) browses from its listing
    without mass-downloading. Unknown/normal disks -> False (behavior unchanged).
    """
    if sys.platform == 'win32':
        attrs = _GetFileAttributesW(_win_extended(path))
        if attrs == _INVALID_FILE_ATTRIBUTES:
            return False
        return bool(attrs & _RECALL_MASK)

    try:
        st = os.lstat(path)
    except OSError:
        return False
    # Both signals apply to regular files only — a directory can carry
    # SF_DATALESS and reports st_blocks==0 on APFS, so gate first; dataless-dir
    # traversal is out of scope here (handled separately during the walk).
    if not stat.S_ISREG(st.st_mode):
        return False
    if getattr(st, 'st_flags', 0) & _SF_DATALESS:
        return True
    st_blocks = getattr(st, 'st_blocks', None)
    return st_blocks == 0 and st.st_size > 0


ONLINE_ONLY_READ_CAP = 4 * 1024 * 1024


def skip_heavy_online_only(path: str, cap: int = ONLINE_ONLY_READ_CAP) -> bool:
    """True if reading *path* at scan time would force an unwanted heavy download.

    Only online-only placeholders larger than *cap* are skipped — small cloud
    metadata (.gsgm / {id}.json / palettes under the cap) reads normally, since
    hydrating a few KB is cheap and yields rich grouping. Heavy payloads defer to
    load-time (drop), where hydration is intentional and shown with progress.
    """
    if not is_online_only(path):
        return False
    try:
        probe = _win_extended(path) if sys.platform == 'win32' else path
        return os.lstat(probe).st_size > cap
    except OSError:
        return False


def move_to_trash(path: str) -> None:
    """Move *path* (file or folder) to the OS recycle bin / trash.

    Raises :class:`OSError` on failure (matches ``shutil.rmtree`` /
    ``os.remove`` so existing error-handling at call sites keeps working).
    """
    # Resolve only the parent so junctions in ancestor dirs map to the correct
    # drive's Recycle Bin (legacy SHFileOperationW returns DE_INVALIDFILES /
    # WinError 161 when the path crosses a junction to a different drive).
    # Resolving the full path would follow a junction/symlink on the final
    # component and trash the target instead of the selected entry.
    real_parent = os.path.realpath(os.path.dirname(os.path.abspath(path)))
    target = os.path.normpath(os.path.join(real_parent, os.path.basename(path)))
    try:
        _send2trash(target)
    except OSError as e:
        # target-survives beats error-code checks: an mmap'd file (USD layer on a stage) surfaces as "path is invalid" or an OLE code depending on impl; the refusal is verified atomic.
        if os.path.exists(target):
            raise OSError(
                'A file inside is in use by Houdini or another program — a USD '
                'asset imported on a stage keeps its files locked. Remove it '
                'from the scene (or restart Houdini), then try again.\n'
                'Details: {}'.format(e)) from e
        raise


def atomic_write_json(path: str, payload, *, indent=None, ensure_ascii=True,
                      _before_publish=None, _publish_lock=None,
                      _before_replace=None, _after_replace=None) -> None:
    """Write JSON via a same-dir temp file + os.replace so a crash mid-write
    can't truncate the live file. Falls back to a direct write when the
    replace is blocked (Windows AV/Syncthing lock). Raises on failure; the
    temp file is always removed."""
    import json
    import tempfile
    parent = os.path.dirname(path) or '.'
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(
        prefix='.' + os.path.basename(path) + '.', suffix='.tmp', dir=parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(payload, f, indent=indent, ensure_ascii=ensure_ascii)
        try:
            os.chmod(tmp, 0o644)  # mkstemp's 0600 would leave a synced config owner-only
        except OSError:
            pass
        if _before_publish is not None:
            _before_publish()
        if _publish_lock is None:
            import contextlib
            _guard = contextlib.nullcontext()
        else:
            _guard = _publish_lock
        with _guard:
            if _before_replace is not None:
                _before_replace()
            try:
                os.replace(tmp, path)
            except PermissionError:
                with open(path, 'w', encoding='utf-8') as f:
                    json.dump(payload, f, indent=indent, ensure_ascii=ensure_ascii)
            if _after_replace is not None:
                _after_replace()
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def open_in_file_manager(path: str) -> None:
    """Open *path* in the OS file manager (Explorer / Finder / xdg-open)."""
    import platform
    import subprocess
    norm = os.path.normpath(path)
    if platform.system() == 'Windows':
        os.startfile(norm)
    elif platform.system() == 'Darwin':
        subprocess.Popen(['open', norm])
    else:
        subprocess.Popen(['xdg-open', norm])


def format_size(size_bytes):
    for unit in ('B', 'KB', 'MB', 'GB'):
        if size_bytes < 1024:
            return '{:.1f} {}'.format(size_bytes, unit) if unit != 'B' else '{} B'.format(size_bytes)
        size_bytes /= 1024.0
    return '{:.1f} TB'.format(size_bytes)

_SUBFOLDERS_CACHE = {}  # norm_root -> (mtime, [subfolders])


def find_subfolders(lib_root: str, max_depth: int = 4) -> list:
    """Find all candidate asset subdirectories under a library root, ignoring hidden/cache/texture folders."""
    if not lib_root or not os.path.isdir(str(lib_root)):
        return []
    norm_root = os.path.normpath(str(lib_root))
    try:
        current_mtime = os.path.getmtime(norm_root)
        cached = _SUBFOLDERS_CACHE.get(norm_root)
        if cached is not None and cached[0] == current_mtime:
            return list(cached[1])
    except OSError:
        return []

    subfolders = []
    ignored = {'.git', '.svn', '.cache', '__pycache__', 'thumbnails', '.thumbnails', '.soulassetlib'}

    try:
        for root, dirs, _ in os.walk(norm_root):
            rel = os.path.relpath(root, norm_root)
            if rel == '.':
                dirs[:] = [d for d in dirs if not d.startswith('.') and d.lower() not in ignored and not is_backup_dir_name(d)]
                continue
            depth = rel.count(os.sep) + 1
            if depth >= max_depth:
                dirs.clear()
            else:
                dirs[:] = [d for d in dirs if not d.startswith('.') and d.lower() not in ignored and not is_backup_dir_name(d)]
            subfolders.append(rel.replace(chr(92), '/'))
    except OSError:
        pass

    subfolders.sort(key=lambda s: s.lower())
    _SUBFOLDERS_CACHE[norm_root] = (current_mtime, list(subfolders))
    return subfolders


def is_usd_layer_file(fname: str) -> bool:
    """True if *fname* is an ancillary USD component layer (geo, payload, mtl, extra)."""
    low = fname.lower()
    if not (low.endswith('.usdc') or low.endswith('.usda') or low.endswith('.usd')):
        return False
    stem = os.path.splitext(low)[0]
    return (stem in ('geo', 'payload', 'mtl', 'extra') or
            stem.endswith('_geo') or stem.endswith('_payload') or
            stem.endswith('_mtl') or stem.endswith('_extra'))


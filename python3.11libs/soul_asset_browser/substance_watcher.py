"""Adobe Substance 3D Assets Downloads watcher and flat archive importer.

Security / startup design:
- Pure local filesystem + zipfile + QtCore (`QFileSystemWatcher` / `QTimer`).
- Zero ``ssl``, ``http``, or ``urllib`` imports so panel startup invariants stay intact.
- Only ingests archives/files written after watching begins, validates zip paths against
  traversal and executable payloads, and skips ``.sbsar`` / ``.sbs`` files.
"""

from __future__ import annotations

import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile

from PySide6.QtCore import QFileSystemWatcher, QObject, QStandardPaths, QTimer, Signal

from . import fs_utils


SUBSTANCE_ASSETS_URL = 'https://substance3d.adobe.com/assets'

SUPPORTED_MODEL_FORMATS = ('USD', 'FBX', 'GLTF', 'BLEND', 'OBJ')
SUPPORTED_TEX_RESOLUTIONS = ('1K', '2K', '4K', '8K')

_FORMAT_TO_EXTS = {
    'USD': ('.usdz', '.usdc', '.usda', '.usd'),
    'FBX': ('.fbx',),
    'GLTF': ('.gltf', '.glb'),
    'BLEND': ('.blend',),
    'OBJ': ('.obj',),
    'ABC': ('.abc',),
}
_FORMAT_PRIORITY = ('USD', 'FBX', 'GLTF', 'OBJ', 'BLEND', 'ABC')
_COMPANION_BY_EXT = {
    '.gltf': ('.bin',),
    '.obj': ('.mtl',),
}

_MODEL_EXTS = {
    '.usd', '.usdc', '.usda', '.usdz', '.fbx', '.gltf', '.glb', '.obj', '.blend', '.abc',
}
_COMPANION_EXTS = {'.bin', '.mtl'}
_IMAGE_EXTS = {'.png', '.jpg', '.jpeg', '.tif', '.tiff', '.tga', '.tx'}
_HDRI_EXTS = {'.hdr', '.exr', '.hdri'}
_SBSAR_EXTS = {'.sbsar'}
_SBS_SRC_EXTS = {'.sbs'}
_WATCHED_MODEL_EXTS = {'.fbx', '.usd', '.usdc', '.usda', '.usdz'}
_WATCHED_HDRI_EXTS = {'.exr'}
_WATCHED_EXTS = _SBSAR_EXTS | _WATCHED_MODEL_EXTS | _WATCHED_HDRI_EXTS
_PARTIAL_EXTS = {'.crdownload', '.part', '.tmp', '.download', '.opdownload', '.partial'}
_EXECUTABLE_EXTS = {
    '.exe', '.msi', '.bat', '.cmd', '.ps1', '.vbs', '.vbe',
    '.js', '.jse', '.wsf', '.wsh', '.sh', '.dll', '.sys',
    '.scr', '.com', '.cpl', '.lnk', '.reg',
}

_ENV_HINT_RE = re.compile(
    r'(?:^|[_\-\s/\\])(?:hdri?|hdrmaps|env|environment|panorama|latlong|equirect|equirectangular|ibl)(?:$|[_\-\s/\\])',
    re.I,
)
_RES_TOKEN_RE = re.compile(r'(?:^|[_\-\s/\\])(\d+k)(?:$|[_\-\s/\\.])', re.I)
_DIM_RES_MAP = {
    '512': '1K', '1024': '1K', '1K': '1K',
    '2048': '2K', '2K': '2K',
    '4096': '4K', '4K': '4K',
    '8192': '8K', '8K': '8K',
    '16384': '16K', '16K': '16K',
}
_DIM_TOKEN_RE = re.compile(r'(?:^|[_\-\s/\\])(512|1024|2048|4096|8192|16384)(?:$|[_\-\s/\\.])')
_PREVIEW_NAME_RE = re.compile(r'^(?:preview|thumb|thumbnail|render|sphere|shaderball|icon)(?:[_\-\s]\d+)?$', re.I)

_CHANNEL_ALIASES = {
    'basecolor': 'basecolor',
    'albedo': 'basecolor',
    'diffuse': 'basecolor',
    'color': 'basecolor',
    'col': 'basecolor',
    'normal': 'normal',
    'roughness': 'roughness',
    'glossiness': 'roughness',
    'metalness': 'metalness',
    'displacement': 'displacement',
    'bump': 'displacement',
    'height': 'displacement',
    'ao': 'ao',
    'arm': 'arm',
    'opacity': 'opacity',
    'emissive': 'emissive',
}


def resolve_downloads_dir(configured_dir: str = '') -> str:
    """Resolve the Downloads folder portably on Windows, macOS, and Linux."""
    raw = str(configured_dir or '').strip()
    if raw:
        expanded = os.path.abspath(os.path.expanduser(os.path.expandvars(raw)))
        return expanded
    try:
        loc = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
        if loc and str(loc).strip():
            return os.path.abspath(str(loc).strip())
    except Exception:
        pass
    return os.path.abspath(os.path.join(os.path.expanduser('~'), 'Downloads'))


def is_partial_download(path: str) -> bool:
    ext = os.path.splitext(str(path or ''))[1].lower()
    return ext in _PARTIAL_EXTS


def _safe_member_parts(member_name: str) -> list[str]:
    norm = str(member_name or '').replace('\\', '/').strip('/')
    if not norm:
        raise ValueError('Empty zip member path')
    parts = norm.split('/')
    for p in parts:
        if (not p or p in ('.', '..')
                or re.search(r'[<>:"|?*\x00-\x1f]', p)
                or p.endswith((' ', '.'))
                or re.fullmatch(r'(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?', p, re.I)):
            raise ValueError(f'Unsafe archive member path: {member_name}')
    return parts


def _detect_channel_key(stem: str) -> str:
    try:
        from .libraries.user import _detect_channel_prefix_res
        channel, _prefix, _res = _detect_channel_prefix_res(stem)
    except Exception:
        channel = None
    if not channel:
        return ''
    return _CHANNEL_ALIASES.get(str(channel).lower(), str(channel).lower())


def _normalize_preferred_maps(preferred_maps) -> set[str]:
    if not preferred_maps:
        return set()
    out = set()
    for ch in preferred_maps:
        key = str(ch or '').strip().lower()
        if not key:
            continue
        out.add(_CHANNEL_ALIASES.get(key, key))
    return out


def _detect_resolution(rel_path: str) -> str:
    m_all = _RES_TOKEN_RE.findall(rel_path.replace('\\', '/'))
    if m_all:
        return m_all[-1].upper()
    m_dims = _DIM_TOKEN_RE.findall(rel_path.replace('\\', '/'))
    if m_dims:
        return _DIM_RES_MAP.get(m_dims[-1], '')
    return ''


def _res_rank(res: str) -> int:
    m = re.match(r'^(\d+)K$', str(res or '').upper())
    return int(m.group(1)) if m else 0


def _pick_resolution_subset(items: list[tuple[str, str]], preferred_res: str) -> list[tuple[str, str]]:
    """If an archive bundles multiple resolution tiers (1K/2K/4K/8K), keep preferred_res."""
    if len(items) <= 1:
        return items
    by_res: dict[str, list[tuple[str, str]]] = {}
    no_res: list[tuple[str, str]] = []
    for item in items:
        rel = item[0]
        r = _detect_resolution(rel)
        if r:
            by_res.setdefault(r, []).append(item)
        else:
            no_res.append(item)
    if len(by_res) <= 1:
        return items
    pref_upper = str(preferred_res or '4K').strip().upper()
    if pref_upper in by_res:
        chosen = pref_upper
    else:
        pref_val = _res_rank(pref_upper) or 4
        # Closest resolution (prefer smaller/equal tie-breaker if equidistant)
        chosen = min(by_res.keys(), key=lambda r: (abs(_res_rank(r) - pref_val), _res_rank(r)))
    return by_res[chosen] + no_res


def _filter_texture_items(
    items: list[tuple[str, str]],
    preferred_maps: set[str],
    preferred_res: str,
) -> list[tuple[str, str]]:
    """Filter candidate texture files by preferred resolution and checked PBR map channels."""
    filtered = _pick_resolution_subset(items, preferred_res)
    if not preferred_maps:
        return filtered
    out: list[tuple[str, str]] = []
    for rel, ext in filtered:
        stem = os.path.splitext(os.path.basename(rel))[0]
        if _PREVIEW_NAME_RE.match(stem):
            continue
        ch = _detect_channel_key(stem)
        if ch:
            if ch in preferred_maps:
                out.append((rel, ext))
        else:
            out.append((rel, ext))
    return out


def _choose_collision_suffix(dest_dir: str, filenames: list[str]) -> str:
    """Return '' if no file collides in dest_dir, else '_substance' (or '_substance_2'...)."""
    if not filenames:
        return ''
    has_collision = any(os.path.exists(os.path.join(dest_dir, name)) for name in filenames)
    if not has_collision:
        return ''
    candidates = ['_substance'] + [f'_substance{i}' for i in range(2, 100)]
    for suffix in candidates:
        all_free = True
        for name in filenames:
            stem, ext = os.path.splitext(name)
            if os.path.exists(os.path.join(dest_dir, f'{stem}{suffix}{ext}')):
                all_free = False
                break
        if all_free:
            return suffix
    return f'_substance_{int(time.time())}'


def _apply_suffix_to_filename(filename: str, suffix: str) -> str:
    if not suffix:
        return filename
    stem, ext = os.path.splitext(filename)
    return f'{stem}{suffix}{ext}'


def _unique_flat_names(items: list[tuple[str, str]]) -> list[tuple[str, str, str]]:
    """Return [(rel, ext, basename), ...] avoiding in-batch basename collisions."""
    used: set[str] = set()
    out: list[tuple[str, str, str]] = []
    for rel, ext in items:
        base = os.path.basename(rel)
        stem, fext = os.path.splitext(base)
        candidate = base
        idx = 2
        while candidate.lower() in used:
            candidate = f'{stem}_{idx}{fext}'
            idx += 1
        used.add(candidate.lower())
        out.append((rel, ext, candidate))
    return out


def _pick_model_members(
    model_items: list[tuple[str, str]],
    companion_items: list[tuple[str, str]],
    preferred_format: str,
) -> list[tuple[str, str]]:
    pref = str(preferred_format or 'USD').strip().upper()
    order = [pref] + [f for f in _FORMAT_PRIORITY if f != pref]
    chosen_models: list[tuple[str, str]] = []
    for fmt in order:
        exts = set(_FORMAT_TO_EXTS.get(fmt, ()))
        matches = [item for item in model_items if item[1] in exts]
        if matches:
            chosen_models = matches
            break
    if not chosen_models:
        chosen_models = list(model_items)

    wanted_comp_exts: set[str] = set()
    for _rel, ext in chosen_models:
        wanted_comp_exts.update(_COMPANION_BY_EXT.get(ext, ()))
    chosen_companions = [item for item in companion_items if item[1] in wanted_comp_exts]
    return chosen_models + chosen_companions


def _write_member_from_zip(zf: zipfile.ZipFile, member_name: str, target_path: str) -> None:
    target_parent = Path(os.path.dirname(target_path)).resolve()
    target_parent.mkdir(parents=True, exist_ok=True)
    resolved = Path(target_path).resolve()
    if not resolved.is_relative_to(target_parent):
        raise ValueError(f'Target escapes destination folder: {target_path}')
    with zf.open(member_name, 'r') as src, open(resolved, 'wb') as dst:
        shutil.copyfileobj(src, dst, length=1024 * 64)


def _copy_single_file(src_path: str, target_path: str) -> None:
    os.makedirs(os.path.dirname(target_path), exist_ok=True)
    shutil.copy2(src_path, target_path)


def inspect_sbsar(sbsar_path: str) -> dict:
    """Return exposed ``.sbsar`` parameters quickly (in-process if ``hou`` is on main thread, else hython)."""
    if 'hou' in sys.modules and threading.current_thread() is threading.main_thread():
        from .hython_sbsar_export import inspect_sbsar_parms
        return inspect_sbsar_parms(sbsar_path)

    from . import geo_preview
    hython = geo_preview._find_hython()
    script_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'hython_sbsar_export.py')
    with tempfile.TemporaryDirectory(prefix='sal_sbsar_insp_') as tmp_dir:
        manifest_path = os.path.join(tmp_dir, '_inspect_manifest.json')
        result_path = os.path.join(tmp_dir, '_inspect_result.json')
        with open(manifest_path, 'w', encoding='utf-8') as f:
            json.dump({
                'action': 'inspect',
                'sbsar_path': os.path.abspath(sbsar_path),
                'result_path': os.path.abspath(result_path),
            }, f)
        proc = subprocess.run(
            [hython, '-B', script_path, manifest_path],
            timeout=60,
            **geo_preview._subprocess_kwargs(),
        )
        if os.path.isfile(result_path):
            with open(result_path, 'r', encoding='utf-8') as f:
                payload = json.load(f)
            if payload.get('ok'):
                return {'parms': payload.get('parms', []), 'planes': payload.get('planes', []), 'error': ''}
            raise RuntimeError(payload.get('error') or 'Failed to inspect SBSAR parameters.')
        stderr = (proc.stderr or b'').decode('utf-8', errors='replace').strip()
        raise RuntimeError(stderr or f'hython exited with code {proc.returncode}')


def _run_sbsar_exporter(
    sbsar_path: str,
    staging_dir: str,
    preferred_res: str,
    preferred_maps: list[str] | set[str],
    parm_overrides: dict | None = None,
    variant_suffix: str = '',
) -> list[str]:
    """Bake ``.sbsar`` maps in a headless hython process (never stalls Houdini GUI)."""
    exe_name = os.path.basename(sys.executable or '').lower()
    if 'hython' in exe_name:
        from .hython_sbsar_export import export_sbsar_to_textures
        return export_sbsar_to_textures(
            sbsar_path=sbsar_path,
            staging_dir=staging_dir,
            preferred_res=preferred_res,
            preferred_maps=list(preferred_maps or ()),
            parm_overrides=parm_overrides,
            variant_suffix=variant_suffix,
        )

    from . import geo_preview
    hython = geo_preview._find_hython()
    script_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'hython_sbsar_export.py')
    manifest_path = os.path.join(staging_dir, '_sbsar_manifest.json')
    result_path = os.path.join(staging_dir, '_sbsar_result.json')
    job = {
        'sbsar_path': os.path.abspath(sbsar_path),
        'staging_dir': os.path.abspath(staging_dir),
        'result_path': os.path.abspath(result_path),
        'preferred_res': preferred_res,
        'preferred_maps': list(preferred_maps or ()),
        'parm_overrides': dict(parm_overrides or {}),
        'variant_suffix': str(variant_suffix or ''),
    }
    with open(manifest_path, 'w', encoding='utf-8') as f:
        json.dump(job, f)

    proc = subprocess.run(
        [hython, '-B', script_path, manifest_path],
        timeout=180,
        **geo_preview._subprocess_kwargs(),
    )
    if os.path.isfile(result_path):
        with open(result_path, 'r', encoding='utf-8') as f:
            payload = json.load(f)
        if payload.get('ok'):
            return [p for p in payload.get('files', []) if os.path.isfile(p)]
        raise RuntimeError(payload.get('error') or 'Failed to export SBSAR maps.')
    stderr = (proc.stderr or b'').decode('utf-8', errors='replace').strip()
    raise RuntimeError(stderr or f'hython exited with code {proc.returncode}')


def _bake_sbsar_into_dir(
    sbsar_paths: list[str],
    dest_dir: str,
    pref_res: str,
    pref_maps: set[str],
    sbsar_exporter=None,
    parm_overrides: dict | None = None,
    variant_suffix: str = '',
) -> list[str]:
    """Bake one or more `.sbsar` files and copy flat into *dest_dir* with collision safety."""
    exporter = sbsar_exporter or _run_sbsar_exporter
    os.makedirs(dest_dir, exist_ok=True)
    imported: list[str] = []
    with tempfile.TemporaryDirectory(prefix='sal_sbsar_') as tmp_dir:
        staged_files: list[str] = []
        for idx, spath in enumerate(sbsar_paths):
            sub_stage = os.path.join(tmp_dir, f'item_{idx}')
            os.makedirs(sub_stage, exist_ok=True)
            if sbsar_exporter is None:
                out_files = exporter(
                    spath, sub_stage, pref_res, sorted(pref_maps),
                    parm_overrides=parm_overrides, variant_suffix=variant_suffix,
                )
            else:
                out_files = exporter(spath, sub_stage, pref_res, sorted(pref_maps))
            staged_files.extend(p for p in (out_files or ()) if os.path.isfile(p))
        if not staged_files:
            return []
        basenames = [os.path.basename(p) for p in staged_files]
        suffix = _choose_collision_suffix(dest_dir, basenames)
        for src_img, bname in zip(staged_files, basenames):
            out_name = _apply_suffix_to_filename(bname, suffix)
            target = os.path.join(dest_dir, out_name)
            shutil.copy2(src_img, target)
            imported.append(target)
    return imported


def bake_sbsar_into_folder(
    sbsar_path: str,
    dest_dir: str,
    preferred_res: str = '2K',
    preferred_maps=None,
    parm_overrides: dict | None = None,
    variant_suffix: str = '',
    sbsar_exporter=None,
) -> list[str]:
    """Manual bake helper called from the Inspector UI."""
    norm_maps = _normalize_preferred_maps(preferred_maps)
    return _bake_sbsar_into_dir(
        [sbsar_path],
        dest_dir,
        str(preferred_res or '2K').strip().upper(),
        norm_maps,
        sbsar_exporter=sbsar_exporter,
        parm_overrides=parm_overrides,
        variant_suffix=variant_suffix,
    )


def _classify_zip_members(names: list[str]):
    models: list[tuple[str, str]] = []
    companions: list[tuple[str, str]] = []
    hdr_candidates: list[tuple[str, str]] = []
    images: list[tuple[str, str]] = []
    sbsar_files: list[tuple[str, str]] = []
    saw_sbs_src = False
    saw_backplates = False

    for raw_name in names:
        if raw_name.endswith('/'):
            continue
        parts = _safe_member_parts(raw_name)
        if any(p.startswith('__MACOSX') or p in ('.DS_Store', 'Thumbs.db') for p in parts):
            continue
        base = parts[-1]
        lower = base.lower()
        ext = os.path.splitext(lower)[1]
        if ext in _EXECUTABLE_EXTS:
            raise ValueError(f'Archive rejected: contains executable file ({base})')
        # Skip backplates folders bundled with Substance HDRIs
        if any('backplate' in p.lower() for p in parts[:-1]) or 'backplate' in lower:
            saw_backplates = True
            continue
        # Scrap raw .sbs source files; keep compiled .sbsar archives
        if ext in _SBS_SRC_EXTS:
            saw_sbs_src = True
            continue
        norm_rel = str(PurePosixPath(*parts))
        if ext in _SBSAR_EXTS:
            sbsar_files.append((norm_rel, ext))
        elif ext in _MODEL_EXTS:
            models.append((norm_rel, ext))
        elif ext in _COMPANION_EXTS:
            companions.append((norm_rel, ext))
        elif ext in _HDRI_EXTS:
            hdr_candidates.append((norm_rel, ext))
        elif ext in _IMAGE_EXTS:
            images.append((norm_rel, ext))

    # Separate real HDRIs from PBR .exr texture maps (e.g. height/displacement/normal)
    hdris: list[tuple[str, str]] = []
    has_pbr_maps = any(_detect_channel_key(os.path.splitext(os.path.basename(r))[0]) for r, _ in images)
    for rel, ext in hdr_candidates:
        stem = os.path.splitext(os.path.basename(rel))[0]
        ch = _detect_channel_key(stem)
        is_env = saw_backplates or bool(_ENV_HINT_RE.search(rel)) or ext in ('.hdr', '.hdri')
        if ch and not is_env:
            images.append((rel, ext))
        elif has_pbr_maps and not models and not is_env:
            images.append((rel, ext))
        else:
            hdris.append((rel, ext))

    is_hdri_archive = bool(hdris) and (
        saw_backplates
        or any(_ENV_HINT_RE.search(r) for r, _ in hdris)
        or not has_pbr_maps
    )
    return models, companions, hdris, images, sbsar_files, saw_sbs_src, is_hdri_archive, has_pbr_maps


def ingest_substance_download(
    source_path: str,
    prefs: dict,
    fallback_dir: str = '',
    trash_fn=None,
    sbsar_exporter=None,
) -> dict:
    """Inspect a downloaded Substance archive or file and route assets cleanly.

    Returns dict with keys:
      ``status``: ``'imported'`` | ``'skipped'`` | ``'rejected'``
      ``kind``: ``'model'`` | ``'textures'`` | ``'hdri'`` | ``''``
      ``imported``: list of destination file paths
      ``dest_dirs``: list of root destination library folders modified
      ``label``: human-readable short summary
      ``reason``: explanation when skipped/rejected
    """
    src = str(source_path or '').strip()
    if not src or not os.path.isfile(src):
        return {'status': 'skipped', 'kind': '', 'imported': [], 'dest_dirs': [], 'label': '', 'reason': 'File missing.'}

    ext = os.path.splitext(src)[1].lower()
    if ext in _PARTIAL_EXTS:
        return {'status': 'skipped', 'kind': '', 'imported': [], 'dest_dirs': [], 'label': '', 'reason': 'Download in progress.'}
    if ext in _EXECUTABLE_EXTS:
        return {'status': 'rejected', 'kind': '', 'imported': [], 'dest_dirs': [], 'label': '', 'reason': f'Ignored executable file ({os.path.basename(src)}).'}
    if ext in _SBS_SRC_EXTS:
        return {'status': 'skipped', 'kind': '', 'imported': [], 'dest_dirs': [], 'label': '', 'reason': '.sbs source files are ignored.'}

    models_dir = os.path.expanduser(os.path.expandvars(str(prefs.get('substance_models_dir', '') or '').strip())) or fallback_dir
    textures_dir = os.path.expanduser(os.path.expandvars(str(prefs.get('substance_textures_dir', '') or '').strip())) or fallback_dir
    hdris_dir = os.path.expanduser(os.path.expandvars(str(prefs.get('substance_hdris_dir', '') or '').strip())) or fallback_dir

    pref_res = str(prefs.get('substance_preferred_tex_res', '2K') or '2K').strip().upper()
    pref_maps = _normalize_preferred_maps(prefs.get('substance_preferred_maps'))
    delete_archive = bool(prefs.get('substance_delete_archive', False))
    trash_callable = trash_fn or fs_utils.move_to_trash

    if ext in _SBSAR_EXTS:
        dest_root = textures_dir
        kind = 'sbsar'
    elif ext in _WATCHED_MODEL_EXTS:
        dest_root = models_dir
        kind = 'model'
    elif ext in _WATCHED_HDRI_EXTS:
        dest_root = hdris_dir
        kind = 'hdri'
    else:
        return {'status': 'skipped', 'kind': '', 'imported': [], 'dest_dirs': [], 'label': '', 'reason': 'Unsupported file type (watches .sbsar, .fbx, .usd, .exr).'}

    if not dest_root:
        return {'status': 'skipped', 'kind': kind, 'imported': [], 'dest_dirs': [], 'label': '', 'reason': 'No writable destination library folder configured.'}

    base = os.path.basename(src)
    suffix = _choose_collision_suffix(dest_root, [base])
    out_name = _apply_suffix_to_filename(base, suffix)
    target = os.path.join(dest_root, out_name)
    _copy_single_file(src, target)
    if delete_archive:
        try:
            trash_callable(src)
        except Exception:
            pass
    return {
        'status': 'imported',
        'kind': kind,
        'imported': [target],
        'dest_dirs': [dest_root],
        'label': out_name,
        'reason': '',
    }


class SubstanceDownloadWatcher(QObject):
    """Watches the configured/OS Downloads directory for newly completed Substance assets."""

    watch_state_changed = Signal(bool, str)
    processing_started = Signal(str)
    assets_imported = Signal(dict)
    import_error = Signal(str)
    _worker_finished = Signal(object, str, object, object)
    _main_thread_bake_req = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._watching = False
        self._watch_dir = ''
        self._started_at = 0.0
        self._prefs_getter = None
        self._fallback_dir_getter = None
        self._seen_keys: set[tuple[str, int, int]] = set()
        self._in_flight: set[str] = set()
        self._pending_sizes: dict[str, tuple[int, int]] = {}  # norm_path -> (size, stable_ticks)
        self._last_dir_mtime_ns: int = -1

        self._fs_watcher = QFileSystemWatcher(self)
        self._fs_watcher.directoryChanged.connect(self._scan_watch_dir)

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(1500)
        self._poll_timer.timeout.connect(self._scan_watch_dir)

        self._worker_finished.connect(self._on_worker_finished)
        self._main_thread_bake_req.connect(self._on_main_thread_bake)

    def is_watching(self) -> bool:
        return self._watching

    def watch_dir(self) -> str:
        return self._watch_dir

    def start(self, prefs_getter, fallback_dir_getter=None) -> tuple[bool, str]:
        self.stop(emit_signal=False)
        self._prefs_getter = prefs_getter
        self._fallback_dir_getter = fallback_dir_getter
        prefs = prefs_getter() if callable(prefs_getter) else {}
        watch_dir = resolve_downloads_dir(prefs.get('substance_watch_dir', ''))
        if not watch_dir or not os.path.isdir(watch_dir):
            msg = f'Downloads folder not found: {watch_dir or "(empty)"}'
            self.watch_state_changed.emit(False, msg)
            return False, msg

        self._watch_dir = watch_dir
        self._started_at = time.time()
        self._seen_keys.clear()
        self._last_dir_mtime_ns = -1
        self._in_flight.clear()
        self._pending_sizes.clear()

        # Snapshot pre-existing files so old Downloads are never touched
        try:
            with os.scandir(watch_dir) as it:
                for entry in it:
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    try:
                        st = entry.stat()
                        self._seen_keys.add((os.path.normcase(os.path.abspath(entry.path)), st.st_size, st.st_mtime_ns))
                    except OSError:
                        pass
        except OSError:
            pass

        self._fs_watcher.addPath(watch_dir)
        self._poll_timer.start()
        self._watching = True
        msg = f'Watching {watch_dir}'
        self.watch_state_changed.emit(True, msg)
        return True, msg

    def stop(self, emit_signal: bool = True) -> None:
        was_watching = self._watching
        self._watching = False
        self._poll_timer.stop()
        dirs = self._fs_watcher.directories()
        if dirs:
            self._fs_watcher.removePaths(dirs)
        self._pending_sizes.clear()
        self._in_flight.clear()
        if emit_signal and was_watching:
            self.watch_state_changed.emit(False, 'Downloads watch stopped.')

    def shutdown(self) -> None:
        self.stop(emit_signal=False)

    def _scan_watch_dir(self, *_args) -> None:
        if not self._watching or not self._watch_dir:
            return
        try:
            dir_st = os.stat(self._watch_dir)
        except OSError:
            return
        # Fast exit when nothing is pending stability check and Downloads dir mtime hasn't changed
        if not self._pending_sizes and not _args and dir_st.st_mtime_ns == self._last_dir_mtime_ns:
            return
        self._last_dir_mtime_ns = dir_st.st_mtime_ns
        try:
            with os.scandir(self._watch_dir) as it:
                entries = list(it)
        except OSError:
            return

        for entry in entries:
            try:
                name = entry.name
                ext = os.path.splitext(name)[1].lower()
                if ext not in _WATCHED_EXTS:
                    continue
                if is_partial_download(name):
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                path = entry.path
                norm = os.path.normcase(os.path.abspath(path))
                if norm in self._in_flight:
                    continue
                st = entry.stat()
                if st.st_size <= 0:
                    continue
                key = (norm, st.st_size, st.st_mtime_ns)
                if key in self._seen_keys:
                    continue

                prev = self._pending_sizes.get(norm)
                if prev is not None and prev[0] == st.st_size:
                    stable_ticks = prev[1] + 1
                else:
                    stable_ticks = 0
                self._pending_sizes[norm] = (st.st_size, stable_ticks)

                # Wait for 1 stable poll (~1.5s) and verify readable before spawning worker
                if stable_ticks < 1:
                    continue
                try:
                    with open(path, 'rb') as fp:
                        fp.read(4)
                except OSError:
                    continue

                self._pending_sizes.pop(norm, None)
                self._in_flight.add(norm)
                self._dispatch_ingest(path, norm, st.st_size, st.st_mtime_ns)
            except OSError:
                continue

    def _on_main_thread_bake(self, req: dict) -> None:
        ev = req['event']
        try:
            from .hython_sbsar_export import export_sbsar_to_textures
            req['files'] = export_sbsar_to_textures(
                sbsar_path=req['sbsar_path'],
                staging_dir=req['staging_dir'],
                preferred_res=req['preferred_res'],
                preferred_maps=req['preferred_maps'],
            )
        except Exception as exc:
            req['error'] = str(exc)
        finally:
            ev.set()

    def _sbsar_exporter_with_fallback(self, sbsar_path: str, staging_dir: str, preferred_res: str, preferred_maps) -> list[str]:
        try:
            return _run_sbsar_exporter(sbsar_path, staging_dir, preferred_res, preferred_maps)
        except Exception as sub_exc:
            if 'hou' not in sys.modules:
                raise
            ev = threading.Event()
            req = {
                'sbsar_path': sbsar_path,
                'staging_dir': staging_dir,
                'preferred_res': preferred_res,
                'preferred_maps': list(preferred_maps or ()),
                'files': [],
                'error': '',
                'event': ev,
            }
            self._main_thread_bake_req.emit(req)
            if not ev.wait(timeout=120):
                raise RuntimeError(f'Timed out baking {os.path.basename(sbsar_path)} (subprocess error: {sub_exc})')
            if req['error']:
                raise RuntimeError(f'{req["error"]} (subprocess: {sub_exc})')
            return [p for p in req['files'] if os.path.isfile(p)]

    def _dispatch_ingest(self, path: str, norm: str, size: int, mtime_ns: int) -> None:
        self.processing_started.emit(os.path.basename(path))
        prefs = dict(self._prefs_getter() or {}) if callable(self._prefs_getter) else {}
        fallback = str(self._fallback_dir_getter() or '') if callable(self._fallback_dir_getter) else ''

        def _run():
            try:
                result = ingest_substance_download(
                    path,
                    prefs,
                    fallback_dir=fallback,
                    sbsar_exporter=self._sbsar_exporter_with_fallback,
                )
            except Exception as exc:
                result = {
                    'status': 'rejected',
                    'kind': '',
                    'imported': [],
                    'dest_dirs': [],
                    'label': '',
                    'reason': str(exc),
                }
            self._worker_finished.emit(result, norm, size, mtime_ns)

        threading.Thread(target=_run, daemon=True, name='SoulSubstanceIngest').start()

    def _on_worker_finished(self, result: dict, norm: str, size: int, mtime_ns: int) -> None:
        self._in_flight.discard(norm)
        status = (result or {}).get('status', '')
        if status == 'imported':
            self._seen_keys.add((norm, size, mtime_ns))
            self.assets_imported.emit(result)
        elif status == 'rejected':
            self._seen_keys.add((norm, size, mtime_ns))
            reason = (result or {}).get('reason') or 'Rejected downloaded archive.'
            self.import_error.emit(reason)
        elif status == 'skipped':
            reason = (result or {}).get('reason') or ''
            # Keep incomplete zips retryable on future modification; mark explicit skips seen & surface reason
            if any(tok in reason for tok in ('Unsupported', 'no models', 'No images', 'No ', '.sbs ', 'No maps', 'Failed')):
                self._seen_keys.add((norm, size, mtime_ns))
                if reason:
                    self.import_error.emit(reason)

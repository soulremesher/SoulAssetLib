import json
import os
import re
from typing import Dict, List, Optional, Tuple

from .base import AssetEntry
from .. import fs_utils


_QUALITY_ORDER   = ['high', 'mid', 'low']
_FORMAT_ORDER    = ['texture-set', 'gltf', 'fbx', 'usd', 'additional-files', 'image']
_USD_EXTS        = {'.usd', '.usdc', '.usda', '.usdz'}
_ASSET_FOLDER_RE = re.compile(r'^.+-[0-9a-f]{8}$', re.IGNORECASE)

_MAP_CHANNEL = {
    'basecolor':    'basecolor',
    'albedo':       'basecolor',
    'normal':       'normal',
    'roughness':    'roughness',
    'ao':           'ao',
    'displacement': 'displacement',
    'specular':     'specular',
    'gloss':        'gloss',
    'opacity':      'opacity',
    'bump':         'bump',
    'translucency': 'translucency',
    'cavity':       'cavity',
}

_MATERIAL_LISTING_TYPES = {'material', 'surface', 'decal', 'brush'}

# assetCategories first key / semanticTags.asset_type → asset_type
_ASSET_TYPE_MAP = {
    'atlas':    'atlas',
    '3D plant': 'plant',
    'surface':  'material',
    'decal':    'material',
    'brush':    'material',
    '3D asset': 'model',
}

_IMAGE_EXTS      = {'.jpg', '.jpeg', '.png', '.tif', '.tiff', '.exr'}
_PREFER_EXTS     = {'.jpg', '.jpeg', '.png', '.tif', '.tiff'}
_RES_RE          = re.compile(r'^(\d+)[kK]$')
_FBX_VAR_LOD_RE  = re.compile(r'_Var([A-Za-z0-9]+)_LOD(\d+)\.fbx$', re.IGNORECASE)

# Lowercase filename-stem last token → channel (fallback when JSON URIs don't match)
_SUFFIX_TO_CHANNEL = {
    'basecolor':        'basecolor',
    'albedo':           'basecolor',
    'diffuse':          'basecolor',
    'normal':           'normal',
    'ao':               'ao',
    'ambientocclusion': 'ao',
    'roughness':        'roughness',
    'displacement':     'displacement',
    'height':           'displacement',
    'specular':         'specular',
    'gloss':            'gloss',
    'glossiness':       'gloss',
    'opacity':          'opacity',
    'alpha':            'opacity',
    'bump':             'bump',
    'translucency':     'translucency',
    'cavity':           'cavity',
    # UE GLTF export short codes (Fab Megaplants, T_id_4K_B.png / T_id_4K_N.png)
    'b':                'basecolor',
    'n':                'normal',
    # UE packed channels — B-O = base+opacity RGB used as basecolor (alpha discarded;
    #                       separate opacity map preferred when available)
    #                       ORT = occlusion+roughness+translucency (split in renderer builders)
    'b-o':              'basecolor',
    'ort':              'roughness_ort',
}

# Suffixes whose RGB is a packed/premultiplied variant of a channel that may also
# ship standalone. B-O is base colour matted against black, so its edges fringe
# dark once filtered — only use it when the plain B is absent.
_PACKED_SUFFIXES = {'b-o'}


def _read_json(path: str) -> dict:
    if fs_utils.skip_heavy_online_only(path):
        return {}
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


def _find_extracted_dir(parent_dir: str) -> Optional[str]:
    try:
        for name in os.listdir(parent_dir):
            if name.endswith('_extracted'):
                candidate = os.path.join(parent_dir, name)
                if os.path.isdir(candidate):
                    return candidate
    except OSError:
        pass
    return None


def _best_format_quality(asset_dir: str) -> Optional[Tuple[str, str, str]]:
    for fmt in _FORMAT_ORDER:
        fmt_dir = os.path.join(asset_dir, fmt)
        if not os.path.isdir(fmt_dir):
            continue
        # Standard: format/quality/metadata file present
        for quality in _QUALITY_ORDER:
            quality_dir = os.path.join(fmt_dir, quality)
            if os.path.isfile(os.path.join(quality_dir, 'metadata')):
                return fmt, quality, quality_dir
        # No metadata: format/quality/ exists and has an extracted subdir
        for quality in _QUALITY_ORDER:
            quality_dir = os.path.join(fmt_dir, quality)
            if _find_extracted_dir(quality_dir) is not None:
                return fmt, quality, quality_dir
        # No quality tier: extracted subdir sits directly under the format dir
        # (e.g. fbx/fbx_extracted or image/asset_extracted)
        if _find_extracted_dir(fmt_dir) is not None:
            return fmt, '', fmt_dir
    return None


def _resolve_geometry_file(extracted: str, names: Optional[List[str]] = None) -> str:
    if not extracted or not os.path.isdir(extracted):
        return ''
    if names is None:
        try:
            names = os.listdir(extracted)
        except OSError:
            return ''
    for f in names:
        if os.path.splitext(f)[1].lower() in _USD_EXTS:
            return os.path.join(extracted, f)
    # standard/ subfolder GLTF/GLB
    std_dir = os.path.join(extracted, 'standard')
    if os.path.isdir(std_dir):
        try:
            for f in os.listdir(std_dir):
                if f.lower().endswith(('.gltf', '.glb')):
                    return os.path.join(std_dir, f)
        except OSError:
            pass
    # root-level GLTF/GLB/FBX
    for ext in ('.gltf', '.glb', '.fbx'):
        for f in names:
            if f.lower().endswith(ext):
                return os.path.join(extracted, f)
    # FBX/ subfolder (Fab character assets ship with FBX inside a FBX/ dir)
    fbx_subdir = os.path.join(extracted, 'FBX')
    if os.path.isdir(fbx_subdir):
        try:
            for f in os.listdir(fbx_subdir):
                if f.lower().endswith('.fbx'):
                    return os.path.join(fbx_subdir, f)
        except OSError:
            pass
    return ''


def _detect_asset_type(listing_type: str, fmt: str) -> str:
    # listing_type is authoritative; some materials are packaged in gltf/fbx format
    if listing_type.lower() in _MATERIAL_LISTING_TYPES or fmt == 'texture-set':
        return 'material'
    return 'model'


def _resolve_fbx_plant_variants(extracted: str) -> List[dict]:
    """Return Quixel-compatible vars list for multi-file FBX plants.

    Detects filenames matching _Var<X>_LOD<N>.fbx and returns an empty list
    when fewer than two distinct variants are found.
    """
    var_map: Dict[str, Dict[int, str]] = {}
    scan_dirs = [extracted]
    fbx_sub = os.path.join(extracted, 'FBX')
    if os.path.isdir(fbx_sub):
        scan_dirs.append(fbx_sub)
    for scan_dir in scan_dirs:
        try:
            for fname in os.listdir(scan_dir):
                m = _FBX_VAR_LOD_RE.search(fname)
                if m:
                    var_key = m.group(1).upper()
                    lod_num = int(m.group(2))
                    var_map.setdefault(var_key, {})[lod_num] = os.path.join(scan_dir, fname)
        except OSError:
            pass
    if len(var_map) <= 1:
        return []
    vars_list = []
    for i, var_key in enumerate(sorted(var_map.keys()), start=1):
        lod_entries = [{'lod': lod, 'fbx': path}
                       for lod, path in sorted(var_map[var_key].items())]
        vars_list.append({'var': i, 'lods': lod_entries})
    return vars_list


def _resolve_usd_plant_variants(extracted: str, names: Optional[List[str]] = None) -> List[dict]:
    """Return [{'var': label, 'file': path}, ...] for multi-file USD plants.

    Returns [] when fewer than two USD files are found (single-file stays on
    the existing _load_model path). *names* is the folder's pre-fetched
    listing; falls back to os.listdir when None.
    """
    if names is None:
        try:
            names = os.listdir(extracted)
        except OSError:
            return []
    files = sorted(
        f for f in names
        if os.path.splitext(f)[1].lower() in _USD_EXTS
    )
    if len(files) < 2:
        return []
    result = []
    for f in files:
        stem = os.path.splitext(f)[0]
        label = re.sub(r'[^A-Za-z0-9_]', '_', stem.rsplit('_', 1)[-1])
        result.append({'var': label, 'file': os.path.join(extracted, f)})
    return result


def _resolve_models_from_json(asset_json: dict, extracted: str) -> List[dict]:
    """Build Quixel-compatible vars from the JSON 'models' section.

    Returns [] when fewer than two distinct variations have files on disk
    (single-variation assets should go through _load_model, not _load_plant).
    """
    var_map: Dict[int, Dict[int, str]] = {}
    real_extracted = os.path.realpath(extracted)
    for m in asset_json.get('models', []):
        uri     = m.get('uri', '')
        var_num = m.get('variation')
        lod_num = m.get('lod')
        if var_num is None or lod_num is None or not uri:
            continue
        fpath = os.path.join(extracted, uri)
        try:
            if (os.path.commonpath((real_extracted, os.path.realpath(fpath))) != real_extracted
                    or not os.path.isfile(fpath)):
                continue
        except ValueError:
            continue
        var_map.setdefault(int(var_num), {})[int(lod_num)] = fpath
    if len(var_map) <= 1:
        return []
    return [
        {'var': var_num, 'lods': [{'lod': lod, 'fbx': path}
                                   for lod, path in sorted(lods.items())]}
        for var_num, lods in sorted(var_map.items())
    ]


def fab_material_files(entry: AssetEntry) -> Dict[str, str]:
    extracted = entry.metadata.get('extracted') or ''
    result: Dict[str, str] = {}
    for m in entry.metadata.get('maps', []):
        ch = _MAP_CHANNEL.get((m.get('type') or '').lower())
        if not ch or ch in result:
            continue
        uri = m.get('uri', '')
        for base in (extracted,
                     os.path.join(extracted, 'standard'),
                     os.path.join(extracted, 'standard', 'Textures')):
            fpath = os.path.join(base, uri)
            if os.path.isfile(fpath):
                result[ch] = fpath
                break

    # Fallback: Fab downloads use {Title}_{id}_{res}_{Type}.jpg but JSON URIs
    # use {id}_{res}_{Type} — scan by filename suffix to fill missing channels.
    if extracted and len(result) < len(_MAP_CHANNEL):
        try:
            # candidates[ch] = (path, resolution_k, ext, packed) — a standalone
            # map beats a packed one, then highest res, then preferred ext
            candidates: Dict[str, tuple] = {}
            scan_dirs = [extracted]
            tex_sub = os.path.join(extracted, 'Textures')
            if os.path.isdir(tex_sub):
                scan_dirs.append(tex_sub)
            std_sub = os.path.join(extracted, 'standard')
            if os.path.isdir(std_sub):
                scan_dirs.append(std_sub)
                std_tex = os.path.join(std_sub, 'Textures')
                if os.path.isdir(std_tex):
                    scan_dirs.append(std_tex)
            for scan_dir in scan_dirs:
                for fname in os.listdir(scan_dir):
                    stem, ext = os.path.splitext(fname)
                    ext = ext.lower()
                    if ext not in _IMAGE_EXTS:
                        continue
                    # Billboard textures are for the 2D sprite LOD, not the 3D mesh
                    if 'billboard' in stem.lower():
                        continue
                    tokens = stem.split('_')
                    suffix = tokens[-1].lower() if tokens else ''
                    ch = _SUFFIX_TO_CHANNEL.get(suffix)
                    if not ch:
                        continue
                    packed = suffix in _PACKED_SUFFIXES
                    res = next((int(m.group(1)) for t in tokens
                                if (m := _RES_RE.match(t))), 0)
                    fpath = os.path.join(scan_dir, fname)
                    prev = candidates.get(ch)
                    if prev is None:
                        candidates[ch] = (fpath, res, ext, packed)
                    else:
                        _, prev_res, prev_ext, prev_packed = prev
                        if prev_packed != packed:
                            better = prev_packed
                        else:
                            better = res > prev_res or (
                                res == prev_res and ext in _PREFER_EXTS
                                and prev_ext not in _PREFER_EXTS)
                        if better:
                            candidates[ch] = (fpath, res, ext, packed)
            for ch, (fpath, _, _ext, _packed) in candidates.items():
                if ch not in result:
                    result[ch] = fpath
        except OSError:
            pass

    return result


def fab_geometry_file(entry: AssetEntry) -> Dict[str, str]:
    f = entry.metadata.get('file') or _resolve_geometry_file(
        entry.metadata.get('extracted') or ''
    )
    return {'file': f} if f else {}


def fab_asset_files(entry: AssetEntry) -> Dict[str, str]:
    if entry.asset_type in ('material', 'atlas'):
        return fab_material_files(entry)
    # Merge geometry path with any bundled PBR channels so renderer builders
    # can wire textures for models that ship with texture sets (e.g. Nordic Forest).
    result = fab_geometry_file(entry)
    result.update(fab_material_files(entry))
    return result

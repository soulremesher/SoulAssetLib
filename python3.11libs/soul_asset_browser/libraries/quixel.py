import os
import re
from typing import Dict, List, Optional

from .base import AssetEntry


_SUPPORTED_CATEGORIES = {'surface', '3d', '3dplant', 'atlas'}

# Quixel map type (lowercase) -> our channel name
_MAP_TYPE_TO_CHANNEL: Dict[str, str] = {
    'albedo':       'basecolor',
    'normal':       'normal',
    'normalbump':   'normal',
    'roughness':    'roughness',
    'displacement': 'displacement',
    'height':       'displacement',
    'ao':           'ao',
    'opacity':      'opacity',
    'metalness':    'metalness',
    'metallic':     'metalness',
    'specular':     'specular',
    'gloss':        'glossiness',
    'emissive':     'emissive',
    'translucency': 'translucency',
}


def _asset_id_from_folder(folder_name: str) -> str:
    """Extract the Quixel asset ID (last underscore segment) from a folder name.

    e.g. '3d_concrete_ujikdbrva' -> 'ujikdbrva'
         'asphalt_coarse_tl1hdibkw' -> 'tl1hdibkw'
    """
    return folder_name.rsplit('_', 1)[-1]


def _parse_resolution(res_str: str) -> int:
    """Convert a resolution string like '4096x4096' or '4K' to a sortable int."""
    if 'x' in res_str:
        try:
            return int(res_str.split('x')[0])
        except ValueError:
            pass
    m = re.match(r'(\d+)[Kk]', res_str)
    if m:
        return int(m.group(1)) * 1024
    try:
        return int(res_str)
    except (ValueError, TypeError):
        return 0


def _scan_plant_vars(folder: str) -> tuple:
    """Scan VarN/ subfolders of a 3dplant asset.

    Returns:
        vars_list — [{'var': N, 'lods': [{'lod': L, 'fbx': path}, ...]}, ...]
        lods_list — [{'lod': L}, ...]  unique LOD numbers (for the preview panel combo)
    """
    var_dir_pat = re.compile(r'^Var(\d+)$', re.IGNORECASE)
    fbx_pat     = re.compile(r'^Var(\d+)_LOD(\d+)\.fbx$', re.IGNORECASE)
    vars_data: list = []
    all_lod_nums: set = set()
    try:
        raw_entries = list(os.scandir(folder))
    except OSError:
        return [], []
    # Collect matched dirs as (var_num, entry) then sort numerically
    matched_vars = []
    for entry in raw_entries:
        if not entry.is_dir():
            continue
        m = var_dir_pat.match(entry.name)
        if m:
            matched_vars.append((int(m.group(1)), entry))
    matched_vars.sort(key=lambda x: x[0])
    for var_num, entry in matched_vars:
        var_lods = []
        try:
            for fname in sorted(os.listdir(entry.path)):
                fm = fbx_pat.match(fname)
                if fm:
                    lod_num = int(fm.group(2))
                    var_lods.append({'lod': lod_num, 'fbx': os.path.join(entry.path, fname)})
                    all_lod_nums.add(lod_num)
        except OSError:
            pass
        if var_lods:
            var_lods.sort(key=lambda l: l['lod'])
            vars_data.append({'var': var_num, 'lods': var_lods})
    lods_list = [{'lod': n} for n in sorted(all_lod_nums)]
    return vars_data, lods_list


def _scan_folder_textures(folder_path: str) -> Dict[str, str]:
    """Scan a folder for PBR textures by detecting the channel keyword in filenames.

    Handles filenames of the form: {anything}_{resolution}_{channel_type}.{ext}
    No asset-ID prefix required — works for atlas assets whose files use a
    shortened ID that differs from the JSON-derived asset ID.
    Highest-resolution file wins per channel.
    """
    pattern = re.compile(
        r'^.+_(\w+)_(\w+)\.(jpg|jpeg|png|exr)$',
        re.IGNORECASE,
    )
    best: Dict[str, tuple] = {}
    for fname in os.listdir(folder_path):
        m = pattern.match(fname)
        if not m:
            continue
        res_str, type_str, _ext = m.groups()
        channel = _MAP_TYPE_TO_CHANNEL.get(type_str.lower())
        if not channel:
            continue
        path = os.path.join(folder_path, fname)
        if not os.path.isfile(path):
            continue
        res = _parse_resolution(res_str)
        if channel not in best or res > best[channel][0]:
            best[channel] = (res, path)
    return {ch: data[1] for ch, data in best.items()}


def _scan_plant_textures(textures_folder: str, asset_id: str) -> Dict[str, str]:
    """Scan Textures/Atlas/ for a 3dplant asset.

    Quixel plant texture filenames follow ``{prefix}_{res}_{type}.{ext}`` where
    *prefix* is the human-readable name (e.g. ``TropicalPalm``), NOT the
    Quixel asset_id — so we can't anchor on it.  We instead split the stem on
    underscores and treat the last token as the channel type and the
    second-to-last as the resolution.  Highest-resolution file wins per
    channel.  ``asset_id`` is kept in the signature for call-site stability.
    """
    if not os.path.isdir(textures_folder):
        return {}
    valid_exts = ('.jpg', '.jpeg', '.png', '.exr')
    best: Dict[str, tuple] = {}
    for fname in os.listdir(textures_folder):
        if not fname.lower().endswith(valid_exts):
            continue
        stem  = os.path.splitext(fname)[0]
        parts = stem.split('_')
        if len(parts) < 3:
            continue
        type_str = parts[-1]
        res_str  = parts[-2]
        channel = _MAP_TYPE_TO_CHANNEL.get(type_str.lower())
        if not channel:
            continue
        path = os.path.join(textures_folder, fname)
        if not os.path.isfile(path):
            continue
        res = _parse_resolution(res_str)
        if channel not in best or res > best[channel][0]:
            best[channel] = (res, path)
    return {ch: data[1] for ch, data in best.items()}


def _scan_3d_textures(folder_path: str, asset_id: str,
                      preferred_lod: Optional[int] = None) -> Dict[str, str]:
    """Return channel→path for a 3D asset's texture maps.

    Scans filenames of the form:
        {asset_id}_{res}_{type}[_LOD{n}].{ext}

    Selection priority per channel (applied in order):
      1. Exact match for preferred_lod (when set)
      2. Shared texture with no LOD suffix
      3. LOD 0
      4. Lowest-numbered remaining LOD
    Within each priority tier, the highest-resolution file wins.
    """
    pattern = re.compile(
        r'^.*' + re.escape(asset_id) + r'_(\w+?)_(\w+?)(?:_LOD(\d+))?\.(jpg|jpeg|png|exr)$',
        re.IGNORECASE,
    )

    # channel -> list of (lod_num_or_None, resolution_int, path)
    candidates: Dict[str, list] = {}
    for fname in os.listdir(folder_path):
        m = pattern.match(fname)
        if not m:
            continue
        res_str, type_str, lod_str, _ext = m.groups()
        channel = _MAP_TYPE_TO_CHANNEL.get(type_str.lower())
        if not channel:
            continue
        path = os.path.join(folder_path, fname)
        if not os.path.isfile(path):
            continue
        lod_num = int(lod_str) if lod_str is not None else None
        res = _parse_resolution(res_str)
        candidates.setdefault(channel, []).append((lod_num, res, path))

    def _lod_priority(lod_num, preferred):
        """Lower return value = higher priority."""
        if preferred is not None and lod_num == preferred:
            return 0
        if lod_num is None:
            return 1      # shared (no LOD suffix)
        if lod_num == 0:
            return 2
        return 3 + lod_num

    result: Dict[str, str] = {}
    for ch, entries in candidates.items():
        best = min(entries, key=lambda e: (_lod_priority(e[0], preferred_lod), -e[1]))
        result[ch] = best[2]
    return result


def _scan_lods(folder: str, asset_id: str, names: Optional[List[str]] = None,
               ext: str = '.fbx') -> List[Dict]:
    """Return a list of LOD dicts sorted by LOD number.

    Each dict: {'lod': int, 'fbx': str, 'normal': str or None}

    Handles both plain naming (asset_id_LOD0.fbx) and prefixed naming
    (Aset_*_asset_id_LOD0.fbx) used by some Quixel asset types. *names* is the
    folder's pre-fetched listing; falls back to os.listdir when None.
    """
    fbx_pattern = re.compile(
        r'.*' + re.escape(asset_id) + r'_LOD(\d+)' + re.escape(ext) + r'$', re.IGNORECASE
    )
    normal_pattern = re.compile(
        r'.*' + re.escape(asset_id) + r'_.+_normal_lod(\d+)\.(?:jpg|jpeg|png)$',
        re.IGNORECASE,
    )
    all_files = names if names is not None else os.listdir(folder)
    normals_by_lod = {}
    for f in all_files:
        nm = normal_pattern.match(f)
        if nm:
            ln = int(nm.group(1))
            if ln not in normals_by_lod:
                normals_by_lod[ln] = os.path.join(folder, f)
    lods = []
    for fname in all_files:
        m = fbx_pattern.match(fname)
        if not m:
            continue
        lod_num = int(m.group(1))
        fbx_path = os.path.join(folder, fname)
        lods.append({'lod': lod_num, 'fbx': fbx_path, 'normal': normals_by_lod.get(lod_num)})
    lods.sort(key=lambda d: d['lod'])
    return lods


# Sentinel LOD number for the source-quality 'original' mesh — sorts after every
# real LOD (0..8) so High is pickable in the LOD combo but never the default.
HIGH_LOD = 99


def _scan_lods_from_manifest(folder: str, meta: dict, names: Optional[List[str]] = None,
                             exts=('.fbx', '.abc', '.obj')):
    """(lods, high_path) resolved from the manifest's ``meshes`` array.

    High-res-geo downloads name their meshes WITHOUT the asset id
    (``Aset_wood_tree_L_L_LOD0.fbx``), so the filename scan in `_scan_lods`
    finds nothing — the manifest is the authoritative mesh list. ``original``
    (High) meshes are returned separately as the fallback when no LODs exist.
    """
    all_files = names if names is not None else os.listdir(folder)
    present = {n.lower() for n in all_files}
    lods: List[Dict] = []
    high = ''
    for mesh in meta.get('meshes', []) or []:
        if not isinstance(mesh, dict):
            continue
        uris = [u.get('uri', '') for u in mesh.get('uris', []) or []
                if isinstance(u, dict)]
        pick = ''
        for ext in exts:
            pick = next((u for u in uris
                         if u.lower().endswith(ext) and u.lower() in present), '')
            if pick:
                break
        if not pick:
            continue
        if mesh.get('type') == 'lod':
            m = re.search(r'_lod(\d+)\.\w+$', pick, re.IGNORECASE)
            if m:
                lods.append({'lod': int(m.group(1)),
                             'fbx': os.path.join(folder, pick), 'normal': None})
        elif mesh.get('type') == 'original' and not high:
            high = os.path.join(folder, pick)
    lods.sort(key=lambda d: d['lod'])
    return lods, high


def _maps_from_components(components: list) -> List[Dict]:
    # newer Megascans manifests ship components[].uris[].resolutions[].formats[] and no top-level maps
    maps: List[Dict] = []
    for comp in components or []:
        if not isinstance(comp, dict):
            continue
        ctype = comp.get('type', '')
        for uri_entry in comp.get('uris', []) or []:
            for res_entry in uri_entry.get('resolutions', []) or []:
                resolution = res_entry.get('resolution', '')
                for fmt in res_entry.get('formats', []) or []:
                    uri = fmt.get('uri', '')
                    if uri:
                        maps.append({'type': ctype, 'uri': uri, 'resolution': resolution})
    return maps


def quixel_surface_channels(folder_path: str, maps: list) -> Dict[str, str]:
    """Channel→highest-res absolute path for a surface's ``maps`` array.

    Shared by the native provider and user-library foreign detection so both
    resolve a surface's textures identically.
    """
    best: Dict[str, tuple] = {}
    for m in maps:
        channel = _MAP_TYPE_TO_CHANNEL.get(m.get('type', '').lower())
        if not channel:
            continue
        uri = m.get('uri', '')
        if not uri:
            continue
        path = os.path.join(folder_path, uri)
        if not os.path.isfile(path):
            continue
        res = _parse_resolution(m.get('resolution', '0'))
        if channel not in best or res > best[channel][0]:
            best[channel] = (res, path)
    return {ch: data[1] for ch, data in best.items()}


def quixel_find_preview(folder_path: str, names: List[str]) -> Optional[str]:
    """Return the smallest ``*_Preview.png`` thumbnail in *names*, or None."""
    cands = [os.path.join(folder_path, f) for f in names if f.lower().endswith('_preview.png')]
    if len(cands) < 2:
        return cands[0] if cands else None
    # Bridge's extra ~700KB `<name>_surface_Preview.png` sorts before `<id>_Preview.png` and exceeds the gallery raw-thumb cap
    return min(cands, key=lambda p: os.path.getsize(p) if os.path.isfile(p) else float('inf'))


def quixel_asset_files(entry: AssetEntry) -> Dict[str, str]:
    # geometry rides the dict too — _ensure_cached pulls ONLY what's
    # enumerated here, and texture-only enumeration left FBX files on the
    # NAS (textures transferred, geo didn't). Builders skip non-channel keys.
    if entry.uses_plant_geo():
        asset_id = entry.metadata.get('quixel_id', '')
        textures_folder = entry.metadata.get('textures_folder', '')
        files: Dict[str, str] = {}
        if asset_id and textures_folder:
            files = _scan_plant_textures(textures_folder, asset_id)
        for var in entry.metadata.get('vars', []) or []:
            for lod in var.get('lods', []) or []:
                if isinstance(lod, dict) and lod.get('fbx'):
                    files['geo_var{}_lod{}'.format(
                        var.get('var', 0), lod.get('lod', 0))] = lod['fbx']
        return files

    if entry.asset_type == 'model':
        asset_id = entry.metadata.get('quixel_id', '')
        files = {}
        if asset_id:
            selected_lod = entry.metadata.get('selected_lod')
            files = _scan_3d_textures(entry.folder_path, asset_id,
                                      preferred_lod=selected_lod)
        for lod in entry.metadata.get('lods', []) or []:
            if isinstance(lod, dict) and lod.get('fbx'):
                files['geo_lod{}'.format(lod.get('lod', 0))] = lod['fbx']
        if entry.metadata.get('file'):
            files.setdefault('file', entry.metadata['file'])
        return files

    # atlas — scan folder directly (JSON components.formats are empty)
    if entry.asset_type == 'atlas':
        return _scan_folder_textures(entry.folder_path)

    # surface -> build channel map from the stored maps array
    return quixel_surface_channels(
        entry.folder_path, entry.metadata.get('quixel_maps', []))

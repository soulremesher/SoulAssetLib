import fnmatch
import functools
import hashlib
import json
import os
import re
import time
import itertools
from pathlib import Path
from collections import defaultdict
from typing import Dict, List, Optional, Tuple

from .base import AssetEntry, LibraryProvider, _ScanAborted
from .. import fs_utils
from ..scan_session import scan_scope, scan_cached, read_json



_IMAGE_EXTS   = {'.jpg', '.jpeg', '.png', '.tif', '.tiff', '.tx', '.tga'}
_HDR_EXTS     = {'.hdr', '.exr', '.hdri'}
# An .exr is usually a render pass / texture, only sometimes an environment map.
# Promote on explicit environment filename tokens or designated HDRI folders. Bare 'sky'/'dome'/
# '360' are excluded — too prone to false-promoting render passes.
_ENV_TOKENS   = {'hdri', 'hdr', 'hdrmaps', 'env', 'environment', 'panorama',
                 'latlong', 'equirect', 'equirectangular', 'ibl'}
_MODEL_EXTS   = {'.blend', '.fbx', '.obj', '.abc', '.gltf', '.glb', '.usd', '.usdc', '.usda', '.usdz', '.bgeo', '.bgeo.sc', '.vdb'}
# Same-stem geometry in one folder: the first format present keeps the bare name, the rest get ' (EXT)'
_GEO_FORMAT_ORDER = ('.fbx', '.abc', '.obj', '.gltf', '.glb', '.usd', '.usdc', '.usda', '.usdz', '.bgeo', '.bgeo.sc', '.vdb', '.blend')
_JSON_EXTS    = {'.json'}
_PALETTE_EXTS = {'.ase', '.gpl', '.aco', '.swatches'}
_PALETTE_TXT_RE = re.compile(r'palette|colors|colours|swatch|swatches|pantone|hex', re.IGNORECASE)
_HDA_EXTS = {'.hda', '.hdalc', '.hdanc', '.otl', '.otllc', '.otlnc'}
_SBSAR_EXTS = {'.sbsar'}
_FONT_EXTS  = {'.ttf', '.otf', '.ttc', '.pfb', '.pfa', '.woff', '.woff2'}
_VECTOR_EXTS = {'.svg', '.ai', '.eps'}
_IES_EXTS    = {'.ies'}
_AUDIO_EXTS  = {'.wav', '.mp3', '.flac', '.ogg', '.aiff', '.aif'}
_OPENCL_EXTS = {'.cl'}
_ALL_EXTS     = (_IMAGE_EXTS | _HDR_EXTS | _MODEL_EXTS | _HDA_EXTS
                 | _SBSAR_EXTS | _FONT_EXTS | _VECTOR_EXTS | _IES_EXTS | _AUDIO_EXTS | _OPENCL_EXTS)


def geo_ext_split(fname: str):
    """(stem, ext) treating '.bgeo.sc' as one compound extension — plain
    os.path.splitext only ever sees the trailing '.sc'. Every model-classification
    call site (scan and external-drop) must split through this, not os.path.splitext
    directly, or a compressed bgeo silently fails to classify as a model."""
    if fname.lower().endswith('.bgeo.sc'):
        return fname[:-8], fname[-8:].lower()
    stem, ext = os.path.splitext(fname)
    return stem, ext.lower()
_PREVIEW_EXTS = ('.jpg', '.jpeg', '.png')
_SKIP              = {'__pycache__', '.DS_Store', 'Thumbs.db'}
# mirrors usd_baker.material_cache_path; a literal avoids importing hou into the scan worker
_MATERIAL_CACHE_SUFFIX = '_material.usd'
# Keep these names local so the scan worker does not import hou through usd_baker.
_RENDERER_CACHE_RE = re.compile(r'^(.+)_(?:Karma|MaterialX)\.usd$')


def _renderer_cache_stem(fname: str, dirpath: str):
    """Untagged stem when *fname* is a renderer-tagged cache, else None.

    The cache dir (`usd/<stem>/`) is the true stem — an asset legitimately
    NAMED `Oak_Karma` lives in `usd/Oak_Karma/` and must not be misread as a
    tagged cache of `Oak`.
    """
    m = _RENDERER_CACHE_RE.match(fname)
    if not m:
        return None
    dir_stem = os.path.basename(dirpath.replace('\\', '/').rstrip('/'))
    stem = re.sub(r'_LOD\d+$', '', m.group(1), flags=re.IGNORECASE)
    return m.group(1) if stem == dir_stem else None
_THUMB_FOLDER_NAMES  = ('thumbnails', 'thumbnail', 'thumbs', 'thumb', 'previews', 'preview')
_MAX_PREVIEW_BYTES   = 10 * 1024 * 1024  # 10 MB (skip full-res panoramas misnamed as previews)


def _parse_ignore_patterns(raw: str) -> List[str]:
    """Parse comma-separated globs into a lowercased, validated list."""
    out: List[str] = []
    for piece in (raw or '').split(','):
        g = piece.strip().lower()
        if not g:
            continue
        # ".jpg" → "*.jpg" so bare extensions work without explicit wildcard.
        if g.startswith('.') and not any(c in g for c in ('*', '?', '[')):
            g = '*' + g
        try:
            fnmatch.translate(g)
        except re.error:
            continue
        out.append(g)
    return out


def norm_skip_dirs(rels) -> List[str]:
    """Per-machine root-relative folders the walk never descends into (machine_config.skipped_dirs), as lowercase '/' keys."""
    return sorted({d.replace('\\', '/').strip('/').lower() for d in (rels or []) if d and d.strip('/')})


def _is_glob(rel: str) -> bool:
    # only asset_tree._scan_target authors globs and it always ends them with '*'; a real folder named 'Rocks [Large]' must stay literal
    return '*' in rel


@functools.lru_cache(maxsize=256)
def _compile_globs(globs_tuple: tuple):
    return re.compile('|'.join(fnmatch.translate(g) for g in globs_tuple), re.IGNORECASE).match


def _skipped_rel(rel_lower: str, exact: set, globs: List[str]) -> bool:
    if rel_lower in exact:
        return True
    if not globs:
        return False
    return _compile_globs(tuple(globs))(rel_lower) is not None


def _matches_any(name: str, globs: List[str]) -> bool:
    if not globs:
        return False
    return _compile_globs(tuple(globs))(name) is not None


# Sync/OS junk filtered unconditionally (dotfiles are dropped separately), so
# per-library ignore config only ever carries user-added patterns.
_BUILTIN_IGNORE_GLOBS = _parse_ignore_patterns('*conflicted copy*, desktop.ini, ~$*, *.tmp')

_ICLOUD_SIDECAR_RE = re.compile(r'^\.(.+)\.icloud$')


def _resolve_icloud_sidecars(filenames):
    """Un-hide legacy iCloud eviction stubs so evicted assets stay visible.

    On older macOS / cross-machine sync an evicted file can appear as a hidden
    '.<name>.icloud' stub instead of a dataless '<name>'. The stub starts with
    '.', so the scan's dotfile filter would drop it and the asset would vanish.
    Map the stub back to '<name>' (deduping against a real same-named file).
    Modern eviction keeps the real name + SF_DATALESS (handled by is_online_only)
    and hits the no-op early-out below — keeping non-iCloud scans byte-identical.
    """
    if not any(f.startswith('.') and f.endswith('.icloud') for f in filenames):
        return filenames
    seen = set(filenames)
    out = []
    for f in filenames:
        m = _ICLOUD_SIDECAR_RE.match(f)
        if not m:
            out.append(f)
            continue
        real = m.group(1)
        if real not in seen:
            seen.add(real)
            out.append(real)
    return out


def _is_node_tree_json(path):
    """Return True only if the JSON file contains our node-tree schema keys."""
    return _node_tree_probe(path)[0]


_RENDERER_KEYWORDS = [
    ('karma', ('karma', 'mtlx')),
]


def _detect_renderer(data: dict) -> str:
    rnt = data.get('root_network_type', '').lower()
    for renderer, keywords in _RENDERER_KEYWORDS:
        for kw in keywords:
            if kw in rnt:
                return renderer
    for node in data.get('nodes', []):
        nt = node.get('type', '').lower()
        for renderer, keywords in _RENDERER_KEYWORDS:
            for kw in keywords:
                if kw in nt:
                    return renderer
    # MaterialX builder subnets have shader_rendercontextname = "mtlx"
    for sp in data.get('spare_parms', []):
        if sp.get('name') == 'shader_rendercontextname':
            val = (sp.get('default') or [''])[0].lower()
            if val in ('mtlx', 'kma'):
                return 'karma'
            break
    return ''


_HOUDINI_LIGHT_TYPES = (
    'hlight', 'envlight', 'indirectlight',
    'light', 'domelight', 'distantlight', 'cylinderlight',
    'spherelight', 'disklight',
)
_ALL_LIGHT_TYPES = _HOUDINI_LIGHT_TYPES
_CAMERA_NODE_TYPES = ('cam',)


def _classify_light_renderer(type_str: str) -> str:
    t = type_str.lower()
    if any(lt in t for lt in _HOUDINI_LIGHT_TYPES):
        return 'karma'
    return ''


def _detect_rig_type(data: dict) -> tuple:
    """Return (rig_type, light_renderer). light_renderer only set for lights."""
    rnt = data.get('root_network_type', '').lower()
    if any(lt in rnt for lt in _ALL_LIGHT_TYPES):
        return 'light', _classify_light_renderer(rnt)
    if any(ct in rnt for ct in _CAMERA_NODE_TYPES):
        return 'camera', ''
    nodes = data.get('nodes', [])
    has_lights = False
    for n in nodes:
        t = n.get('type', '').lower()
        if any(lt in t for lt in _ALL_LIGHT_TYPES):
            has_lights = True
    has_cameras = any(
        any(ct in n.get('type', '').lower() for ct in _CAMERA_NODE_TYPES)
        for n in nodes
    )
    if has_lights and not has_cameras:
        return 'light', 'karma'
    if has_cameras and not has_lights:
        return 'camera', ''
    return '', ''


_GEO_NODE_TYPES = ('geo',)


def _has_geometry(data: dict) -> bool:
    rnt = data.get('root_network_type', '').lower()
    if any(gt in rnt for gt in _GEO_NODE_TYPES):
        return True
    return any(
        any(gt in n.get('type', '').lower() for gt in _GEO_NODE_TYPES)
        for n in data.get('nodes', [])
    )


def _is_usd_material(data: dict, renderer: str) -> bool:
    """True if the material is a USD/Solaris material rather than a native vopnet."""
    return False


def _node_tree_meta(path):
    """Return a lightweight metadata dict from a node-tree JSON without loading all parms."""
    return _node_tree_probe(path)[1]


# ponytail: unbounded, but entries are (bool, small flat dict) — a cap is not worth it
_NODE_TREE_PROBE_CACHE = {}


def _node_tree_probe(path):
    """Parse a scan-relevant JSON once per (path, mtime): (is_node_tree, meta).

    The scan walk otherwise parses every node-tree JSON twice — once to filter
    it out of the texture listing, once for its metadata."""
    try:
        key = (path, os.path.getmtime(path))
    except OSError:
        return (False, {})
    hit = _NODE_TREE_PROBE_CACHE.get(key)
    if hit is not None:
        return hit
    try:
        d = read_json(path)
        if d.get('soul_format') == 'soul-material-parameter-preset-v1':
            renderer = ''
            nt = (d.get('node_type') or '').lower()
            for r_name, keywords in _RENDERER_KEYWORDS:
                for kw in keywords:
                    if kw in nt:
                        renderer = r_name
                        break
                if renderer:
                    break
            result = (True, {
                'root_network_type': d.get('node_type', ''),
                'soul_format':       d.get('soul_format', ''),
                'soul_asset_id':     d.get('id', ''),
                'node_count':        1,
                'renderer':          renderer,
                'is_usd':            False,
                'rig_type':          '',
                'light_renderer':    '',
                'has_geo':           False,
                'material_flag':     True,
                'is_material_preset': True,
                'preset_data':       d,
            })
        elif 'schema_version' not in d or 'nodes' not in d:
            result = (False, {})
        else:
            rig_type, light_renderer = _detect_rig_type(d)
            renderer = _detect_renderer(d) if not rig_type else ''
            if d.get('soul_format') == 'soul-native-material-network-v1':
                renderer = d.get('renderer') or renderer
            is_usd = _is_usd_material(d, renderer) if renderer else False
            result = (True, {
                'root_network_type': d.get('root_network_type', ''),
                'soul_format':       d.get('soul_format', ''),
                'soul_asset_id':     d.get('soul_asset_id', ''),
                'node_count':        len(d.get('nodes', [])),
                'renderer':          renderer,
                'is_usd':            is_usd,
                'rig_type':          rig_type,
                'light_renderer':    light_renderer,
                'has_geo':           _has_geometry(d),
                'material_flag':     bool(d.get('root_material_flag', False)),
            })
    except Exception:
        result = (False, {})
    _NODE_TREE_PROBE_CACHE[key] = result
    return result


# Vendor-generated preview/render files — not PBR maps, should never appear as
# texture entries.  Matched case-insensitively against the filename (not path).
_VENDOR_PREVIEW_RE = re.compile(
    r'^(Substance[_\s]Alchemist|Cinema[_\s]4D|Marmoset)[_\s]',
    re.IGNORECASE,
)

# Ordered list of (channel_name, [token_keywords]).
# Order matters: more specific entries first so 'basecolor' wins over 'color'.
_CHANNEL_KEYWORDS: List[Tuple[str, List[str]]] = [
    ('basecolor',    ['basecolor', 'base_color', 'albedo', 'diffuse', 'diff', 'color', 'col', 'bc', 'alb', 'dif']),
    ('roughness',    ['roughness', 'rough', 'rgh', 'rou']),
    ('metalness',    ['metalness', 'metallic', 'metal', 'met', 'mtl']),
    ('normal',       ['normal', 'normalgl', 'normaldx', 'nrm', 'nor', 'nrml', 'norm']),
    ('bump',         ['bump', 'bmp', 'height', 'hgt']),
    ('displacement', ['displacement', 'disp', 'dp', 'displace']),
    ('ao',           ['ao', 'ambientocclusion', 'ambient_occlusion', 'occlusion', 'occ']),
    ('arm',          ['arm', 'orm', 'rma']),
    # No builder wires cavity; listed so the map groups into its material instead of leaking as a standalone texture asset.
    ('cavity',       ['cavity', 'cav']),
    ('opacity',      ['opacity', 'alpha', 'transparency', 'mask', 'msk', 'opac']),
    ('emissive',     ['emissive', 'emission', 'emit', 'glow']),
    ('glossiness',   ['glossiness', 'gloss', 'gls']),
    ('sheenopacity',    ['sheenweight', 'sheenopacity', 'sheenopac']),
    ('sheenroughness',  ['sheenroughness', 'sheenrough']),
    ('sheencolor',      ['sheencolor', 'sheen']),
    ('anisotropyangle', ['anisotropyrotation', 'anisorotation', 'anisotropyangle', 'anisoangle']),
    ('anisotropylevel', ['anisotropylevel', 'anisotropy', 'aniso', 'anisolevel']),
    ('specular',     ['specular', 'spec', 'spc', 'refl', 'reflection', 'specularlevel', 'speclevel', 'specularweight']),
    ('translucency', ['translucency', 'translucent', 'sss', 'scattering', 'scatteringcolor']),
    # SSS weight, not a translucency alias — unlisted it split GSG/Cargo materials in two.
    ('scatteringweight', ['scatteringweight', 'scatterweight']),
    ('transmission', ['transmission', 'refraction', 'trans']),
]

_KW_TO_CHANNEL: Dict[str, str] = {}
for _ch, _kws in _CHANNEL_KEYWORDS:
    for _kw in _kws:
        _KW_TO_CHANNEL[_kw] = _ch

# Two-adjacent-token compound keywords (e.g. "Base Color" split by the tokeniser).
# Checked before single-token matching so both tokens are stripped from the prefix.
_COMPOUND_KEYWORDS: Dict[Tuple[str, str], str] = {
    ('base',    'color'):     'basecolor',
    ('ambient', 'occlusion'): 'ao',
    ('sheen',      'weight'):    'sheenopacity',
    ('sheen',      'roughness'): 'sheenroughness',
    ('sheen',      'color'):     'sheencolor',
    ('specular',   'level'):     'specular',
    ('specular',   'weight'):    'specular',
    ('anisotropy', 'rotation'):  'anisotropyangle',
    ('anisotropy', 'level'):     'anisotropylevel',
}

# Vendor workflow/LOD tokens that some libraries append AFTER the channel + res
# (e.g. Poliigon "<asset>_COL_2K_METALNESS"). Stripped from the tail before
# channel detection so the real channel token isn't shadowed.
_WORKFLOW_SUFFIX = {'metalness', 'specular'}
# Normal-map variant tags some libraries append AFTER the channel token
# (e.g. GSG "<asset>_NORM_OGL", or "_DX"). Stripped from the tail so the
# 'norm' below them is read as the channel and the file groups with the
# material instead of being left as a loose texture.
_NORMAL_VARIANT_SUFFIX = {'ogl', 'opengl', 'dx', 'directx', 'gl'}   # bare 'gl' is Poly Haven ('_nor_gl_4k')
_LOD_TOKEN_RE = re.compile(r'lod\d+', re.IGNORECASE)
# Poliigon colour-variant tag ("<asset>_COL_VAR1_4K_METALNESS") — numeric only; Fab's letter variants (VarA) are model names, not texture channels.
_VARIANT_TOKEN_RE = re.compile(r'var\d+', re.IGNORECASE)


def _kw_lookup(tok: str) -> Optional[str]:
    """Channel for a token, retrying with a trailing bit-depth digit run stripped
    (e.g. 'disp16' → 'disp') so 16-bit variants resolve to their base channel."""
    ch = _KW_TO_CHANNEL.get(tok)
    if ch is not None:
        return ch
    stripped = re.sub(r'\d+$', '', tok)
    if stripped != tok:
        return _KW_TO_CHANNEL.get(stripped)
    return None


def _detect_in(lower_tokens: List[str], avail: List[int]) -> Tuple[Optional[str], set]:
    """Channel + claimed indices from the tail of *avail* (compound pair first)."""
    if len(avail) >= 2:
        i, j = avail[-2], avail[-1]
        ch = _COMPOUND_KEYWORDS.get((lower_tokens[i], lower_tokens[j]))
        if ch is not None:
            return ch, {i, j}
    if avail:
        i = avail[-1]
        ch = _kw_lookup(lower_tokens[i])
        if ch is not None:
            return ch, {i}
    return None, set()


def _texture_bitdepth(fname: str) -> int:
    """Infer bit depth from filename tokens (e.g. 'DISP16' → 16); default 8.
    Used to resolve a (channel, res) collision between 8- and 16-bit variants."""
    stem = os.path.splitext(fname)[0]
    for tok in re.split(r'[_\-\s]+', stem.lower()):
        if tok in ('16bit', '16b'):
            return 16
        if tok in ('8bit', '8b'):
            return 8
        m = re.fullmatch(r'([a-z]+)(\d+)', tok)
        if m and m.group(1) in _KW_TO_CHANNEL and m.group(2) in ('8', '16', '32'):
            return int(m.group(2))
    return 8


_HDRI_RES_TOKEN_RE = re.compile(r'(?:^|[_\-\.\s])(\d+k)(?=$|[_\-\.\s])', re.IGNORECASE)


def _hdri_base_and_version(fname: str) -> Tuple[str, str, str]:
    """Return ``(canonical_base, res_str, version_label)`` for an HDRI filename."""
    stem, ext = os.path.splitext(fname)
    fmt = ext.lstrip('.').upper() or 'HDR'
    m = _HDRI_RES_TOKEN_RE.search(stem)
    res_tok = m.group(1).upper() if m else ''
    if m:
        stripped = _HDRI_RES_TOKEN_RE.sub(' ', stem).strip()
        base = re.sub(r'[\s_\-\.]+$', '', re.sub(r'^[\s_\-\.]+', '', stripped)).strip()
        if not base:
            base = stem
    else:
        base = stem
    label = f'{res_tok} {fmt}'.strip() if res_tok else fmt
    return base, res_tok, label


def _parse_res(res_str: str) -> int:
    """'4K' → 4096, '8K EXR' → 8192, 'Auto' → 0."""
    try:
        tok = str(res_str).strip().split()[0].upper()
        return int(tok.rstrip('K')) * 1024
    except (ValueError, AttributeError, IndexError):
        return 0


def pick_resolution(res_map: Dict[str, str], selected_res: str) -> str:
    """One path from a {res: path} map — selected res, else 'Auto', else highest."""
    if selected_res and selected_res in res_map:
        return res_map[selected_res]
    if 'Auto' in res_map:
        return res_map['Auto']
    return res_map[max(res_map, key=_parse_res)]


PBR_MAP_LABELS: Dict[str, str] = {
    'basecolor':        'Base Color',
    'albedo':           'Albedo',
    'diffuse':          'Diffuse',
    'color':            'Color',
    'normal':           'Normal',
    'roughness':        'Roughness',
    'metalness':        'Metalness',
    'displacement':     'Displacement',
    'ao':               'AO',
    'arm':              'ARM',
    'bump':             'Bump',
    'specular':         'Specular',
    'opacity':          'Opacity',
    'emissive':         'Emissive',
    'glossiness':       'Glossiness',
    'cavity':           'Cavity',
    'transmission':     'Transmission',
    'translucency':     'Translucency',
    'scatteringweight': 'Scattering Weight',
    'sheencolor':       'Sheen Color',
    'sheenroughness':   'Sheen Roughness',
    'sheenopacity':     'Sheen Opacity',
    'anisotropylevel':  'Anisotropy Level',
    'anisotropyangle':  'Anisotropy Angle',
}

PBR_MAP_ORDER: Tuple[str, ...] = (
    'basecolor', 'albedo', 'diffuse', 'color',
    'normal', 'roughness', 'metalness', 'displacement',
    'ao', 'arm', 'bump', 'specular', 'opacity', 'emissive',
    'glossiness', 'cavity', 'transmission', 'translucency',
    'scatteringweight', 'sheencolor', 'sheenroughness', 'sheenopacity',
    'anisotropylevel', 'anisotropyangle',
)


def ordered_pbr_maps(entry: AssetEntry) -> List[Tuple[str, str, str]]:
    """Return ordered [(channel_key, display_label, resolved_file_path), ...] for a PBR entry."""
    if entry is None:
        return []
    md = entry.metadata or {}
    channels = md.get('channels') or {}
    if not channels and getattr(entry, 'library', None) is not None:
        try:
            files = entry.library.get_asset_files(entry) or {}
            channels = {
                k: v for k, v in files.items()
                if k != 'file' and not str(k).startswith('dep_') and v
            }
        except Exception:
            channels = {}
    if not channels:
        return []
    selected_res = md.get('selected_resolution', '')
    order_index = {ch: idx for idx, ch in enumerate(PBR_MAP_ORDER)}
    sorted_keys = sorted(
        channels.keys(),
        key=lambda k: (order_index.get(str(k).lower(), len(PBR_MAP_ORDER)), str(k).lower()),
    )
    out: List[Tuple[str, str, str]] = []
    for ch in sorted_keys:
        res_map = channels.get(ch)
        if not res_map:
            continue
        if isinstance(res_map, dict):
            path = pick_resolution(res_map, selected_res)
        else:
            path = str(res_map)
        if not path:
            continue
        label = PBR_MAP_LABELS.get(str(ch).lower(), str(ch).replace('_', ' ').title())
        out.append((str(ch), label, path))
    return out


def pbr_basecolor_path(entry: AssetEntry) -> Optional[str]:
    """Return the resolved Base Color map path for *entry* (falling back to preview_path)."""
    if entry is None:
        return None
    maps = ordered_pbr_maps(entry)
    for ch, _label, path in maps:
        if ch.lower() in ('basecolor', 'albedo', 'diffuse', 'color') and path:
            return path
    if entry.preview_path:
        return entry.preview_path
    if maps:
        return maps[0][2]
    return None


_RES_DIR_RE = re.compile(r'\d+k', re.I)


def _res_dir_label(name: str) -> Optional[str]:
    """Folder name → normalized resolution label ('1k' → '1K'), or None — kept a tight fullmatch so '4K_HQ'/'textures' never qualify."""
    return name.upper() if _RES_DIR_RE.fullmatch(name) else None


_SBS_VAR_RE = re.compile(r'__var_([A-Za-z0-9\-]+?)(?:_(substance\d*))?$', re.IGNORECASE)


def _detect_channel_prefix_res(stem: str) -> Tuple[Optional[str], str, Optional[str]]:
    """Return (channel, group_prefix, resolution_str) for a texture filename stem.

    Splits on underscores/hyphens/spaces and matches whole tokens against
    _CHANNEL_KEYWORDS so partial-word matches (e.g. 'met' in 'metal_sheet') are
    avoided.  Returns (None, stem, None) if no channel keyword is detected.
    """
    var_label = ''
    vm = _SBS_VAR_RE.search(stem)
    if vm:
        var_name = vm.group(1).replace('-', ' ').strip()
        dup_tok = vm.group(2) or ''
        var_label = f'{var_name} ({dup_tok})' if dup_tok else var_name
        stem = stem[:vm.start()]

    tokens = re.split(r'[_\-\s]+', stem)
    lower_tokens = [t.lower() for t in tokens]

    # Detect resolution tokens (e.g. '2k', '4K')
    res_indices: set = set()
    for i, tok in enumerate(lower_tokens):
        if re.fullmatch(r'\d+k', tok):
            res_indices.add(i)
    res_str = lower_tokens[max(res_indices)].upper() if res_indices else None

    # Strip a trailing run of vendor workflow / variant / LOD tokens (Poliigon's
    # '_COL_VAR1_4K_METALNESS') so the real channel token below can be read.
    # Res tokens are skipped over, not stopped at — a strippable run may
    # straddle one, and a wrongly-stripped real channel is rescued below.
    suffix_indices: set = set()
    substance_tag = ''
    k = len(tokens) - 1
    at_tail = True   # a workflow tag is only ever the FINAL token — '<x>_METALNESS_4K_METALNESS' must keep its inner (real) channel token
    while k >= 0:
        if k in res_indices:
            k -= 1
            continue
        if at_tail and re.fullmatch(r'substance\d*', lower_tokens[k]):
            suffix_indices.add(k)
            substance_tag = lower_tokens[k]
            k -= 1
            continue
        if ((at_tail and lower_tokens[k] in _WORKFLOW_SUFFIX)
                or lower_tokens[k] in _NORMAL_VARIANT_SUFFIX
                or _VARIANT_TOKEN_RE.fullmatch(lower_tokens[k])
                or _LOD_TOKEN_RE.fullmatch(lower_tokens[k])):
            suffix_indices.add(k)
            at_tail = False
            k -= 1
            continue
        break

    # Channel keyword from the TAIL — channel names are suffixes, so right-to-left
    # avoids false matches when the asset name contains a channel keyword.
    avail = [i for i in range(len(tokens)) if i not in res_indices and i not in suffix_indices]
    channel, ch_indices = _detect_in(lower_tokens, avail)

    # If suffix-stripping hid the only channel (a library whose real channel token
    # IS 'metalness'/'specular'), retry without stripping.
    if channel is None:
        suffix_indices = set()
        substance_tag = ''
        avail = [i for i in range(len(tokens)) if i not in res_indices]
        channel, ch_indices = _detect_in(lower_tokens, avail)

    if channel is None:
        return None, stem, None

    skip = res_indices | ch_indices | suffix_indices
    prefix = '_'.join(t for i, t in enumerate(tokens) if i not in skip).strip('_-')
    if substance_tag:
        prefix = f'{prefix}_{substance_tag}' if prefix else substance_tag
    if var_label:
        res_str = f'{res_str} · {var_label}' if res_str else var_label
    return channel, prefix, res_str


def _fbm_textures(fbx_path: str) -> Dict[str, str]:
    """Channel -> path for an FBX's ``<stem>.fbm`` embedded-media sidecar — FBX's
    own extracted-texture folder. Exporters (Mixamo especially) drop
    diffuse/normal/specular there under names unrelated to the model stem
    (``Boss_diffuse.png`` next to ``Crouched Walking.fbx``), so the name-based PBR
    grouping that runs at scan time never associates them. The ``.fbm`` folder is
    authoritative for THIS fbx, so classify its images by channel keyword and
    return the first hit per channel."""
    if os.path.splitext(fbx_path)[1].lower() != '.fbx':
        return {}
    fbm = os.path.splitext(fbx_path)[0] + '.fbm'
    try:
        names = sorted(os.listdir(fbm))
    except OSError:
        return {}
    result: Dict[str, str] = {}
    for fname in names:
        stem, ext = os.path.splitext(fname)
        if ext.lower() not in _IMAGE_EXTS and ext.lower() not in _HDR_EXTS:
            continue
        channel, _prefix, _res = _detect_channel_prefix_res(stem)
        if channel and channel not in result:
            result[channel] = os.path.join(fbm, fname)
    return result


def _dir_textures(dirpath: str) -> Dict[str, str]:
    """Channel -> path for textures in a directory or its 'textures' subfolder."""
    result: Dict[str, str] = {}
    cands = []
    try:
        if os.path.isdir(dirpath):
            for name in sorted(os.listdir(dirpath)):
                p = os.path.join(dirpath, name)
                if os.path.isfile(p):
                    cands.append((name, p))
                elif os.path.isdir(p) and name.lower() in ('textures', 'texture', 'tex', 'maps'):
                    try:
                        for subname in sorted(os.listdir(p)):
                            subp = os.path.join(p, subname)
                            if os.path.isfile(subp):
                                cands.append((subname, subp))
                    except OSError:
                        pass
    except OSError:
        return {}
    for fname, fpath in cands:
        stem, ext = os.path.splitext(fname)
        if ext.lower() not in _IMAGE_EXTS and ext.lower() not in _HDR_EXTS:
            continue
        channel, _prefix, _res = _detect_channel_prefix_res(stem)
        if channel and channel not in result:
            result[channel] = fpath
    return result


_STEM_STRIP_RE = re.compile(r'^(\d+k|lod\d+)$', re.IGNORECASE)


def _stem_to_prefix(stem: str) -> str:
    tokens = re.split(r'[_\-\s]+', stem)
    kept = [t for t in tokens if not _STEM_STRIP_RE.match(t)]
    return '_'.join(kept).strip('_-')


def _format_rank(ext: str) -> int:
    ext = ext.lower()
    return _GEO_FORMAT_ORDER.index(ext) if ext in _GEO_FORMAT_ORDER else len(_GEO_FORMAT_ORDER)


def format_suffix(ext: str) -> str:
    return ' ({})'.format(ext.lstrip('.').upper())


def _format_naming(name: str, ext: str, primary, dirpath: str):
    """(entry name, thumb_file). *primary* is the folder's (rank, is_lod, fname)
    pick for this stem; a secondary format gets the ' (EXT)' suffix (unique grid
    label + favorites key) and shares the primary's rendered thumbnail."""
    if not primary or geo_ext_split(primary[2])[1] == ext:
        return name, None
    return name + format_suffix(ext), os.path.join(dirpath, primary[2])


def _extended_prefix_sets(canonical: str, *group_maps) -> Dict[str, Dict]:
    """Texture groups whose prefix EXTENDS '<canonical>_' — a multi-material
    model's per-slot sets (Poly Haven names slots '<model>_<part>', matching
    the FBX's shop_materialpath leaves, so the loader's KB3D-style
    mat_channels assignment keys straight onto them)."""
    key = canonical.lower() + '_'
    out: Dict[str, Dict] = {}
    for gm in group_maps:
        for pfx, cd in gm.items():
            if pfx.lower().startswith(key):
                out.setdefault(pfx, cd)
    return out


_MODEL_LOD_RE = re.compile(r'^(?P<base>.+)_LOD(?P<n>\d+)$', re.IGNORECASE)
_CACHE_LOD_RE = re.compile(
    r'_LOD\d+(?=(?:_(?:' + '|'.join(fs_utils.GEO_EXT_TOKENS) + r'))?$)', re.IGNORECASE)


def _model_lod_num(stem: str) -> Optional[int]:
    """LOD number from a model stem like 'Asset_LOD2' → 2, else None."""
    m = _MODEL_LOD_RE.match(stem)
    return int(m.group('n')) if m else None


def _lod_normal_canon(fname: str) -> Optional[str]:
    """Canonical asset prefix if *fname* is a per-LOD normal map (normal channel
    carrying a LOD token), else None. Such maps bind to a model LOD, not the
    shared material."""
    stem = os.path.splitext(fname)[0]
    toks = re.split(r'[_\-\s]+', stem.lower())
    if not any(_LOD_TOKEN_RE.fullmatch(t) for t in toks):
        return None
    ch, pfx, _ = _detect_channel_prefix_res(stem)
    return pfx if ch == 'normal' else None


def _lod_normal_for(canonical: str, lod_n: int, candidate_paths) -> Optional[str]:
    """Best-resolution per-LOD normal map for *canonical* at *lod_n*, drawn from
    *candidate_paths* (absolute paths already known to be per-LOD normals — may
    span this dir and a textures/ subdir)."""
    lod_tok = 'lod{}'.format(lod_n)
    best, best_res = None, -1
    for path in candidate_paths:
        stem = os.path.splitext(os.path.basename(path))[0]
        toks = re.split(r'[_\-\s]+', stem.lower())
        if lod_tok not in toks:
            continue
        _ch, pfx, res = _detect_channel_prefix_res(stem)
        if pfx != canonical:
            continue
        r = _parse_res(res) if res else 0
        if r > best_res:
            best, best_res = path, r
    return best


def _palette_thumb_path(file_path: str) -> str:
    """Return a cache path for a palette swatch PNG, or '' if cache root is unset."""
    from ..machine_config import thumbnail_root
    cache_root = thumbnail_root()
    if not cache_root:
        return ''
    key = hashlib.md5(file_path.encode('utf-8')).hexdigest()
    return os.path.join(cache_root, key + '_palette_grid.png')


def _cached_sidecar_thumb_path(file_path: str, suffix: str) -> str:
    from ..machine_config import thumbnail_root
    cache_root = thumbnail_root()
    if not cache_root:
        return ''
    key = hashlib.md5(file_path.encode('utf-8')).hexdigest()
    return os.path.join(cache_root, key + suffix)


def _ensure_cached_thumb(file_path: str, suffix: str, gen_fn) -> str:
    thumb_path = _cached_sidecar_thumb_path(file_path, suffix)
    if not thumb_path or fs_utils.skip_heavy_online_only(file_path):
        return ''
    try:
        needs_regen = (
            not os.path.isfile(thumb_path)
            or os.path.getmtime(file_path) > os.path.getmtime(thumb_path)
        )
    except OSError:
        needs_regen = True
    if needs_regen:
        if not gen_fn(file_path, thumb_path):
            return ''
    return thumb_path


def _font_thumb_path(file_path: str) -> str:
    """Return a cache path for a font specimen PNG, or '' if cache root is unset."""
    return _cached_sidecar_thumb_path(file_path, '_font_preview.png')


def _vector_thumb_path(file_path: str) -> str:
    """Return a cache path for a vector graphic preview PNG, or '' if cache root is unset."""
    return _cached_sidecar_thumb_path(file_path, '_vector_preview.png')


def _ies_thumb_path(file_path: str) -> str:
    """Return a cache path for an IES light profile preview PNG, or '' if cache root is unset."""
    return _cached_sidecar_thumb_path(file_path, '_ies_preview.png')


def _audio_thumb_path(file_path: str) -> str:
    """Return a cache path for an audio waveform preview PNG, or '' if cache root is unset."""
    return _cached_sidecar_thumb_path(file_path, '_audio_preview.png')


def _save_qimage_png(img, thumb_path: str) -> bool:
    parent_dir = os.path.dirname(thumb_path)
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)
    return bool(img.save(thumb_path, 'PNG'))


def _generate_vector_thumb(file_path: str, thumb_path: str, size: int = 256) -> bool:
    """Render an SVG preview (via QtSvg) or a clean Bezier graphic fallback for AI/EPS."""
    try:
        try:
            from PySide6.QtWidgets import QApplication
            from PySide6.QtGui import QImage, QPainter, QPainterPath, QColor, QPen, QFont
            from PySide6.QtCore import Qt, QRect, QRectF, QPointF
            _fmt = QImage.Format.Format_RGBA8888
            _aa = QPainter.RenderHint.Antialiasing
            _nopen = Qt.PenStyle.NoPen
            _nobrush = Qt.BrushStyle.NoBrush
            _align_c = Qt.AlignmentFlag.AlignCenter
        except ImportError:
            from PySide2.QtWidgets import QApplication
            from PySide2.QtGui import QImage, QPainter, QPainterPath, QColor, QPen, QFont
            from PySide2.QtCore import Qt, QRect, QRectF, QPointF
            _fmt = QImage.Format.Format_RGBA8888
            _aa = QPainter.Antialiasing
            _nopen = Qt.NoPen
            _nobrush = Qt.NoBrush
            _align_c = Qt.AlignCenter
    except Exception:
        return False
    if QApplication.instance() is None:
        return False

    ext = os.path.splitext(file_path)[1].lower()
    try:
        img = QImage(size, size, _fmt)
        # Mid-slate studio backdrop with subtle 16px checker ensures both light and dark SVGs pop
        img.fill(QColor('#282b34'))
        painter = QPainter(img)
        painter.setRenderHint(_aa, True)

        if ext == '.svg':
            tile = 16
            c_alt = QColor('#2f333e')
            painter.setPen(_nopen)
            painter.setBrush(c_alt)
            for gy in range(0, size, tile):
                for gx in range(0, size, tile):
                    if ((gx // tile) + (gy // tile)) % 2 == 0:
                        painter.drawRect(gx, gy, tile, tile)
            try:
                from PySide6.QtSvg import QSvgRenderer
            except ImportError:
                from PySide2.QtSvg import QSvgRenderer
            renderer = QSvgRenderer(file_path)
            if renderer.isValid():
                def_sz = renderer.defaultSize()
                pad = int(size * 0.12)
                avail = size - pad * 2
                w = max(1.0, float(def_sz.width())) if def_sz.isValid() and def_sz.width() > 0 else float(avail)
                h = max(1.0, float(def_sz.height())) if def_sz.isValid() and def_sz.height() > 0 else float(avail)
                scale = min(avail / w, avail / h)
                rw, rh = w * scale, h * scale
                target = QRectF((size - rw) * 0.5, (size - rh) * 0.5, rw, rh)
                renderer.render(painter, target)
                painter.end()
                return _save_qimage_png(img, thumb_path)

        # Clean Bezier glyph + extension label for AI / EPS / SVG fallback
        painter.setBrush(_nobrush)
        painter.setPen(QPen(QColor('#ea8200'), 3.0))
        path = QPainterPath(QPointF(size * 0.22, size * 0.62))
        path.cubicTo(
            QPointF(size * 0.34, size * 0.20),
            QPointF(size * 0.66, size * 0.20),
            QPointF(size * 0.78, size * 0.62),
        )
        painter.drawPath(path)
        painter.setPen(QPen(QColor('#8b93a6'), 1.5))
        painter.drawLine(QPointF(size * 0.24, size * 0.28), QPointF(size * 0.76, size * 0.28))
        painter.setBrush(QColor('#f2f4f8'))
        painter.setPen(_nopen)
        for px, py in ((0.22, 0.62), (0.50, 0.28), (0.78, 0.62)):
            painter.drawEllipse(QPointF(size * px, size * py), 5.0, 5.0)
        f = QFont()
        f.setPixelSize(int(size * 0.13))
        f.setBold(True)
        painter.setFont(f)
        painter.setPen(QColor('#d0d5e0'))
        painter.drawText(QRect(0, int(size * 0.68), size, int(size * 0.22)), _align_c, ext.lstrip('.').upper() or 'VEC')
        painter.end()
        return _save_qimage_png(img, thumb_path)
    except Exception:
        return False


def _parse_ies_profile(file_path: str):
    """Parse LM-63 .ies vertical angles (deg) and normalized first-plane candela values."""
    try:
        with open(file_path, 'r', encoding='utf-8', errors='replace') as fh:
            text = fh.read(128 * 1024)
    except OSError:
        return None
    lines = text.splitlines()
    tilt_idx = -1
    for i, ln in enumerate(lines):
        if ln.strip().upper().startswith('TILT='):
            tilt_idx = i
            break
    if tilt_idx < 0:
        return None
    tokens = []
    for ln in lines[tilt_idx + 1:]:
        parts = ln.replace(',', ' ').split()
        if parts:
            tokens.extend(parts)
    try:
        nums = [float(tok) for tok in tokens]
        if len(nums) < 13:
            return None
        n_vert = int(nums[3])
        n_horiz = int(nums[4])
        if n_vert <= 0 or n_horiz <= 0 or len(nums) < 13 + n_vert + n_horiz + n_vert:
            return None
        v_angles = nums[13:13 + n_vert]
        c_start = 13 + n_vert + n_horiz
        c_vals = nums[c_start:c_start + n_vert]
        peak = max(c_vals) if c_vals else 0.0
        if peak <= 0.0:
            return None
        norm = [max(0.0, v / peak) for v in c_vals]
        return v_angles, norm
    except Exception:
        return None


def _generate_ies_thumb(file_path: str, thumb_path: str, size: int = 256) -> bool:
    """Render an authentic dark-studio photometric light cone from an .ies profile."""
    import bisect, math
    try:
        try:
            from PySide6.QtWidgets import QApplication
            from PySide6.QtGui import QImage, QPainter, QColor, QFont
            from PySide6.QtCore import Qt, QRect, QPointF
            _fmt = QImage.Format.Format_RGBA8888
            _smooth = Qt.TransformationMode.SmoothTransformation
            _aa = QPainter.RenderHint.Antialiasing
            _nopen = Qt.PenStyle.NoPen
            _align_c = Qt.AlignmentFlag.AlignCenter
        except ImportError:
            from PySide2.QtWidgets import QApplication
            from PySide2.QtGui import QImage, QPainter, QColor, QFont
            from PySide2.QtCore import Qt, QRect, QPointF
            _fmt = QImage.Format.Format_RGBA8888
            _smooth = Qt.SmoothTransformation
            _aa = QPainter.Antialiasing
            _nopen = Qt.NoPen
            _align_c = Qt.AlignCenter
    except Exception:
        return False
    if QApplication.instance() is None:
        return False

    profile = _parse_ies_profile(file_path)
    try:
        if profile is not None:
            v_angles, norm = profile
            grid = 96
            small = QImage(grid, grid, _fmt)
            ex = grid * 0.5
            ey = grid * 0.12
            inv_span = 1.0 / (grid * 0.72)
            for py in range(grid):
                dy = py - ey
                for px in range(grid):
                    dx = px - ex
                    r2 = dx * dx + dy * dy
                    if dy < 0:
                        theta = 180.0 - math.degrees(math.atan2(abs(dx), -dy))
                    elif dy == 0 and dx == 0:
                        theta = 0.0
                    else:
                        theta = math.degrees(math.atan2(abs(dx), dy))
                    if theta <= v_angles[0]:
                        val = norm[0]
                    elif theta >= v_angles[-1]:
                        val = 0.0 if v_angles[-1] < 179.0 else norm[-1]
                    else:
                        idx = bisect.bisect_right(v_angles, theta)
                        a0, a1 = v_angles[idx - 1], v_angles[idx]
                        t = (theta - a0) / (a1 - a0) if a1 > a0 else 0.0
                        val = norm[idx - 1] * (1.0 - t) + norm[idx] * t
                    dist = math.sqrt(r2) * inv_span
                    atten = 1.0 / (1.0 + 3.2 * dist * dist)
                    glow = min(1.0, (val ** 0.65) * atten * 1.45)
                    r = min(255, int(18 + glow * 237))
                    g = min(255, int(20 + glow * 204))
                    b = min(255, int(26 + glow * 140))
                    small.setPixelColor(px, py, QColor(r, g, b, 255))
            img = small.scaled(size, size, Qt.AspectRatioMode.IgnoreAspectRatio if hasattr(Qt, 'AspectRatioMode') else Qt.IgnoreAspectRatio, _smooth)
            painter = QPainter(img)
            painter.setRenderHint(_aa, True)
            painter.setPen(_nopen)
            painter.setBrush(QColor('#fff4d8'))
            painter.drawEllipse(QPointF(size * 0.5, size * 0.12), 4.0, 4.0)
            painter.end()
            return _save_qimage_png(img, thumb_path)

        # Fallback photometric cone if malformed IES
        img = QImage(size, size, _fmt)
        img.fill(QColor('#14161c'))
        painter = QPainter(img)
        painter.setRenderHint(_aa, True)
        f = QFont()
        f.setPixelSize(int(size * 0.16))
        f.setBold(True)
        painter.setFont(f)
        painter.setPen(QColor('#ffe0a8'))
        painter.drawText(QRect(0, 0, size, size), _align_c, 'IES')
        painter.end()
        return _save_qimage_png(img, thumb_path)
    except Exception:
        return False


def _read_wav_peaks(file_path: str, num_bars: int = 40):
    """Fast strided peak extraction from PCM WAV using stdlib wave."""
    import wave, struct
    try:
        with wave.open(file_path, 'rb') as wf:
            n_frames = wf.getnframes()
            n_ch = wf.getnchannels()
            sw = wf.getsampwidth()
            if n_frames <= 0 or n_ch <= 0 or sw not in (1, 2, 3, 4):
                return None
            max_amp = float(128 if sw == 1 else (1 << (8 * sw - 1)))
            peaks = []
            step = max(1, n_frames // num_bars)
            sample_cap = 32  # read small window per bar for O(1) I/O on large files
            for i in range(num_bars):
                pos = min(n_frames - 1, i * step)
                wf.setpos(pos)
                frames = wf.readframes(min(sample_cap, n_frames - pos))
                if not frames:
                    peaks.append(0.08)
                    continue
                bar_max = 0
                stride = n_ch * sw
                if sw == 2:
                    cnt = len(frames) // 2
                    for val in struct.unpack(f'<{cnt}h', frames[:cnt * 2]):
                        a = abs(val)
                        if a > bar_max:
                            bar_max = a
                elif sw == 1:
                    for b in frames:
                        a = abs(b - 128)
                        if a > bar_max:
                            bar_max = a
                elif sw == 4:
                    cnt = len(frames) // 4
                    for val in struct.unpack(f'<{cnt}i', frames[:cnt * 4]):
                        a = abs(val)
                        if a > bar_max:
                            bar_max = a
                else:  # 24-bit PCM
                    for off in range(0, len(frames) - 2, stride):
                        b0, b1, b2 = frames[off], frames[off + 1], frames[off + 2]
                        val = b0 | (b1 << 8) | (b2 << 16)
                        if val & 0x800000:
                            val -= 0x1000000
                        a = abs(val)
                        if a > bar_max:
                            bar_max = a
                peaks.append(bar_max / max_amp)
            top = max(peaks) if peaks else 1.0
            if top > 0.0:
                peaks = [max(0.08, min(1.0, p / top)) for p in peaks]
            return peaks
    except Exception:
        return None


def _generate_audio_thumb(file_path: str, thumb_path: str, size: int = 256) -> bool:
    """Render an audio waveform preview PNG (real WAV peaks or clean stylized bars)."""
    import math
    try:
        try:
            from PySide6.QtWidgets import QApplication
            from PySide6.QtGui import QImage, QPainter, QColor, QFont
            from PySide6.QtCore import Qt, QRect, QRectF
            _fmt = QImage.Format.Format_RGBA8888
            _aa = QPainter.RenderHint.Antialiasing
            _nopen = Qt.PenStyle.NoPen
            _align_c = Qt.AlignmentFlag.AlignCenter
        except ImportError:
            from PySide2.QtWidgets import QApplication
            from PySide2.QtGui import QImage, QPainter, QColor, QFont
            from PySide2.QtCore import Qt, QRect, QRectF
            _fmt = QImage.Format.Format_RGBA8888
            _aa = QPainter.Antialiasing
            _nopen = Qt.NoPen
            _align_c = Qt.AlignCenter
    except Exception:
        return False
    if QApplication.instance() is None:
        return False

    ext = os.path.splitext(file_path)[1].lower()
    peaks = _read_wav_peaks(file_path, 36) if ext == '.wav' else None
    if not peaks:
        # Deterministic stylized envelope seeded by filename
        seed = sum(ord(ch) for ch in os.path.basename(file_path))
        peaks = [
            max(0.14, min(1.0, 0.25 + 0.65 * abs(math.sin((i + 1) * 0.42 + seed * 0.13)) * math.sin(math.pi * (i + 0.5) / 36)))
            for i in range(36)
        ]

    try:
        img = QImage(size, size, _fmt)
        img.fill(QColor('#1e2026'))
        painter = QPainter(img)
        painter.setRenderHint(_aa, True)
        painter.setPen(_nopen)

        n = len(peaks)
        pad_x = size * 0.10
        avail_w = size - pad_x * 2
        slot_w = avail_w / n
        bar_w = max(2.0, slot_w * 0.58)
        cy = size * 0.46
        max_half_h = size * 0.28

        for i, pk in enumerate(peaks):
            bh = max(4.0, pk * max_half_h * 2.0)
            bx = pad_x + i * slot_w + (slot_w - bar_w) * 0.5
            by = cy - bh * 0.5
            painter.setBrush(QColor('#ea8200' if i % 2 == 0 else '#f5a623'))
            painter.drawRoundedRect(QRectF(bx, by, bar_w, bh), bar_w * 0.5, bar_w * 0.5)

        f = QFont()
        f.setPixelSize(int(size * 0.10))
        f.setBold(True)
        painter.setFont(f)
        painter.setPen(QColor('#9ba3b4'))
        painter.drawText(QRect(0, int(size * 0.77), size, int(size * 0.16)), _align_c, ext.lstrip('.').upper() or 'AUDIO')
        painter.end()
        return _save_qimage_png(img, thumb_path)
    except Exception:
        return False


def _generate_opencl_thumb(file_path: str, thumb_path: str, size: int = 256) -> bool:
    """Render a dark code-card thumbnail for an OpenCL (.cl) kernel file."""
    try:
        try:
            from PySide6.QtGui import QImage, QPainter, QColor, QFont
            from PySide6.QtCore import Qt, QRect, QRectF
            _fmt = QImage.Format.Format_RGBA8888
            _aa = QPainter.RenderHint.Antialiasing
            _ta = QPainter.RenderHint.TextAntialiasing
            _nopen = Qt.PenStyle.NoPen
            _align_l = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
            _align_c = Qt.AlignmentFlag.AlignCenter
        except ImportError:
            from PySide2.QtGui import QImage, QPainter, QColor, QFont
            from PySide2.QtCore import Qt, QRect, QRectF
            _fmt = QImage.Format_RGBA8888
            _aa = QPainter.Antialiasing
            _ta = QPainter.TextAntialiasing
            _nopen = Qt.NoPen
            _align_l = Qt.AlignLeft | Qt.AlignVCenter
            _align_c = Qt.AlignCenter
    except Exception:
        return False

    try:
        with open(file_path, 'r', encoding='utf-8-sig', errors='replace') as fh:
            raw_lines = [ln.rstrip() for ln in fh.read(4096).splitlines()]
    except OSError:
        return False

    code_lines = [ln.strip() for ln in raw_lines if ln.strip()][:8]
    try:
        img = QImage(size, size, _fmt)
        img.fill(QColor('#14161c'))
        painter = QPainter(img)
        painter.setRenderHint(_aa, True)
        painter.setRenderHint(_ta, True)

        # Header pill
        pad = int(size * 0.08)
        badge_h = int(size * 0.13)
        painter.setPen(_nopen)
        painter.setBrush(QColor(100, 210, 255, 36))
        painter.drawRoundedRect(QRectF(pad, pad, size - pad * 2, badge_h), 6.0, 6.0)

        f_hdr = QFont()
        f_hdr.setPixelSize(max(11, int(size * 0.07)))
        f_hdr.setBold(True)
        painter.setFont(f_hdr)
        painter.setPen(QColor('#64d2ff'))
        painter.drawText(QRect(pad + 8, pad, size - pad * 2 - 16, badge_h), _align_l, 'OpenCL')
        painter.drawText(QRect(size - pad - 44, pad, 36, badge_h), _align_c, '.CL')

        # Code preview lines
        f_code = QFont('Consolas')
        f_code.setStyleHint(QFont.StyleHint.Monospace if hasattr(QFont, 'StyleHint') else QFont.Monospace)
        f_code.setPixelSize(max(9, int(size * 0.052)))
        painter.setFont(f_code)

        y = pad + badge_h + int(size * 0.06)
        line_h = int(size * 0.082)
        for ln in code_lines:
            if y + line_h > size - pad:
                break
            snippet = ln[:30] + ('…' if len(ln) > 30 else '')
            if ln.startswith('#bind') or ln.startswith('#runover'):
                painter.setPen(QColor('#7fd4ff'))
            elif '@KERNEL' in ln or 'kernel void' in ln:
                painter.setPen(QColor('#ffd27d'))
            else:
                painter.setPen(QColor('#c8d0dc'))
            painter.drawText(QRect(pad, y, size - pad * 2, line_h), _align_l, snippet)
            y += line_h

        painter.end()
        return _save_qimage_png(img, thumb_path)
    except Exception:
        return False


def _generate_font_thumb(file_path: str, thumb_path: str, size: int = 256) -> bool:
    """Render a high-contrast font specimen PNG ('Aa' + sample) using Qt's font loader."""
    try:
        try:
            from PySide6.QtWidgets import QApplication
            from PySide6.QtGui import QImage, QPainter, QColor, QFont, QFontDatabase
            from PySide6.QtCore import Qt, QRect
            _fmt = QImage.Format.Format_RGBA8888
            _aa = QPainter.RenderHint.Antialiasing
            _ta = QPainter.RenderHint.TextAntialiasing
            _align_c = Qt.AlignmentFlag.AlignCenter
        except ImportError:
            from PySide2.QtWidgets import QApplication
            from PySide2.QtGui import QImage, QPainter, QColor, QFont, QFontDatabase
            from PySide2.QtCore import Qt, QRect
            _fmt = QImage.Format_RGBA8888
            _aa = QPainter.Antialiasing
            _ta = QPainter.TextAntialiasing
            _align_c = Qt.AlignCenter
    except Exception:
        return False

    if QApplication.instance() is None:
        return False
    font_id = -1
    try:
        font_id = QFontDatabase.addApplicationFont(file_path)
        if font_id < 0:
            return False
        families = QFontDatabase.applicationFontFamilies(font_id)
        if not families:
            return False
        family = families[0]

        img = QImage(size, size, _fmt)
        img.fill(QColor('#1e2026'))
        painter = QPainter(img)
        painter.setRenderHint(_aa, True)
        painter.setRenderHint(_ta, True)

        # Primary "Aa" specimen
        f_main = QFont(family)
        f_main.setPixelSize(int(size * 0.42))
        painter.setFont(f_main)
        painter.setPen(QColor('#f2f4f8'))
        painter.drawText(QRect(12, int(size * 0.10), size - 24, int(size * 0.50)), _align_c, 'Aa')

        # Secondary specimen line
        f_sub = QFont(family)
        f_sub.setPixelSize(int(size * 0.11))
        painter.setFont(f_sub)
        painter.setPen(QColor('#b0b6c4'))
        painter.drawText(QRect(12, int(size * 0.62), size - 24, int(size * 0.18)), _align_c, 'BbCc 123')

        painter.end()
        parent_dir = os.path.dirname(thumb_path)
        if parent_dir:
            os.makedirs(parent_dir, exist_ok=True)
        return bool(img.save(thumb_path, 'PNG'))
    except Exception:
        return False
    finally:
        if font_id >= 0:
            try:
                QFontDatabase.removeApplicationFont(font_id)
            except Exception:
                pass


def is_vdb(path: str) -> bool:
    return os.path.splitext(path or '')[1].lower() == '.vdb'


_RIGGED_FBX_MARKERS_SKIN = (b'Deformer', b'Cluster')
_RIGGED_FBX_MARKERS_ANIM = (b'AnimationStack', b'AnimationCurveNode')
# ponytail: byte-cap heuristic, not a Definitions-block parse; every marker first appears in that block (measured max 24 KB, 2026-09-02) — 16 MB cost 15.9 GB per cold scan.
_RIGGED_FBX_SNIFF_CAP = 256 * 1024


def _fbx_rig_markers(path: str):
    """Sniffs *path* once for skin/deformer and animation-curve marker
    tokens — plain ASCII in BOTH binary and ASCII FBX (FBX's node/class
    names are length-prefixed ASCII strings even in binary mode, so no
    format-specific parsing is needed). Returns ``(has_skin, has_anim)``,
    or ``None`` if unreadable/online-only/not an .fbx. Call only when
    classifying an untrusted path (scan, external drop).

    Single shared reader for _classify_fbx_rig so scanning an .fbx opens/
    reads it once, not twice."""
    if os.path.splitext(path or '')[1].lower() != '.fbx':
        return None
    if fs_utils.skip_heavy_online_only(path):
        return None
    try:
        with open(path, 'rb') as f:
            chunk = f.read(_RIGGED_FBX_SNIFF_CAP)
    except OSError:
        return None
    return (any(m in chunk for m in _RIGGED_FBX_MARKERS_SKIN),
            any(m in chunk for m in _RIGGED_FBX_MARKERS_ANIM))


def _classify_fbx_rig(markers) -> Optional[str]:
    """Classifies an ``_fbx_rig_markers()`` result: 'anim' (skin + baked
    animation, routes through the KineFX chain), 'rig' (skin binding only,
    no animation — badge only, imports as a plain static mesh), or None
    (neither, or *markers* is None — including every unverifiable case:
    unreadable, online-only, non-.fbx). Shared by both scan-time metadata
    classification call sites (libraries/user.py's scan loop, external_drop)
    so they apply the same definition."""
    if not markers:
        return None
    has_skin, has_anim = markers
    if has_skin and has_anim:
        return 'anim'
    if has_skin:
        return 'rig'
    return None


@scan_cached
def _is_model_ext_file(dirpath: str, fname: str) -> bool:
    """_MODEL_EXTS membership check."""
    ext = geo_ext_split(fname)[1]
    if ext not in _MODEL_EXTS:
        return False
    if ext == '.blend':
        from soul_pipeline.blend import is_model
        return is_model(os.path.join(dirpath, fname))
    return True


def _classify_non_image(fname: str) -> Optional[str]:
    ext = geo_ext_split(fname)[1]
    if ext in _HDR_EXTS:    return 'hdri'
    if ext in _SBSAR_EXTS:  return 'sbsar'
    if ext in _MODEL_EXTS:  return 'model'
    if ext in _FONT_EXTS:   return 'font'
    if ext in _VECTOR_EXTS: return 'vector'
    if ext in _IES_EXTS:    return 'ies'
    if ext in _AUDIO_EXTS:  return 'audio'
    if ext in _OPENCL_EXTS: return 'opencl'
    if ext in _JSON_EXTS or ext in _HDA_EXTS: return 'node_tree'
    if ext in _PALETTE_EXTS or ext == '.txt': return 'palette'
    return None


def _exr_is_env(stem: str, folder: str = '') -> bool:
    """Explicit environment filenames or a deliberately named HDRI directory."""
    if any(t in _ENV_TOKENS for t in re.split(r'[_\-\s]+', stem.lower())):
        return True
    environment_folders = {'hdri', 'hdris', 'hdr', 'hdrs', 'environmentmaps', 'environmentmap',
                           'hdrmaps', 'hdrlibrary', 'hdrilibrary'}
    return any(re.sub(r'[_\-\s]', '', part.casefold()) in environment_folders
               for part in str(folder).replace('\\', '/').split('/'))


def _is_texture_map(fname: str, folder: str = '') -> bool:
    """True if a file should enter PBR grouping as a texture map: a standard image
    ext, or a non-environment .exr (render-pass / displacement / channel map)."""
    ext = os.path.splitext(fname)[1].lower()
    if ext in _IMAGE_EXTS:
        return True
    return ext == '.exr' and not _exr_is_env(os.path.splitext(fname)[0], folder)


def _preview_candidates(names):
    """(name, lowered) for image files only, order preserved. Built ONCE per
    directory: the preview finders run per asset, and re-deriving this over the
    whole listing was 70% of a big folder's scan time (2M splitext calls on a
    1k-asset folder, measured 2026-07-29)."""
    out = []
    for n in names:
        nl = n.lower()
        if os.path.splitext(nl)[1] in _PREVIEW_EXTS and not fs_utils.is_backup_file_name(n):
            out.append((n, nl))
    return out


def _name_has_prefix(name_lower: str, prefix_lower: str) -> bool:
    """True if *name_lower* starts with *prefix_lower* on a token boundary, so a
    short prefix ('wood') doesn't match a longer asset's file ('darkwood_...')."""
    if not prefix_lower or not name_lower.startswith(prefix_lower):
        return False
    return len(name_lower) == len(prefix_lower) or name_lower[len(prefix_lower)] in '_-. '


_UDIM_TOKEN_RE = re.compile(r'[._](?:<udim>|%\(udim\)d)$', re.IGNORECASE)
_UDIM_NUM_RE   = re.compile(r'(?P<sep>[._])(?P<n>\d{4})$')
_TRAIL_NUM_RE  = re.compile(r'(?P<sep>[._\-]?)(?P<num>\d+)$')


def _is_udim_tile(n: int) -> bool:
    """A UDIM tile number (1000 + (V-1)*10 + U) within a 10x10 grid — the bound is
    what separates tiles from a render sequence that happens to be 4 digits."""
    return 1001 <= n <= 1100


def _split_udim(stem: str) -> Tuple[str, Optional[str], Optional[int]]:
    """Strip a trailing UDIM token from a filename *stem* (no extension).

    Returns (clean_stem, template_stem | None, tile | None). The template replaces
    the tile/token with '<UDIM>'; an already-templated stem returns tile=None.
    End-anchored only, so 'panel_1024_basecolor' is untouched."""
    m = _UDIM_TOKEN_RE.search(stem)
    if m:
        sep = stem[m.start()]
        clean = stem[:m.start()]
        return clean, f"{clean}{sep}<UDIM>", None
    m = _UDIM_NUM_RE.search(stem)
    if m:
        n = int(m.group('n'))
        if _is_udim_tile(n):
            clean = stem[:m.start()]
            return clean, f"{clean}{m.group('sep')}<UDIM>", n
    return stem, None, None


def numbered_key(root: str, path: str):
    """Config key for a per-directory numbered-files override: *path* relative to
    *root* with '/' separators ('' at the root itself), or None when *path* is
    outside *root*. Case is preserved as it is on disk — normcasing here would
    write a lowercased key on Windows that no longer matches on a case-sensitive
    filesystem; matching is case-insensitive instead (see numbered_mode)."""
    if not root or not path:
        return None
    try:
        rel = os.path.relpath(os.path.normpath(path), os.path.normpath(root))
    except ValueError:
        return None
    if rel == os.curdir:
        return ''
    if rel.startswith(os.pardir) or os.path.isabs(rel):
        return None
    return rel.replace(os.sep, '/')


def _sequence_signature(fname: str):
    """Trailing integer run of a filename → (base, sep, ext, num, width, padded),
    or None. *padded* = zero-padded fixed width; unpadded families group by base
    alone (rollover-safe), padded families also key on width."""
    stem, ext = geo_ext_split(fname)
    m = _TRAIL_NUM_RE.search(stem)
    if not m:
        return None
    num_str = m.group('num')
    sep = m.group('sep')
    base = stem[:m.start('sep')] if sep else stem[:m.start('num')]
    padded = len(num_str) > 1 and num_str[0] == '0'
    return base, sep, ext, int(num_str), len(num_str), padded


def _collapse_numbered_families(dirpath: str, files: List[str], mode: str = 'auto',
                                allow_udim: bool = True, require_base: bool = False):
    """Collapse numbered image families into sequence (`$F`) / UDIM (`<UDIM>`)
    descriptors. Returns (families, remainder) — *remainder* keeps singletons and
    families that fail the variant-pair guard for the normal per-file loop.

    *mode* is the per-directory override (`UserLibraryProvider.numbered_mode`):
    'files' keeps every numbered file separate, 'frames' collapses every family
    to `$F`, 'auto' applies the frame-shape heuristic below.

    family dict: {kind, name, template_path, preview_path, members, channel,
                  frame_range | udim_tiles, pad}."""
    if mode == 'files':
        return [], list(files)
    grouped: Dict[tuple, list] = defaultdict(list)
    singles: List[str] = []
    for f in files:
        sig = _sequence_signature(f)
        if sig is None:
            singles.append(f)
            continue
        base, sep, ext, num, width, padded = sig
        grouped[(base, sep, ext)].append((num, f, width, padded))

    families: List[dict] = []
    remainder: List[str] = list(singles)
    for (base, sep, ext), members in grouped.items():
        if len(members) < 2:
            remainder.extend(m[1] for m in members)
            continue
        # Files with no base name (e.g. 1001.vdb, 2001.vdb) are numbered individual assets unless explicitly allowed
        if (require_base or mode == 'auto') and not base:
            remainder.extend(m[1] for m in members)
            continue
        members.sort(key=lambda m: (m[0], m[1]))
        nums = [m[0] for m in members]
        member_paths = [os.path.join(dirpath, m[1]) for m in members]
        distinct = sorted(set(nums))
        # All-digit filenames (e.g. 0001.exr) have no base — name after the folder.
        fam_name = base or os.path.basename(dirpath)

        # All numbers are unpadded 4-digit values in the UDIM tile grid. The ≥2
        # guard stops a lone in-range number (a 1024px res suffix) being a tile.
        all_4dig = (len(distinct) >= 2
                    and all(w == 4 and not p for _n, _f, w, p in members))
        all_tiles = all_4dig and all(_is_udim_tile(n) for n in distinct)
        # A real UDIM set is grid-shaped (gaps between rows: 1001,1002,1011,…); a
        # dense contiguous run is a render sequence that happens to start at 1001+
        # (Houdini's default start frame). Only the gapped, single-channel case is
        # treated as UDIM here — multi-channel UDIM is caught in _group_pbr_textures.
        contiguous = len(distinct) == distinct[-1] - distinct[0] + 1

        if allow_udim and all_tiles and not contiguous and mode != 'frames':
            template = os.path.join(dirpath, f"{base}{sep}<UDIM>{ext}")
            channel, _, _ = _detect_channel_prefix_res(base)
            families.append({
                'kind': 'udim', 'name': fam_name, 'template_path': template,
                'preview_path': member_paths[0], 'members': member_paths,
                'udim_tiles': nums, 'channel': channel,
            })
            continue

        # Pad width from the zero-padded members (min, so $F3 covers 001 AND 1000),
        # keeping a sequence that crosses the leading-zero boundary one family.
        zp_widths = [w for _n, _f, w, p in members if p]
        pad = min(zp_widths) if zp_widths else (4 if all_4dig else 0)

        # Frames are zero-padded ($F4) or a contiguous 4-digit run (any start frame); an unpadded 1-3 digit set is a variant PACK (Grunge_01..12, Layer-11..40) at ANY length.
        if mode == 'frames' or pad >= 3 or (all_4dig and contiguous):
            token = f"$F{pad}" if pad else "$F"
            template = os.path.join(dirpath, f"{base}{sep}{token}{ext}")
            channel, _, _ = _detect_channel_prefix_res(base)
            families.append({
                'kind': 'sequence', 'name': fam_name, 'template_path': template,
                'preview_path': member_paths[0], 'members': member_paths,
                'frame_range': [nums[0], nums[-1]], 'pad': pad,
                'channel': channel,
            })
            continue

        remainder.extend(m[1] for m in members)

    return families, remainder


def _merge_udim_extra(target: Dict[str, Dict], prefix: str, ex: Dict) -> None:
    g = target.setdefault(prefix, {'members': [], 'preview': None, 'tiles': []})
    g['members'].extend(ex.get('members', []))
    g['tiles'] = sorted(set(g['tiles']) | set(ex.get('tiles', [])))
    if not g.get('preview'):
        g['preview'] = ex.get('preview')


# Reader verdict "claimed, yields nothing": prunes descent, unlike [] which lets the generic grouper flood the subtree.
SUPPRESS_SUBTREE = ('__soulassetlib_suppress_subtree__',)


def is_component_builder_thumb(path: str) -> bool:
    """True for the Component Builder thumbnail a bake leaves in the asset folder
    (``<folder>/usd/<stem>/thumbnail.png``). ``_find_preview`` adopts those as the
    asset's preview; they are OUR artifact, not vendor art, so a thumbnail the
    user made is allowed to outrank one (``main_panel._resolve_entry_preview``)."""
    parts = os.path.normpath(path or '').replace('\\', '/').lower().split('/')
    return len(parts) >= 3 and parts[-1] == 'thumbnail.png' and parts[-3] == 'usd'


class UserLibraryProvider(LibraryProvider):
    """Scans a user-defined folder for textures, HDRIs, models, and PBR material sets."""

    supports_numbered_override = True
    DETECTION_VERSION = 12  # PBR asset type for PolyHaven & grouped texture sets.

    def __init__(self, name: str, root: str,
                 ignore_patterns: str = '', ignore_dir_patterns: str = '',
                 prefer_16bit: bool = False, numbered_files=None, skip_dirs=None,
                 default_numbered_mode='auto'):
        self._name = name
        self._root = root
        self._prefer_16bit = prefer_16bit
        self._ignore_raw = ignore_patterns or ''
        self._ignore_globs = _parse_ignore_patterns(self._ignore_raw) + _BUILTIN_IGNORE_GLOBS
        self._ignore_dir_raw   = ignore_dir_patterns or ''
        self._ignore_dir_globs = _parse_ignore_patterns(self._ignore_dir_raw)
        self.numbered_files = dict(numbered_files or {})
        self._numbered_lookup_source = None
        self._numbered_lookup = {}
        self.default_numbered_mode = (default_numbered_mode
                                      if default_numbered_mode in ('auto', 'files', 'frames')
                                      else 'auto')
        self.skip_dirs = norm_skip_dirs(skip_dirs)

    @property
    def name(self) -> str:
        return self._name

    @property
    def root(self) -> str:
        return self._root

    def numbered_override_mode(self, dirpath: str) -> str:
        """Per-directory override for numbered-file grouping: 'files', 'frames',
        or 'auto'. Nearest configured ancestor wins, so a mode set on a folder
        covers its whole subtree. Matching is case-insensitive — the stored key
        carries the on-disk case, which a Windows-written config may not."""
        if not self.numbered_files:
            return 'auto'   # the no-override case short-circuits before the per-call lookup build
        rel = numbered_key(self._root, dirpath)
        if rel is None:
            return 'auto'
        signature = tuple(self.numbered_files.items())
        if signature != self._numbered_lookup_source:
            self._numbered_lookup = {k.replace(os.sep, '/').strip('/').lower(): v for k, v in signature}
            self._numbered_lookup_source = signature
        lookup = self._numbered_lookup
        rel = rel.lower()
        while True:
            mode = lookup.get(rel)
            if mode in ('files', 'frames'):
                return mode
            if not rel:
                return 'auto'
            rel = rel.rpartition('/')[0]

    def numbered_mode(self, dirpath: str) -> str:
        override = self.numbered_override_mode(dirpath)
        return self.default_numbered_mode if override == 'auto' else override

    def _count_scan_error(self, _err):
        self._scan_errors += 1

    @staticmethod
    def _list_dir_split(path, abort=None):
        """One os.scandir → (subdir names, file names, symlinked-dir names)."""
        dirs, files, symdirs = [], [], set()
        with os.scandir(path) as it:
            for entry in it:
                if abort is not None and abort():
                    raise _ScanAborted()
                name = entry.name
                try:
                    is_dir = entry.is_dir()
                except OSError:
                    is_dir = False
                if is_dir:
                    if fs_utils.is_backup_dir_name(name):
                        continue
                    dirs.append(name)
                    try:
                        if entry.is_symlink():
                            symdirs.add(name)
                    except OSError:
                        pass
                else:
                    if fs_utils.is_backup_file_name(name):
                        continue
                    files.append(name)
        return dirs, files, symdirs

    def _scan_walk(self, top, listing_cache, abort=None):
        """os.walk(topdown) equivalent that serves a directory's listing from
        the subdir pre-scan's cache — every directory is listed once per scan
        instead of twice (pre-scan + own walk visit doubled NAS round-trips).
        Preserves the os.walk semantics scan() relies on: topdown DFS order,
        in-place dirnames pruning between yield and descent, onerror counting,
        no descent into symlinked dirs."""
        cached = listing_cache.pop(os.path.normcase(os.path.normpath(top)), None)
        if cached is not None:
            dirs, files, symdirs = cached
        else:
            try:
                dirs, files, symdirs = self._list_dir_split(top, abort=abort)
            except OSError as err:
                self._count_scan_error(err)
                return
        yield top, dirs, files
        for d in dirs:
            if d in symdirs:
                continue
            yield from self._scan_walk(os.path.join(top, d), listing_cache, abort=abort)

    def _collapse_frame_family_models(self, dirpath, other_files, ext_pred, ext_literal,
                                      product_code, primary_geo, preview_cands, entries,
                                      mode='auto'):
        """Collapse `ext_pred`-matching numbered files into `$F`-templated model
        entries (appended to *entries*) — shared contract for every frame-sequence
        format (VDB, Alembic). `_model_lod_num` excludes a file already claimed by
        `_LODN` LOD grouping, or e.g. `Chair_LOD0/1/2` double-emits as both a LOD
        group and a bogus 3-frame sequence. Returns (other_files, family_names)."""
        files = [f for f in other_files if ext_pred(f)
                and _model_lod_num(geo_ext_split(f)[0]) is None]
        family_names: set = set()
        if not files:
            return other_files, family_names
        families, singles = _collapse_numbered_families(dirpath, files, mode,
                                                       allow_udim=False,
                                                       require_base=True)
        other_files = [f for f in other_files if not ext_pred(f)] + singles
        for fam in families:
            family_names.add(fam['name'])
            fam_name, _ = _format_naming(fam['name'], ext_literal,
                                         primary_geo.get(_stem_to_prefix(fam['name'])), dirpath)
            entries.append(AssetEntry(
                name=fam_name,
                asset_type='model',
                folder_path=dirpath,
                preview_path=self._find_preview(
                    dirpath, fam['name'], names=preview_cands,
                    cache_stem=fs_utils.safe_stem(fam['template_path'])),
                metadata={
                    'tags':        'model',
                    'library':     self._name,
                    'productCode': product_code,
                    'file':        fam['template_path'],
                    'members':     fam['members'],
                    'is_sequence': True,
                    'frame_range': fam['frame_range'],
                    'pad':         fam['pad'],
                },
                library=self,
            ))
        return other_files, family_names

    @scan_scope
    def scan(self) -> List[AssetEntry]:
        entries = []
        self._detection_readers = set()
        self._scan_errors = 0                # unreadable dirs this scan — a degraded result must not be cached
        scan_root = self._get_scan_root()
        if not os.path.isdir(scan_root):
            return entries

        dirs_with_entries: set = set()
        visited_dirs: list = []
        # Subdir path → prefixes claimed by a model one level up (topdown walk: the parent registers before its subdir is visited).
        cross_claimed: Dict[str, set] = {}
        # Res subdirs folded into a parent material — hidden from the folder tree (the dir is an implementation detail of one asset, not a navigable collection)
        folded_res_dirs: set = set()

        ignore_globs = self._ignore_globs
        ignore_dir_globs = self._ignore_dir_globs
        skip_exact = set(self.skip_dirs)   # literal match first: a real folder named 'Rocks [Large]' is not a character class
        skip_globs = [d for d in self.skip_dirs if _is_glob(d)]

        # Subdir path → (dirs, files, symdirs) captured by the pre-scan below,
        # consumed by _scan_walk so each directory is listed exactly once.
        listing_cache: Dict[str, tuple] = {}

        # Injected by _ScanWorker so a superseded scan stops walking the NAS; normalised to a
        # callable so the per-item loops below can poll with a bare `if _abort():`. Polling per
        # ITEM, not just per directory, is what lets an abandoned walk (_run_abortable hands
        # scan() to a daemon thread it stops waiting on) terminate itself instead of running for
        # minutes after cancel.
        _abort = getattr(self, '_abort_scan', None) or (lambda: False)
        self._thumb_dir_memo = {}   # per-scan; a rescan must see dirs created since
        self._parent_preview_cands_memo = {}
        self._folder_preview_meta_memo = {}
        _last_progress = [time.monotonic()]

        def _pulse():
            """Throttled heartbeat, called per ITEM as well as per directory. One
            asset-heavy folder is minutes of work, so a counter that only ticks on
            entering a new directory reads as a hung scan. ~33ns per call against a
            loop that already spends ~13us per file on one stat."""
            now = time.monotonic()
            if now - _last_progress[0] < 0.15:
                return
            _last_progress[0] = now
            # Re-read the hook rather than closing over it: _ScanWorker clears
            # _progress_cb on every exit path so an ABANDONED thread (one
            # _run_abortable stopped waiting on) stops emitting onto a QThread Qt
            # may already have destroyed. A captured reference would defeat that,
            # and this now fires per item rather than per directory.
            cb = getattr(self, '_progress_cb', None)
            if cb is not None:
                cb(len(visited_dirs), len(entries))
        model_stems_by_dir = {}
        walk_roots = getattr(self, '_soul_scan_scopes', [scan_root])
        for dirpath, dirnames, filenames in itertools.chain.from_iterable(
                self._scan_walk(root, listing_cache, abort=_abort) for root in walk_roots):
            if _abort():
                # Raise, don't return: a partial list skips _normalize_entries_to_local_root
                # below, so a synced library's entries would reach the caller remote-rooted.
                raise _ScanAborted()
            _pulse()
            filenames = sorted(_resolve_icloud_sidecars(filenames))
            # Derived ONCE per directory. The preview finders below run per asset;
            # each used to re-scan this whole listing for image extensions, which
            # made a single big folder quadratic (2M splitext calls on 1k assets).
            # Sorted because they are first-match-wins - the order picks the result.
            preview_cands = _preview_candidates(filenames)
            rel = os.path.relpath(dirpath, scan_root)
            _rel_prefix = (rel.replace('\\', '/') + '/').lower() if rel != '.' else ''
            dirnames[:] = sorted(
                d for d in dirnames
                if d not in _SKIP and not d.startswith('.')
                and not fs_utils.is_backup_dir_name(d)
                and not _matches_any(d, ignore_globs)
                and not _matches_any(d, ignore_dir_globs)
                and not _skipped_rel(_rel_prefix + d.lower(), skip_exact, skip_globs)
            )
            visited_dirs.append(dirpath)
            product_code = rel.replace('\\', '/') if rel != '.' else '/'

            # Inside a usd/ cache folder, only surface the main .usd files.
            _in_usd_cache = 'usd' in rel.replace('\\', '/').split('/')

            if os.path.isdir(os.path.join(dirpath, '.soulassetlib', 'polyhaven')):
                from .readers.polyhaven import read_flat
                flat_entries, flat_claimed = read_flat(dirpath, self, scan_root=scan_root)
                entries.extend(flat_entries)
                if flat_entries:
                    dirs_with_entries.add(dirpath)
                if flat_claimed:
                    filenames = [f for f in filenames if os.path.normcase(os.path.normpath(os.path.join(dirpath, f))) not in flat_claimed]

            # Files visible after the same ignore/skip rules the generic loop applies —
            # so GSG detection below honours the user's configured ignore patterns.
            visible_files = [
                f for f in filenames
                if f not in _SKIP and not f.startswith('.')
                and not fs_utils.is_backup_file_name(f)
                and not fs_utils.is_usd_layer_file(f)
                and not _matches_any(f, ignore_globs)
            ]
            if not _in_usd_cache:
                # the FILTERED listing, never a re-list: ignore rules + the single-listing NAS contract
                stems = {
                    fs_utils.safe_stem(f, strip_lod=True)
                    for f in visible_files
                    if _is_model_ext_file(dirpath, f)}
                if stems:
                    model_stems_by_dir[dirpath.replace('\\', '/')] = stems

            # A vendor asset (GSG/Quixel) may have been copied out of its managed
            # repo into a user library. Detect it and emit a user-shaped entry that
            # still imports with correct shader values / textures. GenericLibraryProvider
            # overrides this hook with the deletable-reader chain.
            foreign = self._detect_foreign_assets(
                dirpath, visible_files, product_code, scan_root,
                dirnames=dirnames)
            # == not `is`: a dev reload can leave readers holding a stale (equal) sentinel tuple.
            if foreign == SUPPRESS_SUBTREE:
                dirnames[:] = []
                continue
            if foreign:
                entries.extend(foreign)
                dirs_with_entries.add(dirpath)
                dirnames[:] = []
                continue

            image_files: List[str] = []
            other_files: List[str] = []
            for fname in visible_files:
                if _abort():
                    raise _ScanAborted()
                _pulse()
                ext = os.path.splitext(fname)[1].lower()
                if _in_usd_cache:
                    # '_material.usd' is a standalone material bake, not a model (KNOWN_ISSUES)
                    if ext == '.usd' and not fname.endswith(_MATERIAL_CACHE_SUFFIX):
                        tag_stem = _renderer_cache_stem(fname, dirpath)
                        base = tag_stem or os.path.splitext(fname)[0]
                        parts = dirpath.replace('\\', '/').split('/')
                        owner = '/'.join(
                            parts[:len(parts) - 1 - parts[::-1].index('usd')])
                        # per-LOD caches of a non-FBX source read '<stem>_LODn_<ext>' (fs_utils.safe_stem)
                        src_stem = _CACHE_LOD_RE.sub('', base)
                        # source present → the cache is derived data, not an asset
                        if src_stem in model_stems_by_dir.get(owner, ()):
                            continue
                        # orphan per-renderer caches: one card, untagged wins
                        if tag_stem:
                            if base + '.usd' in filenames:
                                continue
                            siblings = [
                                f for f in filenames
                                if _renderer_cache_stem(f, dirpath) == base]
                            if fname != min(siblings):
                                continue
                        other_files.append(fname)
                    continue
                # A non-environment .exr is a texture/render-pass map; only a
                # environment .exr (filename or designated folder) becomes an HDRI dome.
                if _is_texture_map(fname, dirpath):
                    image_files.append(fname)
                elif ext in _HDR_EXTS or _is_model_ext_file(dirpath, fname):
                    other_files.append(fname)
                elif ext in _HDA_EXTS or ext in _SBSAR_EXTS or ext in _FONT_EXTS or ext in _VECTOR_EXTS or ext in _IES_EXTS or ext in _AUDIO_EXTS or ext in _OPENCL_EXTS:
                    other_files.append(fname)
                elif ext in _JSON_EXTS:
                    _jp = os.path.join(dirpath, fname)
                    if fs_utils.skip_heavy_online_only(_jp) or _is_node_tree_json(_jp):
                        other_files.append(fname)
                elif ext in _PALETTE_EXTS:
                    other_files.append(fname)
                elif ext == '.txt' and _PALETTE_TXT_RE.search(os.path.splitext(fname)[0]):
                    other_files.append(fname)

            # Model LOD grouping: '<asset>_LODn.<ext>' files collapse into one
            # model entry carrying a `lods` list; a non-suffixed base stays separate.
            model_files = [f for f in other_files
                           if geo_ext_split(f)[1] in _MODEL_EXTS]
            lod_items: Dict[tuple, list] = defaultdict(list)
            primary_geo: Dict[str, tuple] = {}
            for _mf in model_files:
                _ms, _me = geo_ext_split(_mf)
                _mc = _stem_to_prefix(_ms)
                _n = _model_lod_num(_ms)
                if _n is not None:
                    lod_items[(_mc, _me)].append((_n, _mf))
                _pick = (_format_rank(_me), _n is not None, _mf)
                primary_geo[_mc] = min(primary_geo.get(_mc, _pick), _pick)
            lod_canon = {_c for _c, _ in lod_items}

            # Per-LOD normal maps bind to a model LOD, not the shared material —
            # hold them out of grouping (this dir AND a textures/ subdir) so the
            # base (non-LOD) normal stays the material default.
            lod_normal_paths: List[str] = []
            tl_lod_normals = {f for f in image_files
                              if lod_canon and _lod_normal_canon(f) in lod_canon}
            lod_normal_paths.extend(os.path.join(dirpath, f) for f in tl_lod_normals)
            material_images = [f for f in image_files if f not in tl_lod_normals]

            # Group images into PBR material sets where possible
            mat_groups, ungrouped, group_extra = self._group_pbr_textures(dirpath, material_images)
            subdir_extra: Dict[str, Dict] = {}

            # Prefixes a model already claims — its standalone material is redundant
            # (the model carries it; the Material Only toggle re-exposes it).
            claimed_by_models = {_c for _c, _ext in lod_items if _ext != '.blend'}
            if model_files and not os.path.isdir(os.path.join(dirpath, '.soulassetlib')):
                for _mf in model_files:
                    _mf_stem, _mf_ext = geo_ext_split(_mf)
                    if _mf_ext == '.blend':
                        continue  # Keep the material card alongside its Blender model.
                    if _model_lod_num(_mf_stem) is None:
                        claimed_by_models.add(_stem_to_prefix(_mf_stem))

            # Pre-build texture groups from immediate subdirectories so model
            # entries can be linked to textures stored one level down (e.g. textures/).
            # Uses dirnames (already filtered by os.walk ignore rules) for consistency.
            subdir_groups: Dict[str, Dict] = {}
            subdir_group_dirs: Dict[str, str] = {}
            folded_prefixes: set = set()
            for _sdn in dirnames:
                if _abort():
                    raise _ScanAborted()
                _pulse()
                _res_label = _res_dir_label(_sdn)
                # Only pre-scan child dirs if models here could claim their textures,
                # or if the child is a resolution folder (1K/2K/4K) to fold into parent.
                if not model_files and _res_label is None:
                    continue
                _sd = os.path.join(dirpath, _sdn)
                try:
                    _sd_split = self._list_dir_split(_sd, abort=_abort)
                except OSError:                      # broken junction / permissions — skip, don't abort the scan
                    self._scan_errors += 1
                    continue
                listing_cache[os.path.normcase(os.path.normpath(_sd))] = _sd_split
                _sd_files = _sd_split[0] + _sd_split[1]
                _si = sorted(
                    f for f in _sd_files
                    if _is_texture_map(f, _sd)
                    and not f.startswith('.')
                    and not fs_utils.is_backup_file_name(f)
                    and not _matches_any(f, ignore_globs)
                )
                if not _si:
                    continue
                _sd_lod_normals = {f for f in _si
                                   if lod_canon and _lod_normal_canon(f) in lod_canon}
                lod_normal_paths.extend(os.path.join(_sd, f) for f in _sd_lod_normals)
                _sg, _, _sg_extra = self._group_pbr_textures(
                    _sd, [f for f in _si if f not in _sd_lod_normals])
                if _res_label is not None:
                    # Res folder (Asset/1K, Asset/4K): fold into the PARENT's mat_groups so ONE multi-res entry emits — file res tokens outrank the folder label; setdefault keeps existing labels authoritative
                    if _sg:
                        for _pfx, _cd in _sg.items():
                            for _ch, _res_map in _cd.items():
                                _dst = mat_groups.setdefault(_pfx, {}).setdefault(_ch, {})
                                for _file_res, _path in _res_map.items():
                                    _label = _file_res if _file_res != 'Auto' else _res_label
                                    _dst.setdefault(_label, _path)
                        for _pfx, _ex in _sg_extra.items():
                            _merge_udim_extra(group_extra, _pfx, _ex)
                        cross_claimed.setdefault(
                            os.path.normcase(os.path.normpath(_sd)), set()).update(_sg.keys())
                        folded_prefixes.update(_sg.keys())
                        folded_res_dirs.add(os.path.normcase(os.path.normpath(_sd)))
                    continue  # res dirs never act as a generic textures/ subdir
                for _pfx, _cd in _sg.items():
                    if _pfx not in subdir_groups:
                        subdir_groups[_pfx] = _cd
                        subdir_group_dirs[_pfx] = _sd
                        if _pfx in _sg_extra:
                            subdir_extra[_pfx] = _sg_extra[_pfx]

            # Resolve each LOD group into [{lod, fbx, normal}, ...] — per-LOD normal
            # drawn from this dir or a textures/ subdir.
            lods_by_canon: Dict[tuple, list] = {}
            for (_canon, _ext), _items in lod_items.items():
                _lods = [
                    {'lod': _n, 'fbx': os.path.join(dirpath, _mf),
                     'normal': _lod_normal_for(_canon, _n, lod_normal_paths)}
                    for _n, _mf in sorted(_items)
                ]
                _lods.sort(key=lambda d: d['lod'])
                lods_by_canon[(_canon, _ext)] = _lods

            # Filter ungrouped images: drop vendor preview files and any unsuffixed
            # image whose stem exactly matches a group prefix (used as preview only).
            group_prefixes = set(mat_groups.keys())
            filtered_ungrouped = []
            for fname in ungrouped:
                if _VENDOR_PREVIEW_RE.match(fname):
                    continue
                stem = os.path.splitext(fname)[0]
                if stem in group_prefixes:
                    continue
                if folded_prefixes:
                    _ext = os.path.splitext(fname)[1]
                    _clean_stem, _u_tmpl, _u_tile = _split_udim(stem)
                    _ch, _pfx, _res = _detect_channel_prefix_res(_clean_stem)
                    if _ch and _pfx in folded_prefixes:
                        # a loose parent channel joins its folded multi-res entry instead of emitting a duplicate texture
                        _store = os.path.join(dirpath, (_u_tmpl + _ext) if _u_tmpl else fname)
                        mat_groups[_pfx].setdefault(_ch, {}).setdefault(_res or 'Auto', _store)
                        if _u_tile is not None:
                            _merge_udim_extra(group_extra, _pfx, {
                                'members': [os.path.join(dirpath, fname)],
                                'preview': os.path.join(dirpath, fname),
                                'tiles': [_u_tile]})
                        continue
                filtered_ungrouped.append(fname)
            ungrouped = filtered_ungrouped

            entries_before = len(entries)

            _parent_claims = cross_claimed.get(os.path.normcase(os.path.normpath(dirpath)), set())
            for prefix, channel_data in mat_groups.items():
                if _abort():
                    raise _ScanAborted()
                _pulse()
                if prefix in claimed_by_models or prefix in _parent_claims:
                    continue  # a model in this folder (or one level up) carries it (see Material Only)
                all_res: set = set()
                for res_map in channel_data.values():
                    all_res.update(res_map.keys())
                resolutions = sorted(all_res, key=_parse_res, reverse=True) if all_res else ['Auto']

                mat_meta = {
                    'tags':        'pbr',
                    'library':      self._name,
                    'productCode':  product_code,
                    'channels':     channel_data,
                    'resolutions': resolutions,
                }
                _ex = group_extra.get(prefix)
                if _ex:
                    mat_meta['is_udim'] = True
                    mat_meta['udim_tiles'] = _ex['tiles']
                    mat_meta['members'] = _ex['members']
                entries.append(AssetEntry(
                    name=prefix or os.path.basename(dirpath),
                    asset_type='pbr',
                    folder_path=dirpath,
                    preview_path=(_ex.get('preview') if _ex else None)
                                 or self._find_group_preview(dirpath, prefix, channel_data, names=preview_cands),
                    metadata=mat_meta,
                    library=self,
                ))

            # One model entry per LOD group (its '_LODn' members are skipped in the
            # per-file loop below; the non-suffixed base stays its own entry there).
            for (_canon, _ext), _lods in lods_by_canon.items():
                if _abort():
                    raise _ScanAborted()
                _pulse()
                _lod_name, _thumb_file = _format_naming(
                    _canon or os.path.basename(dirpath), _ext, primary_geo.get(_canon), dirpath)
                channel_data = mat_groups.get(_canon) or subdir_groups.get(_canon)
                if channel_data and _canon not in mat_groups and _canon in subdir_group_dirs:
                    cross_claimed.setdefault(
                        os.path.normcase(os.path.normpath(subdir_group_dirs[_canon])), set()).add(_canon)
                meta = {
                    'tags':        'model',
                    'library':      self._name,
                    'productCode':  product_code,
                    'file':         _lods[0]['fbx'],
                    'lods':         _lods,
                }
                if _thumb_file:
                    meta['thumb_file'] = _thumb_file
                if not channel_data:
                    _msets = _extended_prefix_sets(_canon, mat_groups, subdir_groups)
                    if _msets:
                        meta['mat_channels'] = _msets
                        meta['resolutions'] = sorted(
                            {r for cd in _msets.values() for rm in cd.values() for r in rm},
                            key=_parse_res, reverse=True) or ['Auto']
                if channel_data:
                    all_res = set()
                    for res_map in channel_data.values():
                        all_res.update(res_map.keys())
                    meta['channels'] = channel_data
                    meta['resolutions'] = sorted(all_res, key=_parse_res, reverse=True) or ['Auto']
                    _mex = group_extra.get(_canon) or subdir_extra.get(_canon)
                    if _mex:
                        meta['is_udim'] = True
                        meta['udim_tiles'] = _mex['tiles']
                        meta['members'] = _mex['members']
                entries.append(AssetEntry(
                    name=_lod_name,
                    asset_type='model',
                    folder_path=dirpath,
                    preview_path=self._find_group_preview(
                        dirpath, _canon, channel_data or {}, names=preview_cands,
                        cache_stem=fs_utils.safe_stem(_lods[0]['fbx'], strip_lod=True)),
                    metadata=meta,
                    library=self,
                ))

            # Collapse numbered families (frame sequences, single-channel UDIM) into
            # one templated entry; non-collapsing families fall back to per-file.
            families, ungrouped = _collapse_numbered_families(
                dirpath, ungrouped, self.numbered_mode(dirpath))
            for fam in families:
                fam_meta = {
                    'tags':         'texture',
                    'library':      self._name,
                    'productCode':  product_code,
                    'file':         fam['template_path'],
                    'members':      fam['members'],
                }
                if fam.get('channel') is not None:
                    fam_meta['channel'] = fam['channel']
                if fam['kind'] == 'udim':
                    fam_meta['is_udim'] = True
                    fam_meta['udim_tiles'] = fam['udim_tiles']
                else:
                    fam_meta['is_sequence'] = True
                    fam_meta['frame_range'] = fam['frame_range']
                    fam_meta['pad'] = fam['pad']
                entries.append(AssetEntry(
                    name=fam['name'],
                    asset_type='texture',
                    folder_path=dirpath,
                    preview_path=fam['preview_path'],
                    metadata=fam_meta,
                    library=self,
                ))

            for fname in ungrouped:
                if _abort():
                    raise _ScanAborted()
                _pulse()
                stem = os.path.splitext(fname)[0]
                full_path = os.path.join(dirpath, fname)
                img_meta = {
                    'tags':         'texture',
                    'library':      self._name,
                    'productCode':  product_code,
                    'file':         full_path,
                }
                ch_hint, _, _ = _detect_channel_prefix_res(stem)
                if ch_hint is not None:
                    img_meta['channel'] = ch_hint
                entries.append(AssetEntry(
                    name=stem,
                    asset_type='texture',
                    folder_path=dirpath,
                    preview_path=self._find_preview(dirpath, stem, own_path=full_path, names=preview_cands),
                    metadata=img_meta,
                    library=self,
                ))

            # Alembic $F4-style multi-file sequences, distinct from a single .abc's own internal time samples.
            numbered_mode = self.numbered_mode(dirpath)
            other_files, abc_family_names = self._collapse_frame_family_models(
                dirpath, other_files, lambda f: os.path.splitext(f)[1].lower() == '.abc',
                '.abc', product_code, primary_geo, preview_cands, entries,
                mode=numbered_mode)
            other_files, vdb_family_names = self._collapse_frame_family_models(
                dirpath, other_files, is_vdb,
                '.vdb', product_code, primary_geo, preview_cands, entries,
                mode=numbered_mode)
            # Native Houdini geometry-cache sequences (sim_0001.bgeo(.sc), ...) —
            # same $F-family collapse as abc/vdb (audit, 2026-08-27: previously
            # every frame scanned as its own separate asset).
            other_files, bgeo_family_names = self._collapse_frame_family_models(
                dirpath, other_files, lambda f: geo_ext_split(f)[1] == '.bgeo',
                '.bgeo', product_code, primary_geo, preview_cands, entries,
                mode=numbered_mode)
            other_files, bgeosc_family_names = self._collapse_frame_family_models(
                dirpath, other_files, lambda f: geo_ext_split(f)[1] == '.bgeo.sc',
                '.bgeo.sc', product_code, primary_geo, preview_cands, entries,
                mode=numbered_mode)

            # Group HDRI files sharing the same canonical base name (different
            # resolutions/formats, e.g. studio1_4k.hdr + studio1_8k.exr) into one card.
            hdri_buckets: Dict[str, list] = defaultdict(list)
            non_hdri_other: List[str] = []
            for fname in other_files:
                if _classify_non_image(fname) == 'hdri':
                    base, res_tok, ver_label = _hdri_base_and_version(fname)
                    hdri_buckets[base.casefold()].append((fname, base, res_tok, ver_label))
                else:
                    non_hdri_other.append(fname)

            for _bkey, group in hdri_buckets.items():
                if _abort():
                    raise _ScanAborted()
                _pulse()
                if len(group) == 1:
                    fname, _base, res_tok, ver_label = group[0]
                    stem = geo_ext_split(fname)[0]
                    full_path = os.path.join(dirpath, fname)
                    preview = self._find_preview(dirpath, stem, own_path=full_path, names=preview_cands)
                    entries.append(AssetEntry(
                        name=stem,
                        asset_type='hdri',
                        folder_path=dirpath,
                        preview_path=preview,
                        metadata={
                            'tags':         'hdri',
                            'library':      self._name,
                            'productCode':  product_code,
                            'file':         full_path,
                        },
                        library=self,
                    ))
                    continue

                versions = []
                for fname, base, res_tok, ver_label in group:
                    stem = geo_ext_split(fname)[0]
                    full_path = os.path.join(dirpath, fname)
                    fmt = os.path.splitext(fname)[1].lstrip('.').upper()
                    ver_prev = self._find_preview(dirpath, stem, own_path=full_path, names=preview_cands)
                    versions.append({
                        'label': ver_label,
                        'resolution': res_tok or ver_label,
                        'format': fmt,
                        'file': full_path,
                        'preview': ver_prev,
                        'base': base,
                    })
                versions.sort(
                    key=lambda v: (_parse_res(v['resolution']), v['format'] == 'EXR', v['label']),
                    reverse=True,
                )
                first = versions[0]
                canon_name = first['base']
                best_prev = self._find_preview(dirpath, canon_name, own_path=first['file'], names=preview_cands)
                if not best_prev or best_prev == first['file']:
                    best_prev = next((v['preview'] for v in versions if v['preview'] and v['preview'] != v['file']), first['preview'])
                labels = [v['label'] for v in versions]
                all_paths = [v['file'] for v in versions]
                entries.append(AssetEntry(
                    name=canon_name,
                    asset_type='hdri',
                    folder_path=dirpath,
                    preview_path=best_prev,
                    metadata={
                        'tags':                'hdri',
                        'library':             self._name,
                        'productCode':         product_code,
                        'file':                first['file'],
                        'resolutions':         labels,
                        'selected_resolution': labels[0],
                        'hdri_versions':       [
                            {k: v[k] for k in ('label', 'resolution', 'format', 'file', 'preview')}
                            for v in versions
                        ],
                        'members':             all_paths,
                    },
                    library=self,
                ))

            for fname in non_hdri_other:
                if _abort():
                    raise _ScanAborted()
                _pulse()
                asset_type = _classify_non_image(fname)
                if asset_type is None:
                    continue
                stem = geo_ext_split(fname)[0]
                if _in_usd_cache:
                    # untagged stem so a tagged-only cache merges like the legacy file
                    stem = _renderer_cache_stem(fname, dirpath) or stem
                full_path = os.path.join(dirpath, fname)
                meta = {
                    'tags':         asset_type,
                    'library':      self._name,
                    'productCode':  product_code,
                    'file':         full_path,
                }
                if asset_type == 'node_tree':
                    if geo_ext_split(fname)[1] in _HDA_EXTS:
                        meta['hda_library'] = True
                    elif not fs_utils.skip_heavy_online_only(full_path):
                        meta['node_tree_meta'] = _node_tree_meta(full_path)
                        if meta['node_tree_meta'].get('is_material_preset'):
                            continue
                if asset_type in ('font', 'vector', 'ies', 'audio', 'opencl'):
                    _thumb_makers = {
                        'font':   ('_font_preview.png',   _generate_font_thumb),
                        'vector': ('_vector_preview.png', _generate_vector_thumb),
                        'ies':    ('_ies_preview.png',    _generate_ies_thumb),
                        'audio':  ('_audio_preview.png',  _generate_audio_thumb),
                        'opencl': ('_opencl_preview.png', _generate_opencl_thumb),
                    }
                    _suf, _gen = _thumb_makers[asset_type]
                    thumb_path = _ensure_cached_thumb(full_path, _suf, _gen)
                    entries.append(AssetEntry(
                        name=stem,
                        asset_type=asset_type,
                        folder_path=dirpath,
                        preview_path=thumb_path or None,
                        metadata=meta,
                        library=self,
                    ))
                    continue
                if asset_type == 'palette':
                    colors = []
                    if not fs_utils.skip_heavy_online_only(full_path):
                        try:
                            from .. import ase_parser as _ase
                            colors = _ase.load_palette_file(full_path)
                        except Exception:
                            pass
                    meta['palette_count'] = len(colors)
                    thumb_path = _palette_thumb_path(full_path)
                    if thumb_path and colors:
                        needs_regen = (
                            not os.path.isfile(thumb_path)
                            or os.path.getmtime(full_path) > os.path.getmtime(thumb_path)
                        )
                        if needs_regen:
                            try:
                                _ase.generate_palette_thumb([h for _, h in colors], thumb_path)
                            except Exception:
                                thumb_path = ''
                    else:
                        thumb_path = ''
                    entries.append(AssetEntry(
                        name=stem,
                        asset_type='palette',
                        folder_path=dirpath,
                        preview_path=thumb_path or None,
                        metadata=meta,
                        library=self,
                    ))
                    continue
                entry_name = stem
                if asset_type == 'model' and is_vdb(fname) and stem in vdb_family_names:
                    entry_name = f'{stem} (base)'   # a static smoke.vdb beside smoke_$F4.vdb — same suffix rule as an LOD base
                if (asset_type == 'model' and os.path.splitext(fname)[1].lower() == '.abc'
                        and stem in abc_family_names):
                    entry_name = f'{stem} (base)'   # a static anim.abc beside anim_$F4.abc
                if (asset_type == 'model' and geo_ext_split(fname)[1] in ('.bgeo', '.bgeo.sc')
                        and stem in (bgeo_family_names | bgeosc_family_names)):
                    entry_name = f'{stem} (base)'   # a static sim.bgeo(.sc) beside sim_$F4.bgeo(.sc)
                if asset_type == 'model':
                    if _model_lod_num(stem) is not None:
                        continue  # LOD member — emitted as a grouped model entry above
                    canonical = _stem_to_prefix(stem)
                    _ext = geo_ext_split(fname)[1]
                    if _ext == '.fbx':
                        _rig_kind = _classify_fbx_rig(_fbx_rig_markers(full_path))
                        if _rig_kind == 'anim':
                            meta['rigged'] = True
                        elif _rig_kind == 'rig':
                            meta['rig_only'] = True
                    if (canonical, _ext) in lod_items:
                        # An LOD group shares this name in the folder — suffix keeps the grid label and the (library, folder, name) favorites key unique.
                        entry_name = f'{stem} (base)'
                    entry_name, _thumb_file = _format_naming(
                        entry_name, _ext, primary_geo.get(canonical), dirpath)
                    if _thumb_file:
                        meta['thumb_file'] = _thumb_file
                    channel_data = mat_groups.get(canonical) or subdir_groups.get(canonical)
                    if _ext != '.blend' and not (Path(dirpath) / '.soulassetlib').is_dir() and channel_data and canonical not in mat_groups and canonical in subdir_group_dirs:
                        cross_claimed.setdefault(
                            os.path.normcase(os.path.normpath(subdir_group_dirs[canonical])), set()).add(canonical)
                    if channel_data:
                        all_res: set = set()
                        for res_map in channel_data.values():
                            all_res.update(res_map.keys())
                        meta['channels'] = channel_data
                        meta['resolutions'] = sorted(all_res, key=_parse_res, reverse=True) or ['Auto']
                    else:
                        # No exact-prefix set: '<model>_<part>' sets mean a multi-material model (Poly Haven).
                        mat_sets = _extended_prefix_sets(canonical, mat_groups, subdir_groups)
                        if mat_sets:
                            meta['mat_channels'] = mat_sets
                            all_res = {r for cd in mat_sets.values()
                                       for rm in cd.values() for r in rm}
                            meta['resolutions'] = sorted(all_res, key=_parse_res, reverse=True) or ['Auto']
                if asset_type == 'model' and geo_ext_split(fname)[1] == '.blend':
                    entry_name = stem + ' (.blend)'
                    meta['source_format'] = 'blend'
                elif asset_type == 'model' and geo_ext_split(fname)[1] == '.fbx':
                    from soul_pipeline.blend import published_source
                    if published_source(full_path):
                        entry_name = stem + ' (.fbx)'
                        meta['source_format'] = 'fbx'
                preview = self._find_preview(dirpath, stem, own_path=full_path, names=preview_cands)
                entries.append(AssetEntry(
                    name=entry_name,
                    asset_type=asset_type,
                    folder_path=dirpath,
                    preview_path=preview,
                    metadata=meta,
                    library=self,
                ))

            if len(entries) > entries_before:
                if 'info.json' in filenames:
                    from ..tag_index import vendor_tags
                    source_tags = vendor_tags(dirpath)
                    if source_tags:
                        for entry in entries[entries_before:]:
                            entry.metadata['source_tags'] = source_tags
                dirs_with_entries.add(dirpath)

        # Emit a placeholder entry for every directory that produced no entries
        # so empty folders appear in the nav tree as drop targets. Reuse the
        # dirs visited in pass 1 — a second os.walk just re-stats the whole tree.
        for dirpath in visited_dirs:
            if dirpath not in dirs_with_entries:
                if os.path.normcase(os.path.normpath(dirpath)) in folded_res_dirs:
                    continue
                rel = os.path.relpath(dirpath, scan_root)
                product_code = rel.replace('\\', '/') if rel != '.' else '/'
                entries.append(AssetEntry(
                    name=os.path.basename(dirpath) or self._name,
                    asset_type='folder',
                    folder_path=dirpath,
                    preview_path=None,
                    metadata={
                        'tags':         'folder',
                        'library':      self._name,
                        'productCode':  product_code,
                    },
                    library=self,
                ))

        # Hide image files that were consumed as previews by a non-image entry
        # (e.g. companion JPEG next to an HDRI), while preserving JPG/PNG
        # variants that preview each other as first-class texture assets.
        consumed: set = set()
        for e in entries:
            if not e.preview_path:
                continue
            own_file = e.metadata.get('file', '')
            own_ext = os.path.splitext(own_file)[1].lower()
            if own_ext in _IMAGE_EXTS:
                continue
            pn = os.path.normcase(e.preview_path)
            if pn != os.path.normcase(own_file):
                consumed.add(pn)
        if consumed:
            entries = [
                e for e in entries
                if os.path.normcase(e.metadata.get('file', '')) not in consumed
            ]

        entries = self._normalize_entries_to_local_root(entries, scan_root)
        for entry in entries:
            identifier = entry.metadata.get('node_tree_meta', {}).get('soul_asset_id')
            if identifier: entry.metadata['soul_asset_id'] = identifier
        from ..asset_identity import IdentityStore
        IdentityStore().assign(entries)
        if hasattr(self, '_soul_scan_scopes'):
            from ..incremental import merge
            entries = merge(self, entries)
        return entries

    def _detect_foreign_assets(self, dirpath, visible_files, product_code, scan_root,
                               dirnames=None):
        """Vendor-agnostic base: no foreign detection. GenericLibraryProvider
        (the live provider) overrides this with the deletable-reader chain."""
        return []

    # ------------------------------------------------------------------
    # PBR texture grouping
    # ------------------------------------------------------------------

    def _group_pbr_textures(self, dirpath: str, image_files: List[str]):
        """Group image files into PBR material sets by shared prefix + channel keywords.

        Returns:
            mat_groups  — {prefix: {channel: {res_str: abs_path}}}
            ungrouped   — filenames not claimed by any group (≥2 distinct channels needed)
            extra       — {prefix: {'members','preview','tiles'}} for UDIM groups only
        """
        detections: Dict[str, Tuple[str, str, str]] = {}
        udim_info: Dict[str, Tuple[str, int]] = {}
        pre: list = []
        prefix_tiles: Dict[str, set] = defaultdict(set)
        for fname in image_files:
            stem, ext = os.path.splitext(fname)
            clean_stem, tmpl_stem, tile = _split_udim(stem)
            channel, prefix, res_str = _detect_channel_prefix_res(clean_stem)
            pre.append((fname, ext, stem, tmpl_stem, tile, channel, prefix, res_str))
            if channel is not None and tile is not None:
                prefix_tiles[prefix].add(tile)
        # A prefix is a real UDIM set only with ≥2 distinct tiles; a lone in-range
        # number (e.g. a 1024px resolution suffix) re-detects on the original stem.
        udim_prefixes = {p for p, ts in prefix_tiles.items() if len(ts) >= 2}
        for fname, ext, stem, tmpl_stem, tile, channel, prefix, res_str in pre:
            if tile is not None and prefix not in udim_prefixes:
                channel, prefix, res_str = _detect_channel_prefix_res(stem)
                tmpl_stem, tile = None, None
            if channel is not None:
                detections[fname] = (channel, prefix, res_str or 'Auto')
                if tmpl_stem is not None and tile is not None:
                    udim_info[fname] = (tmpl_stem + ext, tile)

        prefix_files: Dict[str, list] = defaultdict(list)
        for fname, (channel, prefix, res_str) in detections.items():
            prefix_files[prefix].append((fname, channel, res_str))

        mat_groups: Dict[str, Dict] = {}
        extra: Dict[str, Dict] = {}
        claimed: set = set()
        for prefix, members in prefix_files.items():
            channels_present = {ch for _, ch, _ in members}
            if len(channels_present) < 2:
                continue
            # channel -> res -> (bitdepth, path). On a (channel, res) collision
            # between 8- and 16-bit variants, prefer per the library setting;
            # ties (same bit depth) keep the first (alphabetically sorted above).
            channel_data: Dict[str, Dict[str, Tuple[int, str]]] = defaultdict(dict)
            udim_members: list = []
            for fname, channel, res_str in members:
                if fname in udim_info:
                    tmpl_fname, tile = udim_info[fname]
                    store_path = os.path.join(dirpath, tmpl_fname)
                    udim_members.append((tile, os.path.join(dirpath, fname)))
                else:
                    store_path = os.path.join(dirpath, fname)
                bd = _texture_bitdepth(fname)
                cur = channel_data[channel].get(res_str)
                if cur is None or (bd > cur[0] if self._prefer_16bit else bd < cur[0]):
                    channel_data[channel][res_str] = (bd, store_path)
                claimed.add(fname)
            mat_groups[prefix] = {
                ch: {r: bp[1] for r, bp in rm.items()}
                for ch, rm in channel_data.items()
            }
            if udim_members:
                udim_members.sort()
                extra[prefix] = {
                    'members': [p for _, p in udim_members],
                    'preview': udim_members[0][1],
                    'tiles': sorted({t for t, _ in udim_members}),
                }

        ungrouped = [f for f in image_files if f not in claimed]
        return mat_groups, ungrouped, extra

    @staticmethod
    def _selected_lod_normal(entry: AssetEntry) -> Optional[str]:
        """Per-LOD normal for the model's selected LOD, so the SOP / single-LOD
        material uses the LOD-specific normal. None → use the shared base normal
        (also the multi-LOD variant-set case, bound per-variant by the USD baker)."""
        lods = entry.metadata.get('lods')
        if not lods:
            return None
        sel = entry.metadata.get('selected_lod')
        if sel is None:
            return lods[0].get('normal') if len(lods) == 1 else None
        return next((d.get('normal') for d in lods if d.get('lod') == sel), None)

    def get_asset_files(self, entry: AssetEntry) -> Dict[str, str]:
        if entry.asset_type in ('node_tree', 'palette', 'sbsar'):
            meta_file = (entry.metadata or {}).get('file')
            return {'file': meta_file} if meta_file else {}

        channels = entry.metadata.get('channels')
        from . import obj_mtl
        specs, dependencies, _issues = obj_mtl.materials(entry)
        if specs or dependencies:
            result = dict(dependencies, file=entry.metadata['file'])
            for mat, spec in specs.items():
                result.update({'{}:{}'.format(mat, ch): path
                               for ch, path in spec['textures'].items()})
            return result

        lod_normal = self._selected_lod_normal(entry)
        mat_sets = entry.metadata.get('mat_channels')
        if mat_sets and not channels:
            # Multi-material model: every set's selected-res maps, keyed
            # '<set>:<channel>' (the kb3d contract) so synced caching pulls them
            # and the builders skip them as non-channels.
            selected_res = entry.metadata.get('selected_resolution', '')
            result = {}
            meta_file = entry.metadata.get('file')
            if meta_file:
                result['file'] = meta_file
            for mat, channel_data in mat_sets.items():
                for ch, res_map in channel_data.items():
                    if res_map:
                        result['{}:{}'.format(mat, ch)] = pick_resolution(res_map, selected_res)
            return result
        if channels:
            selected_res = entry.metadata.get('selected_resolution', '')
            result: Dict[str, str] = {}
            for ch, res_map in channels.items():
                if not res_map:
                    continue
                result[ch] = pick_resolution(res_map, selected_res)
            if lod_normal:
                result['normal'] = lod_normal
            meta_file = entry.metadata.get('file')
            if meta_file:
                result['file'] = meta_file
                if geo_ext_split(meta_file)[1] == '.fbx':
                    for _ch, _p in _fbm_textures(meta_file).items():
                        result.setdefault(_ch, _p)
                    for _ch, _p in _dir_textures(os.path.dirname(meta_file)).items():
                        result.setdefault(_ch, _p)
            return result

        # Templated single-file entry ($F sequence / <UDIM> set): the path is
        # intentionally not a real file on disk, so skip the isfile gate below.
        if entry.metadata.get('is_sequence') or entry.metadata.get('is_udim'):
            meta_file = entry.metadata.get('file')
            if meta_file:
                if lod_normal:
                    return {'file': meta_file, 'normal': lod_normal}
                return {'file': meta_file}

        meta_file = entry.metadata.get('file')
        if meta_file:
            ext = geo_ext_split(meta_file)[1]
            # In synced-cache mode the local file may not exist yet (pulled on
            # load), so accept the metadata path without the on-disk check.
            if ext in _ALL_EXTS and (os.path.isfile(meta_file) or self._cache_enabled()):
                # LOD model with only per-LOD normals (no shared PBR group) — still
                # expose the selected LOD's normal so it loads + Material Only shows.
                result = {'file': meta_file}
                # FBX embedded-media (<stem>.fbm, e.g. Mixamo) that name-grouping can't associate; setdefault so a real detected channel wins.
                if ext == '.fbx':
                    for _ch, _p in _fbm_textures(meta_file).items():
                        result.setdefault(_ch, _p)
                    for _ch, _p in _dir_textures(os.path.dirname(meta_file)).items():
                        result.setdefault(_ch, _p)
                if lod_normal:
                    result['normal'] = lod_normal
                return result

        # Legacy fallback for cached entries that predate metadata['file'].
        try:
            names = os.listdir(entry.folder_path)
        except OSError:
            return {}
        for fname in names:
            stem, ext = geo_ext_split(fname)
            if stem == entry.name:
                if ext in _ALL_EXTS:
                    return {'file': os.path.join(entry.folder_path, fname)}
        return {}

    # ------------------------------------------------------------------
    # Preview helpers
    # ------------------------------------------------------------------

    def _find_group_preview(self, folder: str, prefix: str,
                             channel_data: Dict,
                             names: Optional[List[str]] = None,
                             cache_stem: Optional[str] = None) -> Optional[str]:
        """Return a preview image for a PBR group. Prioritizes the basecolor map
        first, then an explicit hero render (``<prefix>_Preview*``), then the
        unsuffixed base image."""
        for ch in ('basecolor', 'albedo', 'diffuse', 'color', 'BaseColor', 'Albedo'):
            for res_map in (channel_data.get(ch) or {}).values():
                ext = os.path.splitext(res_map)[1].lower()
                try:
                    if (ext in _PREVIEW_EXTS or ext in _IMAGE_EXTS or ext == '.exr') and os.path.isfile(res_map) and os.path.getsize(res_map) > 0:
                        return res_map
                except OSError:
                    pass

        prefix_lower = prefix.lower()
        if names is None:
            try:
                names = _preview_candidates(sorted(os.listdir(folder)))
            except OSError:
                return None

        # Explicit hero/preview render wins over a raw map (and frees the consumed
        # logic to drop it as a standalone texture). Search this folder, then up
        # one level for the by-resolution subfolder layout.
        if prefix_lower:
            parent = os.path.dirname(folder)
            search = [(folder, names)]
            if parent and parent != folder:
                search.append((parent, None))
            for _dir, _nm in search:
                if _nm is None:
                    p_memo = getattr(self, '_parent_preview_cands_memo', None)
                    if p_memo is None:
                        p_memo = self._parent_preview_cands_memo = {}
                    _nm = p_memo.get(_dir)
                    if _nm is None:
                        try:
                            _nm = _preview_candidates(sorted(os.listdir(_dir)))
                        except OSError:
                            _nm = []
                        p_memo[_dir] = _nm
                    if not _nm:
                        continue
                for fname, ln in _nm:
                    if (_name_has_prefix(ln, prefix_lower)
                            and ('preview' in ln or 'thumb' in ln)):
                        cand = os.path.join(_dir, fname)
                        try:
                            if os.path.getsize(cand) > 128:
                                return cand
                        except OSError:
                            pass

        # Exact-stem match: unsuffixed base image (e.g. "05_D_Yoga_Matte.jpg")
        if prefix:
            for ext in _PREVIEW_EXTS:
                p = os.path.join(folder, prefix + ext)
                try:
                    if os.path.isfile(p) and os.path.getsize(p) > 128:
                        return p
                except OSError:
                    pass

        # Fallback: any image in the folder whose name starts with the prefix
        for fname, fname_lower in names:
            if _name_has_prefix(fname_lower, prefix_lower):
                cand = os.path.join(folder, fname)
                try:
                    if os.path.getsize(cand) > 128:
                        return cand
                except OSError:
                    pass
        # Last resort: the per-file rules (image base is a prefix of the stem, sole pack preview) — LOD groups otherwise miss a vendor's one-per-pack preview.
        return self._find_preview(folder, prefix, names=names, cache_stem=cache_stem) if prefix else None

    def _get_folder_preview_meta(self, folder: str, names):
        memo = getattr(self, '_folder_preview_meta_memo', None)
        if memo is None:
            memo = self._folder_preview_meta_memo = {}
        key = (folder, id(names) if names is not None else 0)
        cached = memo.get(key)
        if cached is not None:
            return cached
        if names is None:
            try:
                names = _preview_candidates(sorted(os.listdir(folder)))
            except OSError:
                names = []
        known_names = {nl for _, nl in names}
        tagged_names = [(fn, nl) for fn, nl in names if ('thumb' in nl or 'preview' in nl)]
        folder_lower = os.path.basename(folder).lower()
        folder_hit = None
        for fname, nl in tagged_names:
            for tag in ('preview', 'thumb'):
                idx = nl.find(tag)
                if idx > 0 and nl[idx - 1] in ('_', '-', ' ', '.') and nl[:idx - 1] == folder_lower:
                    p = os.path.join(folder, fname)
                    try:
                        sz = os.path.getsize(p)
                        if 128 < sz <= _MAX_PREVIEW_BYTES:
                            folder_hit = p
                            break
                    except OSError:
                        pass
            if folder_hit:
                break
        has_usd = os.path.isdir(os.path.join(folder, 'usd'))
        res = (names, known_names, tagged_names, folder_lower, folder_hit, has_usd)
        memo[key] = res
        return res

    def _find_preview(self, folder: str, stem: str, own_path: str = '',
                      names: Optional[List[str]] = None,
                      cache_stem: Optional[str] = None) -> Optional[str]:
        _own_nc = os.path.normcase(own_path) if own_path else ''
        names, known_names, tagged_names, folder_lower, folder_hit, has_usd = self._get_folder_preview_meta(folder, names)
        for ext in _PREVIEW_EXTS:
            if (stem + ext).lower() not in known_names:
                continue
            p = os.path.join(folder, stem + ext)
            try:
                st = os.stat(p)
                if _own_nc and os.path.normcase(p) == _own_nc:
                    return p
                if 128 < st.st_size <= _MAX_PREVIEW_BYTES:
                    return p
            except OSError:
                pass
        # Scan only preview/thumb-tagged siblings (avoids O(N^2) in huge texture folders)
        stem_lower = stem.lower()
        thumb_hits, preview_hits = [], []
        try:
            for fname, nl in tagged_names:
                is_match = False
                if nl.startswith(stem_lower):
                    suffix = nl[len(stem_lower):]
                    if not suffix or suffix[0] in ('_', '-', ' ', '.'):
                        is_match = True
                else:
                    for tag in ('preview', 'thumb'):
                        idx = nl.find(tag)
                        if idx > 0 and nl[idx-1] in ('_', '-', ' ', '.'):
                            img_base = nl[:idx-1]
                            if img_base and stem_lower.startswith(img_base):
                                is_match = True
                                break
                        elif idx == 0 and (stem_lower in ('preview', 'thumb', 'thumbnail') or stem_lower == folder_lower):
                            is_match = True
                            break

                if not is_match:
                    continue

                p = os.path.join(folder, fname)
                try:
                    sz = os.path.getsize(p)
                    if sz <= 128 or sz > _MAX_PREVIEW_BYTES:
                        continue
                except OSError:
                    continue

                if 'thumb' in nl:
                    thumb_hits.append(p)
                elif 'preview' in nl:
                    preview_hits.append(p)
        except OSError:
            pass
        if thumb_hits:
            return thumb_hits[0]
        if preview_hits:
            return preview_hits[0]
        if folder_hit:
            return folder_hit
        # Check for a Component Builder thumbnail in the same folder
        # (covers .usd assets inside usd/<name>/ where thumbnail.png lives).
        if 'thumbnail.png' in known_names:
            thumb = os.path.join(folder, 'thumbnail.png')
            try:
                if os.path.getsize(thumb) > 128:
                    return thumb
            except OSError:
                pass
        # Check for a sidecar thumbnail in usd/<safe_stem>/ for source assets.
        if has_usd:
            safe_stem = cache_stem or (fs_utils.safe_stem(own_path) if own_path
                                       else re.sub(r'[^A-Za-z0-9_]', '_', stem))
            usd_thumb = os.path.join(folder, 'usd', safe_stem, 'thumbnail.png')
            try:
                if os.path.getsize(usd_thumb) > 128:
                    return usd_thumb
            except OSError:
                pass
        # Check thumbnails/ subfolder and its sibling. Matched case-INSENSITIVELY
        # against the real on-disk names, so `Thumbnails/` resolves on a
        # case-sensitive volume too (macOS APFS can be); memoised per directory
        # because this runs per asset and a bare listdir here was the old cost.
        for base in (folder, os.path.dirname(folder)):
            for d in self._thumb_dirs_in(base):
                candidate_dir = os.path.join(base, d)
                for ext in _PREVIEW_EXTS:
                    p = os.path.join(candidate_dir, stem + ext)
                    if os.path.isfile(p):
                        return p
        return None

    def _thumb_dirs_in(self, base: str):
        """Real on-disk names of any thumbnail-ish subdirectory of *base*, matched
        case-insensitively. Memoised for the life of one scan — called per asset."""
        memo = getattr(self, '_thumb_dir_memo', None)
        if memo is None:
            memo = self._thumb_dir_memo = {}
        hit = memo.get(base)
        if hit is None:
            hit = []
            try:
                with os.scandir(base) as it:
                    for e in it:
                        if e.name.lower() in _THUMB_FOLDER_NAMES and e.is_dir():
                            hit.append(e.name)
            except OSError:
                pass
            memo[base] = hit
        return hit

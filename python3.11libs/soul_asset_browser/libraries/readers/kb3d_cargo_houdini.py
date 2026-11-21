"""KitBash3D Cargo "import to Houdini" export reader.

Cargo keeps two trees and only one of them is meant for us. ``kits/`` is its
private download cache and is encrypted (see ``kb3d_cargo.py``); running
"import to Houdini" inside Cargo materialises a plain, unencrypted copy here::

    <Pack>/
      Models/<Model>/<Model>.usd      + geo.usd, mtl.usd, payload.usd
                    /<Model>_thumbnail.png
      Materials/<Mat>/<Mat>.usd
      Textures/<fmt><res>/<Mat>_<channel>.<ext>     e.g. png4k/, exr4k/

The models are standard USD components (``defaultPrim`` set, ``GeomModelAPI``
applied, payload/mtl/geo split), so the existing generic ``.usd`` import path
handles them with no new loader code — this reader only enumerates and names.

Two things the export gives us that no other vendor tree does: a rendered
``<Model>_thumbnail.png`` per model (adopted as ``preview_path``, so a pack
populates its grid without waiting on the renderer), and the kit's real display
name in the component's ``assetInfo`` (``kitDisplayName``, e.g. "Wood Wall
Panels"), used as the product label. It is KIT-level only — assetInfo carries
no per-model name, so entries keep their unique folder-derived names.

Texture folders are ``<format><res>`` (``png4k``, ``exr4k``), which the shared
``_res_dir_label`` deliberately refuses — it fullmatches ``\\d+k`` so ``4K_HQ``
can't qualify. They are also NOT alternative resolutions: the export splits by
format at one resolution, shipping ``_height`` as EXR and the rest as PNG, so
both folders are folded into a single set per resolution rather than offered as
a choice.
"""
import os
import re

from ..user import (_KW_TO_CHANNEL, _detect_channel_prefix_res, _parse_res,
                    pick_resolution)
from .kb3d import _all_res, _listing

NAME = 'kb3d_cargo_houdini'

_MODELS_DIR = 'Models'
_MATERIALS_DIR = 'Materials'
_TEXTURES_DIR = 'Textures'

# 'png4k' / 'exr4k' / 'jpg2k' -> '4K' / '4K' / '2K'
_FMT_RES_RE = re.compile(r'^(?:png|exr|jpg|jpeg|tga|tif|tiff)(\d+k)$', re.I)

# A model dir carries the component entry point plus these Cargo-written parts;
# requiring them keeps sniff() off any incidental Models/ folder.
_COMPONENT_PARTS = ('payload.usd', 'mtl.usd')

_KIT_NAME_RE = re.compile(r'kitDisplayName\s*=\s*"([^"]+)"')


def _kit_display_name(usd_paths):
    """assetInfo's kitDisplayName from the first plain-text component that has
    one, '' otherwise (a usdc component just falls back to the folder name)."""
    for p in usd_paths:
        try:
            with open(p, 'rb') as fh:
                head = fh.read(4096)
        except OSError:
            continue
        if not head.startswith(b'#usda'):
            continue
        m = _KIT_NAME_RE.search(head.decode('utf-8', 'ignore'))
        if m:
            return m.group(1)
    return ''


def _fmt_res_label(name):
    m = _FMT_RES_RE.match(name)
    return m.group(1).upper() if m else None


def _is_component_dir(path):
    try:
        names = set(os.listdir(path))
    except OSError:
        return False
    return all(p in names for p in _COMPONENT_PARTS)


def sniff(dirpath, filenames, dirnames=None):
    if dirnames is not None:
        names = {n.casefold() for n in dirnames}
        if (_TEXTURES_DIR.casefold() not in names or
                not {_MODELS_DIR.casefold(), _MATERIALS_DIR.casefold()} & names):
            return False
    models = os.path.join(dirpath, _MODELS_DIR)
    mats = os.path.join(dirpath, _MATERIALS_DIR)
    if not os.path.isdir(models) and not os.path.isdir(mats):
        return False
    if not os.path.isdir(os.path.join(dirpath, _TEXTURES_DIR)):
        return False
    try:
        children = os.listdir(models) if os.path.isdir(models) else []
    except OSError:
        return False
    if any(_is_component_dir(os.path.join(models, c)) for c in children):
        return True
    # A materials-only pack ships no Models/ at all.
    return os.path.isdir(mats) and not children


def _texture_sets(library, tex_root, known_mats):
    """{material: {channel: {res: path}}} folded across the format subdirs.

    Detects channels per filename rather than going through
    ``_group_pbr_textures``: that needs two channels before it calls something a
    material, and ``exr4k/`` legitimately holds a single ``_height.exr`` — which
    it therefore dropped, silently costing every Cargo material its height map.
    Naming here is strictly ``<Material>_<channel>.<ext>``, so stems are matched
    against the known ``Materials/`` names FIRST — the heuristic prefix split
    would eat a material name ending in a compound-keyword head token
    (``X_Sheen`` + ``_roughness`` reads as channel ``sheenroughness``) and the
    material would silently vanish. The heuristic remains only as a fallback
    for stems no known material claims.
    """
    known = sorted(known_mats, key=len, reverse=True)
    mat_channels = {}
    _files, dirs = _listing(library, tex_root)
    for d in sorted(dirs):
        label = _fmt_res_label(d)
        if label is None:
            continue
        sub = os.path.join(tex_root, d)
        sub_files, _ = _listing(library, sub)
        for fname in sorted(sub_files):
            stem = os.path.splitext(fname)[0]
            channel = prefix = res = None
            for mat in known:
                if stem.startswith(mat + '_'):
                    channel = _KW_TO_CHANNEL.get(stem[len(mat) + 1:].lower())
                    if channel:
                        prefix = mat
                    break
            if channel is None:
                channel, prefix, res = _detect_channel_prefix_res(stem)
            if not channel or not prefix:
                continue
            dst = mat_channels.setdefault(prefix, {}).setdefault(channel, {})
            dst.setdefault(res or label, os.path.join(sub, fname))
    return mat_channels


def _model_entries(library, dirpath, product_code, lib_name, mat_channels):
    from ..base import AssetEntry

    models_root = os.path.join(dirpath, _MODELS_DIR)
    if not os.path.isdir(models_root):
        return []
    _files, dirs = _listing(library, models_root)
    pack_res = sorted(
        {r for cd in mat_channels.values() for rm in cd.values() for r in rm},
        key=_parse_res, reverse=True) or ['Auto']
    entries = []
    for name in sorted(dirs):
        mdir = os.path.join(models_root, name)
        primary = os.path.join(mdir, name + '.usd')
        if not os.path.isfile(primary):
            continue
        thumb = os.path.join(mdir, name + '_thumbnail.png')
        meta = {
            'tags':        'model',
            'library':     lib_name,
            'productCode': product_code,
            'file':        primary,
            '_reader':     NAME,
        }
        if mat_channels:
            meta['mat_channels'] = mat_channels
            meta['resolutions'] = pack_res
        entries.append(AssetEntry(
            name=name,
            asset_type='model',
            folder_path=mdir,
            preview_path=thumb if os.path.isfile(thumb) else None,
            metadata=meta,
            library=library,
        ))
    return entries


def _material_entries(library, dirpath, product_code, lib_name, mat_channels):
    from ..base import AssetEntry

    mats_root = os.path.join(dirpath, _MATERIALS_DIR)
    if not os.path.isdir(mats_root):
        return []
    _files, dirs = _listing(library, mats_root)
    entries = []
    for name in sorted(dirs):
        channel_data = mat_channels.get(name)
        if not channel_data:
            continue
        basecolor = channel_data.get('basecolor')
        entries.append(AssetEntry(
            name=name,
            asset_type='material',
            folder_path=os.path.join(mats_root, name),
            preview_path=pick_resolution(basecolor, '') if basecolor else None,
            # No '_reader': plain generic materials, still resolvable by
            # UserLibraryProvider.get_asset_files if this module is deleted.
            metadata={
                'tags':        'material',
                'library':     lib_name,
                'productCode': product_code,
                'channels':    channel_data,
                'resolutions': _all_res(channel_data),
            },
            library=library,
        ))
    return entries


def _component_usds(library, dirpath):
    for sub in (_MODELS_DIR, _MATERIALS_DIR):
        sub_root = os.path.join(dirpath, sub)
        if not os.path.isdir(sub_root):
            continue
        _files, dirs = _listing(library, sub_root)
        for name in sorted(dirs):
            p = os.path.join(sub_root, name, name + '.usd')
            if os.path.isfile(p):
                yield p


def read(dirpath, filenames, root, library):
    mats_root = os.path.join(dirpath, _MATERIALS_DIR)
    known_mats = _listing(library, mats_root)[1] if os.path.isdir(mats_root) else []
    mat_channels = _texture_sets(library, os.path.join(dirpath, _TEXTURES_DIR),
                                 known_mats)

    rel = os.path.relpath(dirpath, root)
    product_code = (_kit_display_name(_component_usds(library, dirpath))
                    or (rel.replace('\\', '/') if rel != '.' else '/'))
    lib_name = getattr(library, '_name', '')

    entries = _model_entries(library, dirpath, product_code, lib_name, mat_channels)
    entries += _material_entries(library, dirpath, product_code, lib_name, mat_channels)
    return entries


def get_files(entry):
    """The component ``.usd`` plus every file it transitively depends on, then
    the selected-resolution texture of each material set — same contract as the
    other KB3D readers, so on-demand caching pulls a complete asset."""
    meta = entry.metadata or {}
    primary = meta.get('file')
    if not primary:
        return {}

    result = {'file': primary}
    try:
        # Import inside the try: deleting kb3d_cargo.py (vendor takedown) must
        # degrade to primary-only resolution, not raise on every cached entry.
        from .kb3d_cargo import _all_dependencies
        deps = _all_dependencies(primary) - {os.path.normpath(primary)}
    except Exception:
        deps = set()
    for i, path in enumerate(sorted(deps)):
        result['dep_{}'.format(i)] = path

    selected_res = meta.get('selected_resolution', '')
    for mat, channel_data in (meta.get('mat_channels') or {}).items():
        for ch, res_map in channel_data.items():
            if res_map:
                result['{}:{}'.format(mat, ch)] = pick_resolution(res_map, selected_res)
    return result

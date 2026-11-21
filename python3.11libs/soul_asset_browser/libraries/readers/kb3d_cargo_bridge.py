"""KitBash3D Cargo 2.0 (legacy) reader — claims the flat ``Houdini/{geo,textures}``
bridge export that older Cargo app versions wrote (distinct from both the
native FBX pack layout ``kb3d.py`` handles and the current Cargo app's native
USD library layout ``kb3d_cargo.py`` handles). Kept so any library still
pointed at an old Cargo 2.0 export keeps working without conversion.

Every geo filename is ``KB3D_<Pack>_<KitName>_<Variant>_<PartName>.bgeo``
(verified against the real ~48.8k-file library — every single filename is
exactly 5 underscore-tokens, part names never contain an underscore). Real
parts carry a baked ``shop_materialpath`` prim attribute whose leaf name
(e.g. ``KB3D_HOK_ConcFormNoHoles``) matches a texture-set prefix under
``textures/`` exactly — the same material-by-name mechanism the native FBX
reader relies on, just sourced from a geo attribute instead of FBX material
slots, and already handled generically by ``_build_model_sop_chain`` (it reads
``shop_materialpath`` off any loaded geometry, not just FBX). Some kits (seen
live under the ``AFT`` pack) are low-detail placeholder boxes — real library
content, not a reader bug.

Grouping drops only the trailing part name, giving one model entry per
building/prop (median 1 part per kit, up to 583) instead of one per raw file
— the naive per-file scan floods with ~48.8k entries (the reason Cargo was
``ignore_dirs``-excluded before this reader existed).
"""
import os
import re

from ..user import _parse_res, pick_resolution
from .kb3d import _listing

NAME = 'kb3d_cargo_bridge'

_GEO_DIR = 'geo'
_TEX_DIR = 'textures'
_SNIFF_SAMPLE = 5
# KB3D_<Pack>_<KitName>_<Variant>_<PartName>.bgeo — exactly 5 non-empty
# underscore-tokens starting with the literal vendor prefix, verified
# against the real ~48.8k-file library (100% match, no exceptions).
_KIT_RE = re.compile(r'^(KB3D_[^_]+_[^_]+_[^_]+)_[^_]+$')


def _looks_like_cargo_geo(geo_dir):
    """A small sample of geo/ filenames must match the Cargo naming
    signature — otherwise an unrelated user library that happens to use
    'geo'/'textures' folder names would get misclassified and have its
    geometry collapsed into synthetic kits. Sampled, not the full (often
    huge) listing, to keep sniff() cheap."""
    checked = 0
    try:
        with os.scandir(geo_dir) as it:
            for entry in it:
                if not entry.name.lower().endswith('.bgeo'):
                    continue
                if not _KIT_RE.match(os.path.splitext(entry.name)[0]):
                    return False
                checked += 1
                if checked >= _SNIFF_SAMPLE:
                    break
    except OSError:
        return False
    return checked > 0


def sniff(dirpath, filenames, dirnames=None):
    if dirnames is not None:
        names = {n.casefold() for n in dirnames}
        if _GEO_DIR.casefold() not in names or _TEX_DIR.casefold() not in names:
            return False
    geo_dir = os.path.join(dirpath, _GEO_DIR)
    return (os.path.isdir(geo_dir)
            and os.path.isdir(os.path.join(dirpath, _TEX_DIR))
            and _looks_like_cargo_geo(geo_dir))


def _kit_groups(library, geo_dir):
    """{kit_key: [abs part paths]}, keyed by KB3D_<Pack>_<KitName>_<Variant>
    (drops only the trailing part name)."""
    groups = {}
    names, _dirs = _listing(library, geo_dir)
    for n in names:
        if os.path.splitext(n)[1].lower() != '.bgeo':
            continue
        m = _KIT_RE.match(os.path.splitext(n)[0])
        if not m:
            continue
        groups.setdefault(m.group(1), []).append(os.path.join(geo_dir, n))
    return groups


def read(dirpath, filenames, root, library):
    from ..base import AssetEntry

    geo_dir = os.path.join(dirpath, _GEO_DIR)
    tex_dir = os.path.join(dirpath, _TEX_DIR)
    kits = _kit_groups(library, geo_dir)
    if not kits:
        return []

    tex_files, _tex_dirs = _listing(library, tex_dir)
    mat_channels_all = (library._group_pbr_textures(tex_dir, tex_files)[0]
                         if tex_files else {})

    lib_name = getattr(library, '_name', '')
    pack_mat_channels = {}  # pack abbr -> its slice of mat_channels_all, shared per pack

    entries = []
    for kit_key, parts in sorted(kits.items()):
        tokens = kit_key.split('_')
        pack = tokens[1] if len(tokens) > 1 else ''
        if pack not in pack_mat_channels:
            prefix = 'KB3D_{}_'.format(pack)
            pack_mat_channels[pack] = {
                mat: ch for mat, ch in mat_channels_all.items()
                if mat.startswith(prefix)
            }
        mat_channels = pack_mat_channels[pack]

        model_meta = {
            'tags':        'model',
            'library':     lib_name,
            'productCode': 'Cargo/{}'.format(pack) if pack else 'Cargo',
            'file':        parts[0],
            'parts':       parts,
            '_reader':     NAME,
        }
        if mat_channels:
            model_meta['mat_channels'] = mat_channels
            model_meta['resolutions'] = sorted(
                {r for cd in mat_channels.values() for rm in cd.values() for r in rm},
                key=_parse_res, reverse=True) or ['Auto']
        entries.append(AssetEntry(
            name=kit_key,
            asset_type='model',
            folder_path=dirpath,
            preview_path=None,
            metadata=model_meta,
            library=library,
        ))
    return entries


def get_files(entry):
    """Every part file plus the selected-resolution texture of every material
    set this kit's pack carries — full enumeration is what synced on-demand
    caching pulls; builders skip non-channel keys (the Quixel ``geo_*``
    precedent), so the extra part files ride along safely as ``geo_N``."""
    meta = entry.metadata or {}
    result = {}
    parts = meta.get('parts') or []
    if parts:
        result['file'] = parts[0]
        for i, p in enumerate(parts[1:], start=1):
            result['geo_{}'.format(i)] = p
    selected_res = meta.get('selected_resolution', '')
    for mat, channel_data in (meta.get('mat_channels') or {}).items():
        for ch, res_map in channel_data.items():
            if res_map:
                result['{}:{}'.format(mat, ch)] = pick_resolution(res_map, selected_res)
    return result

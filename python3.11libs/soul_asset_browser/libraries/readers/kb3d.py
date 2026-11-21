"""KitBash3D reader — claims native pack folders (FBX/OBJ + ``KB3DTextures/``).

A pack ships one multi-material FBX whose material names (``KB3D_ANT_Beams``)
are exactly the texture-set prefixes under ``KB3DTextures/`` — flat, or in
per-resolution subdirs (``2k``/``4k``), sometimes both. The shipped ``.mtl``
confirms the name identity but references resolutions that may not exist on
disk, so the sets are built from what's actually there. Emits one model entry
carrying every set keyed by material name (``mat_channels``) plus one material
entry per set; the walker prunes descent. A same-stem OBJ is its own card
(``<pack> (OBJ)``) sharing the sets and the FBX's thumbnail.
"""
import os

from ..user import _matches_any, _parse_res, _res_dir_label, pick_resolution, format_suffix

NAME = 'kb3d'

_TEX_DIR = 'KB3DTextures'
_GEO_EXTS = ('.fbx', '.obj')


def sniff(dirpath, filenames, dirnames=None):
    if not any(f.lower().endswith(_GEO_EXTS) for f in filenames):
        return False
    if dirnames is not None:
        if os.name == 'nt':
            target = _TEX_DIR.lower()
            return any(d.lower() == target for d in dirnames)
        return _TEX_DIR in dirnames
    return os.path.isdir(os.path.join(dirpath, _TEX_DIR))


def _listing(library, dirpath):
    ignore_globs = getattr(library, '_ignore_globs', [])
    try:
        names = sorted(os.listdir(dirpath))
    except OSError:
        return [], []
    files, dirs = [], []
    for n in names:
        if n.startswith('.') or _matches_any(n, ignore_globs):
            continue
        (dirs if os.path.isdir(os.path.join(dirpath, n)) else files).append(n)
    return files, dirs


def _texture_sets(library, tex_root):
    """{material_name: {channel: {res: abs_path}}} from flat files and/or
    per-resolution subdirs; a folder label fills in when the filename carries
    no resolution token, and filename tokens outrank the label."""
    mat_channels = {}

    def _fold(groups, res_label=None):
        for prefix, channel_data in groups.items():
            for ch, res_map in channel_data.items():
                dst = mat_channels.setdefault(prefix, {}).setdefault(ch, {})
                for res, path in res_map.items():
                    if res == 'Auto' and res_label:
                        res = res_label
                    dst.setdefault(res, path)

    files, dirs = _listing(library, tex_root)
    if files:
        _fold(library._group_pbr_textures(tex_root, files)[0])
    for d in dirs:
        label = _res_dir_label(d)
        if label is None:
            continue
        sub = os.path.join(tex_root, d)
        sub_files, _ = _listing(library, sub)
        if sub_files:
            _fold(library._group_pbr_textures(sub, sub_files)[0], label)
    return mat_channels


def _all_res(channel_data):
    res = {r for res_map in channel_data.values() for r in res_map}
    return sorted(res, key=_parse_res, reverse=True) or ['Auto']


def read(dirpath, filenames, root, library):
    from ..base import AssetEntry

    geo_by_ext = {}
    for f in sorted(filenames):
        ext = os.path.splitext(f)[1].lower()
        if ext in _GEO_EXTS:
            geo_by_ext.setdefault(ext, f)
    geos = [geo_by_ext[ext] for ext in _GEO_EXTS if ext in geo_by_ext]
    if not geos:
        return []
    # A pack whose res dirs are empty (tier never downloaded) is still claimed:
    # the model imports textureless.
    mat_channels = _texture_sets(library, os.path.join(dirpath, _TEX_DIR))

    rel = os.path.relpath(dirpath, root)
    product_code = rel.replace('\\', '/') if rel != '.' else '/'
    lib_name = getattr(library, '_name', '')

    entries = []
    for geo in geos:
        model_meta = {
            'tags':        'model',
            'library':     lib_name,
            'productCode': product_code,
            'file':        os.path.join(dirpath, geo),
            '_reader':     NAME,
        }
        if mat_channels:
            model_meta['mat_channels'] = mat_channels
            model_meta['resolutions'] = sorted(
                {r for cd in mat_channels.values() for rm in cd.values() for r in rm},
                key=_parse_res, reverse=True) or ['Auto']
        name = os.path.basename(dirpath)
        if entries:
            name += format_suffix(os.path.splitext(geo)[1])
            model_meta['thumb_file'] = entries[0].metadata['file']
        entries.append(AssetEntry(
            name=name,
            asset_type='model',
            folder_path=dirpath,
            preview_path=None,
            metadata=model_meta,
            library=library,
        ))
    for mat, channel_data in sorted(mat_channels.items()):
        basecolor = channel_data.get('basecolor')
        entries.append(AssetEntry(
            name=mat,
            asset_type='material',
            folder_path=dirpath,
            # basecolor as preview — same fallback _find_group_preview uses for
            # generic PBR groups; KB3D packs ship no hero renders.
            preview_path=pick_resolution(basecolor, '') if basecolor else None,
            # No '_reader': these are plain generic materials, resolved by
            # UserLibraryProvider.get_asset_files even if this module is deleted.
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


def get_files(entry):
    """Geometry plus the selected-resolution texture of every material set —
    the full enumeration is what synced on-demand caching pulls; builders skip
    the '<material>:<channel>' keys as non-channels."""
    meta = entry.metadata or {}
    result = {}
    meta_file = meta.get('file')
    if meta_file:
        result['file'] = meta_file
    selected_res = meta.get('selected_resolution', '')
    for mat, channel_data in (meta.get('mat_channels') or {}).items():
        for ch, res_map in channel_data.items():
            if res_map:
                result['{}:{}'.format(mat, ch)] = pick_resolution(res_map, selected_res)
    return result

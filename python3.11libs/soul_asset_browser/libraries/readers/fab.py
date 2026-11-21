"""Fab reader — claims top-level ``{name}-{8hex}`` Fab-vault asset folders.

A Fab asset is a whole directory (format/quality subtrees beneath it), not a
per-file folder, so this reader's ``sniff()`` claims at that directory level
(folder-name regex) and ``read()`` returns the single asset; the generic walker
honors claim-and-don't-descend so it slots in like the per-file readers. Calls
the extraction helpers in ``libraries.fab``.
"""
import os

from ..fab import (
    _ASSET_FOLDER_RE, _ASSET_TYPE_MAP, _FORMAT_ORDER, _MAP_CHANNEL,
    _QUALITY_ORDER, _USD_EXTS,
    _read_json, _best_format_quality, _find_extracted_dir, _detect_asset_type,
    _resolve_geometry_file, _resolve_models_from_json,
    _resolve_fbx_plant_variants, _resolve_usd_plant_variants,
    fab_asset_files,
)

NAME = 'fab'


def sniff(dirpath, filenames, dirnames=None):
    if 'soulassetlib-fab.json' in filenames:
        return True
    if _ASSET_FOLDER_RE.match(os.path.basename(dirpath)) is not None:
        return True
    # Renamed out of the vault, the -8hex tag is gone — recognise the
    # fmt/quality content shape instead, else the generic grouper treats
    # each fmt/quality subfolder as its own scattered asset (no LOD/material
    # grouping, thumbnail.jpeg read as a stray texture) instead of one asset.
    # Gated on the walker's already-listed child dirs so unrelated folders
    # cost zero I/O; stat probes run only for format dirs actually present.
    if dirnames is None:
        try:
            dirnames = [n for n in os.listdir(dirpath)
                        if os.path.isdir(os.path.join(dirpath, n))]
        except OSError:
            return False
    fmts = [d for d in dirnames if d in _FORMAT_ORDER]
    return any(os.path.isfile(os.path.join(dirpath, fmt, q, 'metadata'))
               for fmt in fmts for q in _QUALITY_ORDER)


def read(dirpath, filenames, root, library):
    from ..base import AssetEntry
    asset_dir = dirpath
    entry_name = os.path.basename(dirpath)

    if 'soulassetlib-fab.json' in filenames:
        manifest_file = os.path.join(dirpath, 'soulassetlib-fab.json')
        meta_data = _read_json(manifest_file)
        name = meta_data.get('name', entry_name)
        cat = meta_data.get('category', '3d_asset')
        asset_type = _ASSET_TYPE_MAP.get(cat, 'model')
        if cat in ('surface', 'decal'):
            asset_type = 'material'
        elif cat == '3d_plant':
            asset_type = 'plant'

        tags = list(meta_data.get('tags', []))
        for t in ('free', 'megascans', 'fab'):
            if t not in [x.lower() for x in tags]:
                tags.append(t)

        model_file = None
        for f in filenames:
            ext = os.path.splitext(f)[1].lower()
            if ext in ('.usd', '.usdc', '.usda', '.usdz'):
                model_file = os.path.join(dirpath, f)
                if 'usd' not in [x.lower() for x in tags]:
                    tags.append('usd')
                break
            elif ext == '.fbx' and not model_file:
                model_file = os.path.join(dirpath, f)
                if 'fbx' not in [x.lower() for x in tags]:
                    tags.append('fbx')

        preview_path = None
        for f in filenames:
            if f.lower().endswith(('.png', '.jpg', '.jpeg')) and f != 'soulassetlib-fab.json':
                preview_path = os.path.join(dirpath, f)
                break

        entry_meta = {
            'fmt': meta_data.get('format', 'USD').lower(),
            'quality': meta_data.get('resolution', '2K'),
            'tags': tags,
            '_reader': NAME,
            'provider': 'fab',
        }
        if model_file:
            entry_meta['file'] = model_file

        return [AssetEntry(name=name, asset_type=asset_type, folder_path=asset_dir,
                           preview_path=preview_path, metadata=entry_meta, library=library)]

    hit = _best_format_quality(asset_dir)
    if not hit:
        return []
    fmt, quality, quality_dir = hit

    listing_meta = _read_json(os.path.join(quality_dir, 'metadata'))
    listing      = listing_meta.get('listing', {})
    name         = (listing.get('title') or
                    entry_name.rsplit('-', 1)[0].replace('_', ' '))
    listing_type  = listing.get('listingType', '')
    category_slug = (listing.get('category') or {}).get('slug', '')
    asset_type    = _detect_asset_type(listing_type, fmt)

    for ext in ('thumbnail.jpeg', 'thumbnail.png', 'thumbnail.jpg'):
        thumb = os.path.join(quality_dir, ext)
        if os.path.isfile(thumb):
            preview_path = thumb
            break
    else:
        preview_path = None

    extracted  = _find_extracted_dir(quality_dir)
    extracted_names = []
    if extracted:
        try:
            extracted_names = os.listdir(extracted)
        except OSError:
            extracted_names = []
    maps = []
    json_type  = ''
    asset_json = {}
    if extracted:
        try:
            for f in extracted_names:
                if f.endswith('.json'):
                    asset_json = _read_json(os.path.join(extracted, f))
                    maps = asset_json.get('maps', [])
                    ac = asset_json.get('assetCategories') or {}
                    st = (asset_json.get('semanticTags') or {}).get('asset_type', '')
                    json_type = next(iter(ac), st)
                    if json_type in _ASSET_TYPE_MAP:
                        asset_type = _ASSET_TYPE_MAP[json_type]
                    break
        except OSError:
            pass

    if asset_type == 'model' and 'plant' in category_slug.lower():
        asset_type = 'plant'

    if (asset_type == 'model'
            and json_type not in ('3D asset', '3D plant')
            and maps
            and any(m.get('type', '') in _MAP_CHANNEL for m in maps)):
        asset_type = 'material'

    tags = [t.get('name', '').lower() for t in listing.get('tags', []) if t.get('name')]
    for t in ('free', 'megascans', 'fab'):
        if t not in tags:
            tags.append(t)
    if fmt:
        f_lower = fmt.lower()
        if f_lower in ('usd', 'fbx') and f_lower not in tags:
            tags.append(f_lower)
    if extracted_names:
        for f in extracted_names:
            ext = os.path.splitext(f)[1].lower()
            if ext in ('.usd', '.usdc', '.usda', '.usdz') and 'usd' not in tags:
                tags.append('usd')
            elif ext == '.fbx' and 'fbx' not in tags:
                tags.append('fbx')
    meta = {
        'fmt':          fmt,
        'quality':      quality,
        'extracted':    extracted,
        'maps':         maps,
        'listing_type': listing_type,
        'tags':         tags,
        '_reader':      NAME,
    }
    if asset_type != 'material' and extracted:
        geo = _resolve_geometry_file(extracted, extracted_names)
        if geo:
            meta['file'] = geo
    if asset_type in ('plant', 'model') and extracted:
        fbx_vars = []
        if asset_type == 'plant':
            fbx_vars = (_resolve_models_from_json(asset_json, extracted)
                        or _resolve_fbx_plant_variants(extracted))
        if fbx_vars:
            meta['vars'] = fbx_vars
            all_lods = sorted({l['lod'] for v in fbx_vars for l in v['lods']})
            meta['lods'] = [{'lod': l} for l in all_lods]
            meta['selected_lod'] = all_lods[0]
        elif meta.get('file', '').lower().endswith(('.gltf', '.glb')):
            meta['lods'] = [{'lod': 0}, {'lod': 1}, {'lod': 2}]
            meta['selected_lod'] = 0
        elif (asset_type == 'plant'
                and meta.get('file', '').lower().endswith(tuple(_USD_EXTS))):
            usd_vars = _resolve_usd_plant_variants(extracted, extracted_names)
            if usd_vars:
                meta['usd_vars'] = usd_vars

    return [AssetEntry(name=name, asset_type=asset_type, folder_path=asset_dir,
                       preview_path=preview_path, metadata=meta, library=library)]


def get_files(entry):
    return fab_asset_files(entry)

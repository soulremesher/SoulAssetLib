"""Quixel reader — claims folders carrying a ``{asset_id}.json`` Megascans manifest.

Calls the detection/extraction helpers in ``libraries.quixel``. Category is derived from
the manifest's ``categories[0]`` rather than the Downloaded/<category>/ directory
layout, so a Quixel asset copied into a user library detects identically to one
in a native Bridge tree — unifying the old provider + the old user.py
foreign-Quixel path.
"""
import json
import os

from ... import fs_utils
from ..quixel import (
    _asset_id_from_folder, _maps_from_components, _scan_lods, _scan_lods_from_manifest,
    _scan_plant_vars, quixel_find_preview, _SUPPORTED_CATEGORIES, quixel_asset_files,
    HIGH_LOD,
)
from ..user import format_suffix

NAME = 'quixel'
_GEO_ORDER = ('.fbx', '.abc', '.obj')


def _vars_metadata(dirpath, tags, product_code, asset_id, vars_list, lods_list):
    return {
        'tags': tags, 'library': 'Quixel', 'productCode': product_code,
        'quixel_id': asset_id, 'vars': vars_list, 'lods': lods_list,
        'selected_lod': lods_list[0]['lod'] if lods_list else 0,
        'textures_folder': os.path.join(dirpath, 'Textures', 'Atlas'),
        '_reader': NAME,
    }


def sniff(dirpath, filenames, dirnames=None):
    asset_id = _asset_id_from_folder(os.path.basename(dirpath))
    return (asset_id + '.json') in filenames


def read(dirpath, filenames, root, library):
    from ..base import AssetEntry
    folder_name = os.path.basename(dirpath)
    asset_id = _asset_id_from_folder(folder_name)
    json_path = os.path.join(dirpath, asset_id + '.json')
    if not os.path.isfile(json_path):
        return []
    if fs_utils.skip_heavy_online_only(json_path):
        return []
    try:
        with open(json_path, 'r', encoding='utf-8') as fh:
            meta = json.load(fh)
    except Exception:
        return []
    if not isinstance(meta, dict):
        return []
    # id must equal the folder's asset-id segment — the bare {asset_id}.json
    # name alone is too weak (it would falsely claim, and prune, any user folder
    # carrying a same-named JSON with a categories list).
    if meta.get('id') != asset_id:
        return []
    cats = meta.get('categories')
    if not (isinstance(cats, list) and cats):
        return []
    category = str(cats[0]).lower()
    if category not in _SUPPORTED_CATEGORIES:
        return []

    name = meta.get('name') or folder_name
    tags = ' '.join(meta.get('tags', []))
    names = filenames
    preview = quixel_find_preview(dirpath, names)

    if category == 'surface':
        mat_category = cats[1].capitalize() if len(cats) > 1 else 'Surface'
        maps = meta.get('maps') or _maps_from_components(meta.get('components', []))
        metadata = {
            'tags': tags, 'library': 'Quixel', 'productCode': mat_category,
            'quixel_id': asset_id, 'quixel_maps': maps,
            '_reader': NAME,
        }
        return [AssetEntry(name=name, asset_type='material', folder_path=dirpath,
                           preview_path=preview, metadata=metadata, library=library)]

    if category == '3d':
        model_category = cats[1].capitalize() if len(cats) > 1 else '3D'
        per_format = []
        for ext in _GEO_ORDER:
            lods = _scan_lods(dirpath, asset_id, names, ext)
            # High-res-geo downloads name meshes without the asset id — the
            # manifest's meshes list is authoritative for those (and is the only
            # source that knows the 'original' High mesh).
            mlods, high = _scan_lods_from_manifest(dirpath, meta, names, (ext,))
            if not lods:
                lods = mlods
            if high and lods:
                lods = lods + [{'lod': HIGH_LOD, 'fbx': high, 'normal': None,
                                'label': 'High'}]
            if lods or high:
                per_format.append((ext, lods, high))
        if not any(lods for _, lods, _ in per_format):
            # Var-pack (VarN/ geometry): stays MODEL, plant machinery imports it — vars beat a lone High mesh.
            vars_list, lods_list = _scan_plant_vars(dirpath)
            if vars_list:
                metadata = _vars_metadata(dirpath, tags, model_category,
                                          asset_id, vars_list, lods_list)
                return [AssetEntry(name=name, asset_type='model',
                                   folder_path=dirpath, preview_path=preview,
                                   metadata=metadata, library=library)]
        entries = []
        for ext, lods, high in per_format or [('.fbx', [], '')]:
            metadata = {
                'tags': tags, 'library': 'Quixel', 'productCode': model_category,
                'quixel_id': asset_id, 'file': lods[0]['fbx'] if lods else high,
                'lods': lods, '_reader': NAME,
            }
            ename = name
            if entries:
                ename += format_suffix(ext)
                metadata['thumb_file'] = entries[0].metadata['file']
            entries.append(AssetEntry(name=ename, asset_type='model', folder_path=dirpath,
                                      preview_path=preview, metadata=metadata, library=library))
        return entries

    if category == '3dplant':
        sem = meta.get('semanticTags', {})
        plant_category = sem.get('name', 'Plant').title()
        vars_list, lods_list = _scan_plant_vars(dirpath)
        if not vars_list:
            return []
        metadata = _vars_metadata(dirpath, tags, plant_category,
                                  asset_id, vars_list, lods_list)
        return [AssetEntry(name=name, asset_type='plant', folder_path=dirpath,
                           preview_path=preview, metadata=metadata, library=library)]

    if category == 'atlas':
        atlas_category = cats[1].capitalize() if len(cats) > 1 else 'Atlas'
        metadata = {
            'tags': tags, 'library': 'Quixel', 'productCode': atlas_category,
            'quixel_id': asset_id, 'atlas': True, '_reader': NAME,
        }
        return [AssetEntry(name=name, asset_type='atlas', folder_path=dirpath,
                           preview_path=preview, metadata=metadata, library=library)]

    return []


def get_files(entry):
    return quixel_asset_files(entry)

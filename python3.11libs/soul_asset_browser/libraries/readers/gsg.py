"""GSG (Greyscalegorilla) reader — claims folders carrying a .gsgm/.gsga metadata file.

Calls the detection/extraction helpers in ``libraries.gsg``. Reproduces the native
GSG layout's subdir→asset_type rule (root/{materials,hdris,models,textures}/asset),
and defaults to 'material' when a .gsgm is found outside that layout (a GSG asset
copied into a user library) — unifying the old provider + the old user.py
foreign-GSG detection into one path.
"""
import os

from ... import fs_utils
from ..gsg import (
    find_gsg_meta, parse_gsg_meta_file, gsg_find_preview,
    gsg_find_main_file, gsg_find_sequence_file, gsg_asset_files, gsg_model_files,
)
from ..user import format_suffix

NAME = 'gsg'

_SUBDIR_TYPE = {
    'materials': 'material',
    'hdris': 'hdri',
    'models': 'model',
    'textures': 'texture',
}


def sniff(dirpath, filenames, dirnames=None):
    return find_gsg_meta(filenames, dirpath) is not None


_DECLARED_TYPES = {'material', 'hdri', 'model', 'texture'}


def _subdir_asset_type(dirpath, root):
    """Native GSG layout: the first path segment under root names the type.
    Returns None when the folder isn't under a recognized type subdir (e.g. a
    GSG asset copied into a user library), so the caller can fall back to the
    .gsgm/.gsga's own declared type."""
    try:
        rel = os.path.relpath(os.path.normpath(dirpath), os.path.normpath(root))
    except ValueError:
        return None
    head = rel.replace('\\', '/').split('/', 1)[0].lower()
    return _SUBDIR_TYPE.get(head)


def read(dirpath, filenames, root, library):
    from ..base import AssetEntry
    meta_path = find_gsg_meta(filenames, dirpath)
    if not meta_path:
        return []
    if fs_utils.skip_heavy_online_only(meta_path):
        return []
    try:
        metadata = parse_gsg_meta_file(meta_path)
    except (IOError, ValueError):
        return []

    asset_type = _subdir_asset_type(dirpath, root)
    if asset_type is None:
        # Foreign GSG (copied into a user library under an arbitrary folder name):
        # the subdir gives no clue, so trust the .gsgm/.gsga's declared type.
        declared = (metadata.get('type') or '').lower()
        asset_type = declared if declared in _DECLARED_TYPES else 'material'
    name = metadata.get('name', os.path.basename(dirpath))
    metadata['_reader'] = NAME

    if asset_type == 'material':
        preview = gsg_find_preview(dirpath, filenames)
    elif asset_type == 'model' and not metadata.get('is_sequence', False):
        preview = gsg_find_preview(dirpath, filenames)
        entries = []
        for path in gsg_model_files(dirpath, filenames):
            md = dict(metadata, file=path)
            ename = name
            if entries:
                ename += format_suffix(os.path.splitext(path)[1])
                md['thumb_file'] = entries[0].metadata['file']
            entries.append(AssetEntry(name=ename, asset_type='model', folder_path=dirpath,
                                      preview_path=preview, metadata=md, library=library))
        if entries:
            return entries
    else:
        if metadata.get('is_sequence', False):
            seq_path, first_frame = gsg_find_sequence_file(dirpath, filenames)
            if seq_path:
                metadata['file'] = seq_path
            preview = first_frame
        else:
            main_file = gsg_find_main_file(dirpath, asset_type, filenames)
            if main_file:
                metadata['file'] = main_file
            preview = gsg_find_preview(dirpath, filenames)

    return [AssetEntry(
        name=name,
        asset_type=asset_type,
        folder_path=dirpath,
        preview_path=preview,
        metadata=metadata,
        library=library,
    )]


def get_files(entry):
    return gsg_asset_files(entry)

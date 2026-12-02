"""Classify external OS files (dragged from Explorer/Finder) into AssetEntry objects
the loader already understands. Reuses the user-library scan helpers so an external
PBR set groups exactly like a library one.

A material entry carries a tiny `_ExternalLibrary` (a no-scan UserLibraryProvider) so
`asset_loader._load_material` — which calls `library.get_asset_files(entry)` — works
unchanged. HDRI/model/texture entries read `metadata['file']` directly and need no
library.
"""
import os
import re

from .libraries.base import AssetEntry
from .libraries.user import (
    UserLibraryProvider, _is_texture_map, _exr_is_env,
    _classify_fbx_rig, _fbx_rig_markers, is_vdb, geo_ext_split,
    _IMAGE_EXTS, _HDR_EXTS, _MODEL_EXTS, _FONT_EXTS,
    _VECTOR_EXTS, _IES_EXTS, _AUDIO_EXTS, _OPENCL_EXTS,
)

_ENV_EXTS = {'.hdr', '.hdri'}
RECOGNIZED_EXTS = (_IMAGE_EXTS | _HDR_EXTS | _MODEL_EXTS | _FONT_EXTS
                   | _VECTOR_EXTS | _IES_EXTS | _AUDIO_EXTS | _OPENCL_EXTS)


def _is_recognized_file(path):
    """RECOGNIZED_EXTS membership check."""
    ext = geo_ext_split(path)[1]
    if ext == '.blend':
        from soul_pipeline.blend import is_model
        return is_model(path)
    return ext in RECOGNIZED_EXTS


def has_recognized_files(paths):
    """Claim gate — any path is a recognized file, or a directory holding one
    (shallow scan, stops at the first match)."""
    for p in paths:
        if _is_recognized_file(p):
            return True
        if os.path.isdir(p) and _dir_has_recognized(p):
            return True
    return False


def _dir_has_recognized(dirpath):
    try:
        with os.scandir(dirpath) as it:
            for e in it:
                if e.is_file() and _is_recognized_file(e.path):
                    return True
    except OSError:
        pass
    return False


def _expand_dirs(paths):
    """Replace dropped directories with their immediate files (texture sets are
    usually flat in a folder); plain files pass through."""
    out = []
    for p in paths:
        if os.path.isdir(p):
            try:
                for name in sorted(os.listdir(p)):
                    fp = os.path.join(p, name)
                    if os.path.isfile(fp):
                        out.append(fp.replace('\\', '/'))
            except OSError:
                pass
        elif p:
            out.append(p)
    return out


class _ExternalLibrary(UserLibraryProvider):
    """No-scan provider that lends `get_asset_files` / `_group_pbr_textures` to
    library-less external drops. Marked read-only — nothing writes back to it."""

    def __init__(self, prefer_16bit=False):
        super().__init__(name='External', root='', prefer_16bit=prefer_16bit)

    @property
    def read_only(self) -> bool:
        return True


def _is_env_image(path):
    ext = os.path.splitext(path)[1].lower()
    if ext in _ENV_EXTS:
        return True
    stem = os.path.splitext(os.path.basename(path))[0]
    return ext == '.exr' and _exr_is_env(stem, os.path.dirname(path))


def _is_image(path):
    ext = os.path.splitext(path)[1].lower()
    return ext in _IMAGE_EXTS or ext in _HDR_EXTS


def classify_external_files(paths, prefer_16bit=False, default_lod='lod0',
                            numbered_mode='auto'):
    """Group *paths* (absolute files and/or directories) into AssetEntry objects.
    Paths that don't classify are dropped (caller treats an empty list as 'not ours').

    A dropped *folder* is treated as one asset: if it resolves to a PBR material, its
    loose textures and models (previews, baked USD, variant maps) are suppressed.
    An explicit file selection keeps every file the user chose.
    """
    lib = _ExternalLibrary(prefer_16bit=prefer_16bit)
    entries = []

    expanded_dirs = set()
    flat = []
    for p in paths:
        if p and os.path.isdir(p):
            expanded_dirs.add(os.path.normpath(p))
            flat.extend(_expand_dirs([p]))
        elif p:
            flat.append(p)

    by_dir = {}
    for p in flat:
        by_dir.setdefault(os.path.dirname(p), []).append(p)

    for dirpath, files in by_dir.items():
        from_folder = os.path.normpath(dirpath) in expanded_dirs
        env_images = [f for f in files if _is_image(f) and _is_env_image(f)]
        texture_maps = [f for f in files if _is_image(f) and not _is_env_image(f)
                       and _is_texture_map(f, dirpath)]
        models = [f for f in files if _is_recognized_file(f) and
                  geo_ext_split(f)[1] in _MODEL_EXTS]
        fonts = [f for f in files if geo_ext_split(f)[1] in _FONT_EXTS]
        vectors = [f for f in files if geo_ext_split(f)[1] in _VECTOR_EXTS]
        ies_files = [f for f in files if geo_ext_split(f)[1] in _IES_EXTS]
        audios = [f for f in files if geo_ext_split(f)[1] in _AUDIO_EXTS]
        opencl_files = [f for f in files if geo_ext_split(f)[1] in _OPENCL_EXTS]

        grouped = set()
        mat_groups = {}
        if texture_maps:
            basenames = [os.path.basename(f) for f in texture_maps]
            mat_groups, ungrouped, _extra = lib._group_pbr_textures(dirpath, basenames)
            grouped = set(basenames) - set(ungrouped)
        has_material = bool(mat_groups)
        # Computed ahead of the sequence collapse below so a collapsed sequence
        # entry can carry the same single PBR set a non-sequence model would
        # (the "folder + one PBR set" rule a few lines down).
        single_channels = (next(iter(mat_groups.values()))
                            if from_folder and len(mat_groups) == 1 else None)

        # $F-sequence collapse (VDB / Alembic / BGEO frame families) — mirrors
        # UserLibraryProvider.scan(), which otherwise only ran for scanned
        # libraries: an external drop of a multi-frame sequence used to emit
        # one asset per frame instead of one $F-templated entry.
        # _collapse_frame_family_models takes bare filenames (the scan() contract,
        # dirpath supplied separately) — models here are full paths, so convert
        # both ways around the call.
        model_names = [os.path.basename(f) for f in models]
        sequence_got_material = False
        for ext_pred, ext_literal in (
                (lambda f: geo_ext_split(f)[1] == '.abc', '.abc'),
                (is_vdb, '.vdb'),
                (lambda f: geo_ext_split(f)[1] == '.bgeo', '.bgeo'),
                (lambda f: geo_ext_split(f)[1] == '.bgeo.sc', '.bgeo.sc')):
            _before = len(entries)
            model_names, _fam_names = lib._collapse_frame_family_models(
                dirpath, model_names, ext_pred, ext_literal, None, {}, None, entries,
                mode=(numbered_mode if numbered_mode != 'auto'
                      or ext_literal in ('.bgeo', '.bgeo.sc') else 'frames'))
            if single_channels and len(entries) > _before:
                for _e in entries[_before:]:
                    _e.metadata['channels'] = single_channels
                sequence_got_material = True
        models = [os.path.join(dirpath, f) for f in model_names]

        # A dropped folder holding geometry + ONE PBR set is a MODEL with its
        # material — the channels ride the model entry (library model-claim
        # shape) so the loader builds geo + material together, not a bare matnet.
        if from_folder and models and len(mat_groups) == 1:
            channels = next(iter(mat_groups.values()))
            entries.extend(_model_entries(models, lib, default_lod, channels))
            continue
        if sequence_got_material:
            continue   # material already attached to the sequence entry(ies) above

        for prefix, channels in mat_groups.items():
            entries.append(AssetEntry(
                name=prefix, asset_type='pbr', folder_path=dirpath,
                metadata={'channels': channels, 'library': 'External'},
                library=lib))

        # A folder that resolved to a material is one asset; leftover textures
        # and env maps are previews / bakes / variants, so drop them — but
        # geometry is never a leftover: models always emit.
        if not (from_folder and has_material):
            for f in texture_maps:
                if os.path.basename(f) in grouped:
                    continue
                entries.append(_single_entry(f, 'texture', lib))
            for f in env_images:
                entries.append(_single_entry(f, 'hdri', lib))
        entries.extend(_model_entries(models, lib, default_lod))
        for f in fonts:
            entries.append(_single_entry(f, 'font', lib))
        for f in vectors:
            entries.append(_single_entry(f, 'vector', lib))
        for f in ies_files:
            entries.append(_single_entry(f, 'ies', lib))
        for f in audios:
            entries.append(_single_entry(f, 'audio', lib))
        for f in opencl_files:
            entries.append(_single_entry(f, 'opencl', lib))

    return entries


_LOD_RE = re.compile(r'^(.*?)[._-]lod(\d+)$', re.IGNORECASE)
_HIGH_RE = re.compile(r'^(.*?)[._-]high$', re.IGNORECASE)


def _model_entries(models, lib, default_lod, channels=None):
    """One model entry per distinct base name — LOD siblings collapse into a
    `lods` list with the Preferences → Import default pre-selected (a folder of
    crate_lod0/1/2 must not import three crates)."""
    groups = {}
    for f in models:
        stem = geo_ext_split(os.path.basename(f))[0]
        m = _LOD_RE.match(stem)
        if m:
            g = groups.setdefault(m.group(1).lower(),
                                  {'name': m.group(1), 'lods': [], 'high': '', 'plain': []})
            g['lods'].append((int(m.group(2)), f))
            continue
        h = _HIGH_RE.match(stem)
        if h:
            g = groups.setdefault(h.group(1).lower(),
                                  {'name': h.group(1), 'lods': [], 'high': '', 'plain': []})
            g['high'] = f
            continue
        groups.setdefault(stem.lower(),
                          {'name': stem, 'lods': [], 'high': '', 'plain': []})['plain'].append(f)

    out = []
    for _key in sorted(groups):
        g = groups[_key]
        lod_pairs = sorted(g['lods'])
        if lod_pairs:
            lod_dicts = [{'lod': n, 'fbx': p, 'normal': None} for n, p in lod_pairs]
            if default_lod == 'high' and g['high']:
                file_path, sel, lod_dicts = g['high'], None, []
            elif default_lod == 'lowest':
                file_path, sel = lod_dicts[-1]['fbx'], lod_dicts[-1]['lod']
            else:
                file_path, sel = lod_dicts[0]['fbx'], lod_dicts[0]['lod']
            e = AssetEntry(
                name=g['name'], asset_type='model',
                folder_path=os.path.dirname(file_path),
                metadata={'file': file_path, 'lods': lod_dicts, 'library': 'External'},
                library=lib)
            if sel is not None:
                e.metadata['selected_lod'] = sel
            if channels:
                e.metadata['channels'] = channels
            out.append(e)
        else:
            for p in g['plain'] + ([g['high']] if g['high'] else []):
                e = _single_entry(p, 'model', lib)
                if channels:
                    e.metadata['channels'] = channels
                out.append(e)
    return out


def _single_entry(path, asset_type, lib):
    # Every entry carries the _ExternalLibrary so a cross-context load (e.g. a model
    # dropped into a Solaris materiallibrary routes through _load_material) still has
    # entry.library — _load_material bails when it is None.
    name = geo_ext_split(os.path.basename(path))[0]
    meta = {'file': path, 'library': 'External'}
    if asset_type == 'model' and os.path.splitext(path)[1].lower() == '.fbx':
        rig_kind = _classify_fbx_rig(_fbx_rig_markers(path))
        if rig_kind == 'anim':
            meta['rigged'] = True
        elif rig_kind == 'rig':
            meta['rig_only'] = True
    return AssetEntry(
        name=name, asset_type=asset_type, folder_path=os.path.dirname(path),
        metadata=meta, library=lib)

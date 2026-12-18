"""Folder-level mtime-cached index for per-asset presets (.soulassetlib-presets)."""
from __future__ import annotations

import json
import os
from typing import Dict, Iterable, List, Optional, Tuple

_PRESET_SKIP_TYPES = frozenset((
    'folder', 'palette', 'hdri', 'texture', 'pbr', 'font', 'vector', 'ies', 'audio',
))
_PRESETS_DIR_NAME = '.soulassetlib-presets'
_PRESETS_SUFFIX = '.presets.json'

# normcase(presets_dir) -> (dir_mtime, {normcase(asset_filename): (preset_dict, ...)})
_DIR_CACHE: Dict[str, Tuple[float, Dict[str, Tuple[dict, ...]]]] = {}
_REVISION: int = 0


def preset_index_revision() -> int:
    """Monotonic counter bumped whenever the preset index is invalidated."""
    return _REVISION


def invalidate_preset_index(asset_path: Optional[str] = None) -> None:
    """Invalidate cached preset metadata for *asset_path*'s folder (or all folders)."""
    global _REVISION
    _REVISION += 1
    if not asset_path:
        _DIR_CACHE.clear()
        return
    try:
        parent = os.path.dirname(os.path.normpath(str(asset_path)))
        pdir = os.path.normcase(os.path.normpath(os.path.join(parent, _PRESETS_DIR_NAME)))
        _DIR_CACHE.pop(pdir, None)
    except Exception:
        _DIR_CACHE.clear()


def _safe_mtime(path: str) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return -1.0


def _load_presets_dir(presets_dir: str) -> Dict[str, Tuple[dict, ...]]:
    """Read all *.presets.json files in *presets_dir* into a filename->presets map."""
    key = os.path.normcase(os.path.normpath(presets_dir))
    cur_mtime = _safe_mtime(presets_dir)
    cached = _DIR_CACHE.get(key)
    if cached is not None and cached[0] == cur_mtime:
        return cached[1]

    if cur_mtime < 0:
        empty: Dict[str, Tuple[dict, ...]] = {}
        _DIR_CACHE[key] = (-1.0, empty)
        return empty

    by_file: Dict[str, Tuple[dict, ...]] = {}
    try:
        with os.scandir(presets_dir) as it:
            for de in it:
                name = de.name
                if not name.endswith(_PRESETS_SUFFIX) or not de.is_file():
                    continue
                asset_fname = name[:-len(_PRESETS_SUFFIX)]
                if not asset_fname:
                    continue
                try:
                    with open(de.path, 'r', encoding='utf-8') as fh:
                        raw = json.load(fh)
                    items = raw.get('presets', []) if isinstance(raw, dict) else []
                    valid = [
                        item for item in items
                        if isinstance(item, dict) and item.get('name')
                    ]
                    valid.sort(key=lambda r: str(r.get('name', '')).casefold())
                    if valid:
                        by_file[os.path.normcase(asset_fname)] = tuple(valid)
                except Exception:
                    continue
    except OSError:
        pass

    _DIR_CACHE[key] = (cur_mtime, by_file)
    return by_file


def _entry_key_path(entry) -> str:
    if entry is None:
        return ''
    atype = (getattr(entry, 'asset_type', '') or '').casefold()
    if atype in _PRESET_SKIP_TYPES:
        return ''
    try:
        from .asset_loader import preset_key_path
        kp = preset_key_path(entry)
        if kp:
            return os.path.normpath(kp)
    except Exception:
        pass
    md = getattr(entry, 'metadata', None) or {}
    fp = md.get('file', '')
    return os.path.normpath(fp) if fp else ''


def presets_for_path(asset_path: str) -> Tuple[dict, ...]:
    """Return sorted saved preset dicts for *asset_path* using the folder cache."""
    if not asset_path:
        return ()
    norm = os.path.normpath(str(asset_path))
    parent, fname = os.path.split(norm)
    if not parent or not fname:
        return ()
    pdir = os.path.join(parent, _PRESETS_DIR_NAME)
    by_file = _load_presets_dir(pdir)
    if not by_file:
        return ()
    return by_file.get(os.path.normcase(fname), ())


def presets_for_entry(entry) -> Tuple[dict, ...]:
    """Return sorted saved preset dicts for *entry* using the folder cache."""
    kp = _entry_key_path(entry)
    if not kp:
        return ()
    return presets_for_path(kp)


def preset_names_for_entry(entry) -> Tuple[str, ...]:
    """Return sorted saved preset names for *entry*."""
    presets = presets_for_entry(entry)
    if not presets:
        return ()
    return tuple(str(p.get('name', '')).strip() for p in presets if p.get('name'))


def build_preset_lookup(entries: Iterable) -> Dict[int, Tuple[str, ...]]:
    """Build {id(entry): (preset_name, ...)} checking each presets folder at most once."""
    result: Dict[int, Tuple[str, ...]] = {}
    by_dir: Dict[str, List[Tuple[int, str]]] = {}
    for entry in entries or ():
        kp = _entry_key_path(entry)
        if not kp:
            continue
        parent, fname = os.path.split(kp)
        if not parent or not fname:
            continue
        pdir = os.path.join(parent, _PRESETS_DIR_NAME)
        by_dir.setdefault(pdir, []).append((id(entry), os.path.normcase(fname)))

    for pdir, items in by_dir.items():
        by_file = _load_presets_dir(pdir)
        if not by_file:
            continue
        for eid, fname_key in items:
            presets = by_file.get(fname_key)
            if presets:
                names = tuple(str(p.get('name', '')).strip() for p in presets if p.get('name'))
                if names:
                    result[eid] = names
    return result

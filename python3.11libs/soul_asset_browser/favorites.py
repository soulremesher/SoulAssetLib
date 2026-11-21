"""Favorites sidecar I/O — atomic save, tolerant load."""
from __future__ import annotations

import json
import os
from typing import Set, Tuple

from .fs_utils import atomic_write_json

FavoriteKey = Tuple[str, str, str]


def normalize_folder(folder: str) -> str:
    if not folder:
        return ''
    return os.path.normcase(os.path.normpath(folder))


def entry_key(entry) -> FavoriteKey:
    lib_name = getattr(entry.library, 'name', '') if entry.library else ''
    return (lib_name, normalize_folder(entry.folder_path or ''), entry.name)


def load_favorites(path: str) -> Set[FavoriteKey]:
    if not path or not os.path.isfile(path):
        return set()
    try:
        with open(path, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except Exception:
        return set()
    if not isinstance(data, dict):
        return set()   # legacy bare-list or hand-edited shape — the load is documented as tolerant, and this runs inside _BrowserContent.__init__
    out: Set[FavoriteKey] = set()
    for item in data.get('favorites', []) or []:
        try:
            lib = str(item.get('library') or '')
            folder = normalize_folder(str(item.get('folder') or ''))
            name = str(item.get('name') or '')
            if lib and folder and name:
                out.add((lib, folder, name))
        except Exception:
            continue
    return out


def save_favorites(path: str, favorites: Set[FavoriteKey]) -> None:
    if not path:
        return
    payload = {
        'favorites': [
            {'library': lib, 'folder': folder, 'name': name}
            for (lib, folder, name) in sorted(favorites)
        ]
    }
    atomic_write_json(path, payload, indent=2)

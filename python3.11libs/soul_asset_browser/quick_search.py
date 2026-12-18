"""FX-Console-style quick-search palette with interactive Houdini placement."""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import copy
from dataclasses import dataclass
import heapq
import json
import os
import queue
import re
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from .favorites import entry_key as favorite_entry_key, load_favorites
from .project_collections import asset_key

TYPE_PREFIXES = {
    'm': frozenset(('material', 'pbr')),
    'g': frozenset(('model', 'plant')),
    'h': frozenset(('hdri',)),
    't': frozenset(('texture', 'atlas')),
    'n': frozenset(('node_tree',)),
    'a': frozenset(('audio',)),
    'c': frozenset(('opencl',)),
    'p': None,  # presets filter
    'f': None,  # favorites filter
}

_TOKEN_SPLIT_RE = re.compile(r'[^a-z0-9]+')
_RECENT_KEYS: List[Tuple[str, str, str]] = []
_MAX_RECENT = 30
_ACTIVE_DIALOG = None
_PLACING = False

# Bounded caches to keep popup open and per-keystroke filtering instantaneous.
_INDEX_CACHE_SIG = None
_INDEX_CACHE_OBJ: Optional['SearchIndex'] = None
_COLD_CACHE_SIG = None
_COLD_CACHE_DATA = None
_ICON_CACHE: 'OrderedDict[str, object]' = OrderedDict()
_MAX_ICON_CACHE = 512
_MISSING_ICON_CACHE: 'OrderedDict[str, None]' = OrderedDict()
_MAX_MISSING_ICON_CACHE = 1024
_ICON_EXECUTOR: Optional[ThreadPoolExecutor] = None
_SEARCH_DEBOUNCE_MS = 30


def clear_search_caches() -> None:
    """Drop cached search index, cold disk snapshot, and thumbnail icons."""
    global _INDEX_CACHE_SIG, _INDEX_CACHE_OBJ, _COLD_CACHE_SIG, _COLD_CACHE_DATA
    _INDEX_CACHE_SIG = None
    _INDEX_CACHE_OBJ = None
    _COLD_CACHE_SIG = None
    _COLD_CACHE_DATA = None
    _ICON_CACHE.clear()
    _MISSING_ICON_CACHE.clear()


def _get_icon_executor() -> ThreadPoolExecutor:
    global _ICON_EXECUTOR
    if _ICON_EXECUTOR is None:
        _ICON_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix='soul-qs-thumb')
    return _ICON_EXECUTOR


def record_recent_entry(entry) -> None:
    """Remember *entry* as recently placed for search result boosting."""
    if entry is None:
        return
    key = favorite_entry_key(entry)
    if key in _RECENT_KEYS:
        _RECENT_KEYS.remove(key)
    _RECENT_KEYS.insert(0, key)
    del _RECENT_KEYS[_MAX_RECENT:]


def recent_keys() -> Tuple[Tuple[str, str, str], ...]:
    return tuple(_RECENT_KEYS)


def parse_query(raw: str) -> Tuple[Optional[str], List[str]]:
    """Parse optional leading type prefix ('m:', 'g:', 'h:', 't:', 'n:', 'a:', 'c:', 'f:') and tokens."""
    if not raw:
        return None, []
    parts = raw.strip().split()
    if not parts:
        return None, []

    prefix: Optional[str] = None
    first = parts[0]
    if len(first) >= 2 and first[1] == ':' and first[0].lower() in TYPE_PREFIXES:
        prefix = first[0].lower()
        rest = first[2:]
        parts = ([rest] if rest else []) + parts[1:]

    tokens = [p.casefold() for p in parts if p]
    return prefix, tokens


def _entry_tags(entry, tag_lookup: Optional[Dict[str, Iterable[str]]]) -> Tuple[str, ...]:
    tags: List[str] = []
    seen = set()

    def _add(val):
        if not val:
            return
        s = str(val).casefold().strip()
        if s and s not in seen:
            seen.add(s)
            tags.append(s)

    if tag_lookup:
        k = getattr(entry, '_soul_asset_key', None) or asset_key(entry)
        for t in tag_lookup.get(k, ()):
            _add(t)

    for t in getattr(entry, '_filter_tags', ()):
        _add(t)

    meta = getattr(entry, 'metadata', None) or {}
    for field in ('tags', 'categories', 'keywords', 'source_tags'):
        vals = meta.get(field)
        if isinstance(vals, str):
            vals = vals.split(',')
        if isinstance(vals, (list, tuple, set)):
            for v in vals:
                _add(v)
    return tuple(tags)


def _entry_subtitle(entry) -> str:
    atype = (getattr(entry, 'asset_type', '') or '').upper()
    lib = getattr(entry, 'library', None)
    lib_name = getattr(lib, 'name', '') or ''
    folder = getattr(entry, 'folder_path', '') or ''
    lib_root = getattr(lib, 'root', '') or ''
    rel_folder = ''
    if folder and lib_root:
        try:
            rel_folder = os.path.relpath(folder, lib_root)
            if rel_folder == '.':
                rel_folder = ''
        except ValueError:
            rel_folder = os.path.basename(folder)
    elif folder:
        rel_folder = os.path.basename(folder)
    parts = [p for p in (atype, lib_name, rel_folder.replace('\\', '/')) if p]
    return '  •  '.join(parts)


@dataclass(slots=True)
class _IndexedEntry:
    entry: object
    asset_type: str
    name: str
    name_words: Tuple[str, ...]
    tags: Tuple[str, ...]
    tags_set: frozenset
    tags_blob: str
    presets: Tuple[str, ...]
    presets_lower: Tuple[str, ...]
    presets_words: Tuple[str, ...]
    presets_set: frozenset
    presets_blob: str
    folder: str
    lib_name: str
    fav_key: Tuple[str, str, str]
    haystack: str


class SearchIndex:
    """Pre-normalized in-memory index for fast repeated searches across thousands of assets."""

    def __init__(
        self,
        entries: Iterable,
        tag_lookup: Optional[Dict[str, Iterable[str]]] = None,
        preset_lookup: Optional[Dict[int, Tuple[str, ...]]] = None,
    ):
        from . import preset_index

        entry_list = [e for e in (entries or ()) if (getattr(e, 'asset_type', '') or '').casefold() != 'folder']
        if preset_lookup is None:
            preset_lookup = preset_index.build_preset_lookup(entry_list)

        items: List[_IndexedEntry] = []
        for entry in entry_list:
            atype = (getattr(entry, 'asset_type', '') or '').casefold()
            name = (getattr(entry, 'name', '') or '').casefold()
            name_words = tuple(w for w in _TOKEN_SPLIT_RE.split(name) if w)
            tags = _entry_tags(entry, tag_lookup)
            tags_blob = '\x00'.join(tags)
            presets = tuple(preset_lookup.get(id(entry), ()))
            presets_lower = tuple(p.casefold() for p in presets if p)
            pwords: List[str] = []
            for pl in presets_lower:
                for w in _TOKEN_SPLIT_RE.split(pl):
                    if w:
                        pwords.append(w)
            presets_words = tuple(pwords)
            presets_blob = '\x00'.join(presets_lower)
            folder = (getattr(entry, 'folder_path', '') or '').replace('\\', '/').casefold()
            lib_obj = getattr(entry, 'library', None)
            lib_name = (getattr(lib_obj, 'name', '') or '').casefold()
            fav_key = favorite_entry_key(entry)
            haystack = f'{name}\x00{presets_blob}\x00{tags_blob}\x00{folder}\x00{lib_name}\x00{atype}'
            items.append(_IndexedEntry(
                entry=entry,
                asset_type=atype,
                name=name,
                name_words=name_words,
                tags=tags,
                tags_set=frozenset(tags),
                tags_blob=tags_blob,
                presets=presets,
                presets_lower=presets_lower,
                presets_words=presets_words,
                presets_set=frozenset(presets_lower),
                presets_blob=presets_blob,
                folder=folder,
                lib_name=lib_name,
                fav_key=fav_key,
                haystack=haystack,
            ))
        items.sort(key=lambda item: (item.name, item.lib_name))
        self.items: Tuple[_IndexedEntry, ...] = tuple(items)
        self._subtitles: Dict[int, str] = {}
        by_fav_key: Dict[Tuple[str, str, str], List[_IndexedEntry]] = {}
        by_type: Dict[str, List[_IndexedEntry]] = {}
        with_presets: List[_IndexedEntry] = []
        for item in self.items:
            by_fav_key.setdefault(item.fav_key, []).append(item)
            by_type.setdefault(item.asset_type, []).append(item)
            if item.presets_lower:
                with_presets.append(item)
        self._by_fav_key = by_fav_key
        self._by_type: Dict[str, Tuple[_IndexedEntry, ...]] = {k: tuple(v) for k, v in by_type.items()}
        self._with_presets: Tuple[_IndexedEntry, ...] = tuple(with_presets)
        self._last_query_state: Optional[Tuple[Optional[str], Tuple[str, ...], Tuple[_IndexedEntry, ...]]] = None

    def __len__(self) -> int:
        return len(self.items)

    def subtitle_for(self, entry) -> str:
        eid = id(entry)
        cached = self._subtitles.get(eid)
        if cached is None:
            cached = _entry_subtitle(entry)
            self._subtitles[eid] = cached
        return cached

    def _bucket_for_prefix(self, prefix: Optional[str], allowed_types) -> Tuple[_IndexedEntry, ...]:
        if prefix == 'p':
            return self._with_presets
        if allowed_types is not None:
            if len(allowed_types) == 1:
                only = next(iter(allowed_types))
                return self._by_type.get(only, ())
            merged: List[_IndexedEntry] = []
            for t in allowed_types:
                merged.extend(self._by_type.get(t, ()))
            return tuple(merged)
        return self.items

    def _empty_query_search(
        self,
        *,
        fav_only: bool,
        presets_only: bool,
        allowed_types,
        favs,
        recent_list: Sequence[Tuple[str, str, str]],
        recent_map: Dict[Tuple[str, str, str], int],
        limit: int,
    ) -> List:
        pool: List[_IndexedEntry] = []
        seen_ids = set()

        def _accepts(item: _IndexedEntry) -> bool:
            if fav_only:
                return item.fav_key in favs
            if presets_only:
                return bool(item.presets_lower)
            if allowed_types is not None and item.asset_type not in allowed_types:
                return False
            return True

        for rk in recent_list:
            for item in self._by_fav_key.get(rk, ()):
                iid = id(item)
                if iid not in seen_ids and _accepts(item):
                    seen_ids.add(iid)
                    pool.append(item)

        if favs:
            for fk in favs:
                for item in self._by_fav_key.get(fk, ()):
                    iid = id(item)
                    if iid not in seen_ids and _accepts(item):
                        seen_ids.add(iid)
                        pool.append(item)

        if not fav_only:
            extra_needed = limit
            source_items = self._with_presets if presets_only else self._bucket_for_prefix(None, allowed_types)
            for item in source_items:
                iid = id(item)
                if iid in seen_ids or not _accepts(item):
                    continue
                seen_ids.add(iid)
                pool.append(item)
                extra_needed -= 1
                if extra_needed <= 0:
                    break

        scored = []
        for idx, item in enumerate(pool):
            total = 10.0
            if favs and item.fav_key in favs:
                total += 8.0
            if recent_map:
                rr = recent_map.get(item.fav_key)
                if rr is not None:
                    total += max(1.0, 25.0 - float(rr))
            scored.append((-total, item.name, item.lib_name, idx, item.entry))

        if len(scored) <= limit:
            scored.sort(key=lambda row: (row[0], row[1], row[2], row[3]))
            top = scored
        else:
            top = heapq.nsmallest(limit, scored, key=lambda row: (row[0], row[1], row[2], row[3]))
        return [row[4] for row in top]

    def search(
        self,
        query: str,
        *,
        favorites: Optional[set] = None,
        recent_keys_seq: Optional[Sequence[Tuple[str, str, str]]] = None,
        limit: int = 30,
    ) -> List:
        """Filter, rank, and return top *limit* entries for *query*."""
        if limit <= 0 or not self.items:
            return []

        prefix, tokens = parse_query(query)
        favs = favorites if favorites is not None else ()
        recent_list = recent_keys_seq if recent_keys_seq is not None else _RECENT_KEYS
        recent_map = {k: idx for idx, k in enumerate(recent_list)} if recent_list else {}
        allowed_types = TYPE_PREFIXES.get(prefix) if prefix else None
        fav_only = prefix == 'f'
        presets_only = prefix == 'p'

        if not tokens:
            self._last_query_state = None
            return self._empty_query_search(
                fav_only=fav_only,
                presets_only=presets_only,
                allowed_types=allowed_types,
                favs=favs,
                recent_list=recent_list,
                recent_map=recent_map,
                limit=limit,
            )

        candidates: Tuple[_IndexedEntry, ...] = self._bucket_for_prefix(prefix, allowed_types)
        last_state = self._last_query_state
        if last_state is not None:
            prev_prefix, prev_tokens, prev_items = last_state
            if (
                prev_prefix == prefix
                and prev_tokens
                and len(tokens) >= len(prev_tokens)
                and not (fav_only and len(prev_items) == 0)
            ):
                if all(any(pt in t for t in tokens) for pt in prev_tokens):
                    candidates = prev_items

        scored = []
        matched_items: List[_IndexedEntry] = []
        for idx, item in enumerate(candidates):
            if fav_only:
                if item.fav_key not in favs:
                    continue
            elif presets_only:
                if not item.presets_lower:
                    continue
            elif allowed_types is not None and item.asset_type not in allowed_types:
                continue

            haystack = item.haystack
            matched = True
            for tok in tokens:
                if tok not in haystack:
                    matched = False
                    break
            if not matched:
                continue

            total = 0.0
            name = item.name
            name_words = item.name_words
            presets_set = item.presets_set
            presets_lower = item.presets_lower
            presets_words = item.presets_words
            presets_blob = item.presets_blob
            tags_set = item.tags_set
            tags_blob = item.tags_blob
            folder = item.folder
            lib_name = item.lib_name
            atype = item.asset_type
            for tok in tokens:
                best = 0.0
                if presets_only and presets_blob:
                    if tok in presets_set:
                        best = 120.0
                    elif any(p.startswith(tok) for p in presets_lower):
                        best = 90.0
                    elif any(w.startswith(tok) for w in presets_words):
                        best = 75.0
                    elif tok in presets_blob:
                        best = 60.0
                if best == 0.0:
                    if name == tok:
                        best = 120.0
                    elif name.startswith(tok):
                        best = 90.0
                    elif tok in name:
                        best = 50.0
                        for w in name_words:
                            if w.startswith(tok):
                                best = 70.0
                                break
                    elif tok in presets_set:
                        best = 95.0
                    elif presets_lower and any(p.startswith(tok) for p in presets_lower):
                        best = 75.0
                    elif presets_words and any(w.startswith(tok) for w in presets_words):
                        best = 65.0
                    elif presets_blob and tok in presets_blob:
                        best = 55.0
                    elif tok in tags_set:
                        best = 55.0
                    elif tok in tags_blob:
                        best = 35.0
                    elif tok in folder:
                        best = 20.0
                    elif tok in lib_name:
                        best = 15.0
                    elif tok in atype:
                        best = 12.0
                    else:
                        matched = False
                        break
                total += best
            if not matched:
                continue

            matched_items.append(item)
            if favs and item.fav_key in favs:
                total += 8.0
            if recent_map:
                rr = recent_map.get(item.fav_key)
                if rr is not None:
                    total += max(1.0, 25.0 - float(rr))

            scored.append((-total, item.name, item.lib_name, idx, item.entry))

        if not fav_only:
            self._last_query_state = (prefix, tuple(tokens), tuple(matched_items))
        else:
            self._last_query_state = None

        if len(scored) <= limit:
            scored.sort(key=lambda row: (row[0], row[1], row[2], row[3]))
            top = scored
        else:
            top = heapq.nsmallest(limit, scored, key=lambda row: (row[0], row[1], row[2], row[3]))
        return [row[4] for row in top]


def get_search_index(
    entries: Sequence,
    tag_lookup: Optional[Dict[str, Iterable[str]]] = None,
    *,
    tag_revision: int = 0,
) -> SearchIndex:
    """Return a cached SearchIndex when *entries*, *tag_lookup*, and presets are unchanged."""
    global _INDEX_CACHE_SIG, _INDEX_CACHE_OBJ
    from . import preset_index

    n = len(entries) if entries is not None else 0
    sig = (
        id(entries),
        n,
        id(entries[0]) if n else 0,
        id(entries[-1]) if n else 0,
        id(tag_lookup),
        len(tag_lookup) if tag_lookup else 0,
        tag_revision,
        preset_index.preset_index_revision(),
    )
    if _INDEX_CACHE_OBJ is not None and _INDEX_CACHE_SIG == sig:
        return _INDEX_CACHE_OBJ
    idx = SearchIndex(entries, tag_lookup=tag_lookup)
    _INDEX_CACHE_SIG = sig
    _INDEX_CACHE_OBJ = idx
    return idx


def score_entry(
    entry,
    tokens: Sequence[str],
    tags_for_entry: Iterable[str] = (),
    recent_rank: Optional[int] = None,
    is_favorite: bool = False,
) -> Optional[float]:
    """Return relevance score for *entry* against *tokens*, or None if excluded."""
    asset_type = (getattr(entry, 'asset_type', '') or '').casefold()
    if asset_type == 'folder':
        return None

    name = (getattr(entry, 'name', '') or '').casefold()
    name_words = [w for w in _TOKEN_SPLIT_RE.split(name) if w]
    tags = [str(t).casefold() for t in (tags_for_entry or ())]
    folder = (getattr(entry, 'folder_path', '') or '').replace('\\', '/').casefold()
    lib_obj = getattr(entry, 'library', None)
    lib_name = (getattr(lib_obj, 'name', '') or '').casefold()

    total = 0.0
    if not tokens:
        total = 10.0
    else:
        for tok in tokens:
            if name == tok:
                best = 120.0
            elif name.startswith(tok):
                best = 90.0
            elif any(w.startswith(tok) for w in name_words):
                best = 70.0
            elif tok in name:
                best = 50.0
            elif any(t == tok for t in tags):
                best = 55.0
            elif any(tok in t for t in tags):
                best = 35.0
            elif tok in folder:
                best = 20.0
            elif tok in lib_name:
                best = 15.0
            elif tok in asset_type:
                best = 12.0
            else:
                return None
            total += best

    if is_favorite:
        total += 8.0
    if recent_rank is not None:
        total += max(1.0, 25.0 - float(recent_rank))
    return total


def search_entries(
    entries: Iterable,
    query: str,
    *,
    tag_lookup: Optional[Dict[str, Iterable[str]]] = None,
    favorites: Optional[set] = None,
    recent_keys_seq: Optional[Sequence[Tuple[str, str, str]]] = None,
    limit: int = 30,
    index: Optional[SearchIndex] = None,
) -> List:
    """Filter, rank, and slice *entries* for *query*."""
    idx = index if index is not None else SearchIndex(entries, tag_lookup=tag_lookup)
    return idx.search(
        query,
        favorites=favorites,
        recent_keys_seq=recent_keys_seq,
        limit=limit,
    )


@dataclass(frozen=True)
class VariantOption:
    label: str
    subtitle: str
    entry: object
    preview_path: str = ''
    kind: str = ''


@dataclass(frozen=True)
class SearchResultRow:
    entry: object
    title: str
    subtitle: str
    preview_path: str = ''
    is_variant: bool = False
    parent_entry: object = None


def _clone_entry_with_metadata(entry, updates: dict):
    clone = copy.copy(entry)
    meta = dict(getattr(entry, 'metadata', None) or {})
    meta.update(updates)
    clone.metadata = meta
    return clone


def _pbr_preview_for_resolution(channels: dict, res_lbl: str, fallback: str) -> str:
    if isinstance(channels, dict):
        first_p = ''
        for ch, rmap in channels.items():
            if not isinstance(rmap, dict) or res_lbl not in rmap:
                continue
            p = rmap[res_lbl]
            if not first_p and p:
                first_p = p
            if str(ch).lower() in ('basecolor', 'albedo', 'diffuse', 'color') and p:
                return p
        if first_p:
            return first_p
    return fallback


def variants_for_entry(
    entry,
    *,
    include_presets: bool = True,
    preset_cache: Optional[dict] = None,
) -> List[VariantOption]:
    """Return selectable child variant options for a multi-variant *entry*."""
    if entry is None:
        return []
    md = getattr(entry, 'metadata', None) or {}
    atype = (getattr(entry, 'asset_type', '') or '').casefold()
    base_preview = getattr(entry, 'preview_path', '') or ''
    options: List[VariantOption] = []

    hdri_versions = md.get('hdri_versions') or ()
    vars_list = md.get('vars') or ()
    usd_vars = md.get('usd_vars') or ()
    resolutions = md.get('resolutions') or ()

    if atype == 'hdri' and len(hdri_versions) >= 2:
        for i, ver in enumerate(hdri_versions):
            if not isinstance(ver, dict):
                continue
            label = str(ver.get('label') or ver.get('resolution') or f'Version {i + 1}')
            updates = {'selected_resolution': label}
            if ver.get('file'):
                updates['file'] = ver['file']
            clone = _clone_entry_with_metadata(entry, updates)
            options.append(VariantOption(
                label=label,
                subtitle='HDRI Version',
                entry=clone,
                preview_path=ver.get('preview') or base_preview,
                kind='hdri_version',
            ))
    elif len(vars_list) >= 2:
        for i, var in enumerate(vars_list):
            if not isinstance(var, dict):
                continue
            var_id = var.get('var', i + 1)
            label = f'Var {var_id}'
            clone = _clone_entry_with_metadata(entry, {'vars': [var]})
            options.append(VariantOption(
                label=label,
                subtitle='Geometry Variant',
                entry=clone,
                preview_path=var.get('preview') or base_preview,
                kind='var',
            ))
    elif len(usd_vars) >= 2:
        for i, var in enumerate(usd_vars):
            if not isinstance(var, dict):
                continue
            var_id = var.get('var', i + 1)
            label = f'Var {var_id}'
            clone = _clone_entry_with_metadata(entry, {'usd_vars': [var]})
            options.append(VariantOption(
                label=label,
                subtitle='USD Variant',
                entry=clone,
                preview_path=var.get('preview') or base_preview,
                kind='usd_var',
            ))
    elif atype != 'hdri' and len(resolutions) >= 2 and (md.get('channels') or md.get('mat_channels')):
        channels = md.get('channels') or {}
        for res_lbl in resolutions:
            label = str(res_lbl)
            clone = _clone_entry_with_metadata(entry, {'selected_resolution': label})
            preview = _pbr_preview_for_resolution(channels, label, base_preview) if atype == 'pbr' else base_preview
            options.append(VariantOption(
                label=label,
                subtitle='Resolution Variant',
                entry=clone,
                preview_path=preview,
                kind='resolution',
            ))

    if include_presets and atype not in (
        'folder', 'palette', 'hdri', 'texture', 'pbr', 'font', 'vector', 'ies', 'audio'
    ):
        try:
            from . import preset_index

            if preset_cache is not None:
                try:
                    from .asset_loader import preset_key_path
                    key_path = preset_key_path(entry)
                except Exception:
                    fp = md.get('file', '')
                    key_path = os.path.normpath(fp) if fp else ''
                if key_path and key_path in preset_cache:
                    presets = preset_cache[key_path]
                else:
                    presets = preset_index.presets_for_entry(entry)
                    if key_path:
                        preset_cache[key_path] = presets
            else:
                presets = preset_index.presets_for_entry(entry)
            for p in presets or ():
                if not isinstance(p, dict):
                    continue
                pname = str(p.get('name') or '')
                if not pname:
                    continue
                clone = _clone_entry_with_metadata(entry, {'selected_preset': pname})
                options.append(VariantOption(
                    label=pname,
                    subtitle='Preset',
                    entry=clone,
                    preview_path=base_preview,
                    kind='preset',
                ))
        except Exception:
            pass

    return options


def expand_results_with_variants(
    matches: Sequence,
    search_index: SearchIndex,
    *,
    include_presets: bool = True,
    preset_cache: Optional[dict] = None,
    query: str = '',
) -> List[SearchResultRow]:
    """Expand matched entries with their selectable child variants right underneath."""
    prefix, tokens = parse_query(query)
    presets_only = prefix == 'p'
    rows: List[SearchResultRow] = []
    for entry in matches or ():
        rows.append(SearchResultRow(
            entry=entry,
            title=getattr(entry, 'name', '') or '',
            subtitle=search_index.subtitle_for(entry),
            preview_path=getattr(entry, 'preview_path', '') or '',
            is_variant=False,
            parent_entry=None,
        ))
        opts = variants_for_entry(
            entry,
            include_presets=include_presets,
            preset_cache=preset_cache,
        )
        if opts and (presets_only or tokens):
            def _opt_rank(opt: VariantOption) -> Tuple[int, int]:
                if opt.kind != 'preset':
                    return (2 if presets_only else 1, 0)
                lbl = opt.label.casefold()
                if tokens and any(t in lbl for t in tokens):
                    return (0, 0)
                if presets_only:
                    return (0, 1)
                return (1, 1)
            opts = sorted(opts, key=_opt_rank)
        for var_opt in opts:
            rows.append(SearchResultRow(
                entry=var_opt.entry,
                title=var_opt.label,
                subtitle=var_opt.subtitle,
                preview_path=var_opt.preview_path,
                is_variant=True,
                parent_entry=entry,
            ))
    return rows


def _package_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _load_config_dict() -> dict:
    cfg_path = os.path.join(_package_root(), 'user_libraries.json')
    try:
        if os.path.isfile(cfg_path):
            with open(cfg_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _extract_panel_tags(panel_content) -> Dict[str, Iterable[str]]:
    # Prefer the in-memory TagIndex custom map to avoid synchronous SQLite reads
    # every time the Quick Search popup opens.
    tag_index = getattr(panel_content, '_tag_index', None)
    custom = getattr(tag_index, 'custom', None)
    if isinstance(custom, dict):
        return custom
    store = getattr(panel_content, '_tag_store', None)
    if store is None:
        return {}
    try:
        return store.assignments()
    except Exception:
        return {}


def _safe_mtime(path: str) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return -1.0


def _cold_cache_signature(pkg_root: str, scan_dir: str) -> tuple:
    cfg_mtime = _safe_mtime(os.path.join(pkg_root, 'user_libraries.json'))
    fav_mtime = _safe_mtime(os.path.join(pkg_root, 'favorites.json'))
    tag_mtime = _safe_mtime(os.path.join(pkg_root, 'asset_tags.sqlite3'))
    scan_dir_mtime = _safe_mtime(scan_dir)
    scan_files = ()
    try:
        if os.path.isdir(scan_dir):
            scan_files = tuple(sorted(
                (entry.name, entry.stat().st_mtime)
                for entry in os.scandir(scan_dir)
                if entry.name.endswith('.json')
            ))
    except OSError:
        scan_files = ()
    return (cfg_mtime, fav_mtime, tag_mtime, scan_dir_mtime, scan_files)


def collect_available_entries():
    """Return (entries, panel_content, favorites, tag_lookup) without forcing a disk scan."""
    global _COLD_CACHE_SIG, _COLD_CACHE_DATA
    panel_content = None
    try:
        import hou
        shell = getattr(hou.session, 'soul_asset_browser_panel', None)
        panel_content = getattr(shell, '_content', None)
    except Exception:
        panel_content = None

    if panel_content is not None and getattr(panel_content, '_all_entries', None):
        return (
            panel_content._all_entries,
            panel_content,
            set(getattr(panel_content, '_favorites', ())),
            _extract_panel_tags(panel_content),
        )

    # Panel hasn't been opened yet or scan is still running — read disk scan
    # caches fast (no _dir_fingerprint walk) and memoize by file mtimes.
    pkg_root = _package_root()
    env_base = ''
    try:
        import hou
        env_base = hou.getenv('SOUL_ASSET_BROWSER') or ''
    except Exception:
        env_base = ''
    if not env_base:
        env_base = os.environ.get('SOUL_ASSET_BROWSER', '')
    scan_dir = os.path.join(env_base or pkg_root, 'cache', 'scan')
    sig = _cold_cache_signature(pkg_root, scan_dir)
    if _COLD_CACHE_DATA is not None and _COLD_CACHE_SIG == sig:
        entries, favs, tag_lookup = _COLD_CACHE_DATA
        return entries, panel_content, favs, tag_lookup

    from . import library_paths, machine_config
    from .libraries.generic import GenericLibraryProvider
    from .scan_cache import load_scan_cache_fast
    from .tag_index import TagStore

    mcfg = machine_config.load()
    machine_config.apply_env(mcfg)
    disabled = set(machine_config.disabled_names(mcfg))
    cfg = _load_config_dict()
    prefer_16bit = bool(cfg.get('prefer_16bit_textures', False))
    numbered_default = cfg.get('numbered_files_default', 'auto')

    entries = []
    for lib in cfg.get('libraries', []) or []:
        lib_name = lib.get('name', '')
        if lib_name in disabled:
            continue
        lib_path = library_paths.root(lib, mcfg)
        if not lib_path:
            continue
        if not lib_name:
            lib_name = os.path.basename(lib_path)
        skip = machine_config.skipped_dirs(lib_name, mcfg)
        provider = GenericLibraryProvider(
            lib_name,
            lib_path,
            read_only=bool(lib.get('read_only', False)),
            ignore_patterns=lib.get('ignore', ''),
            ignore_dir_patterns=lib.get('ignore_dirs', ''),
            prefer_16bit=prefer_16bit,
            numbered_files=lib.get('numbered_files') or {},
            default_numbered_mode=numbered_default,
            skip_dirs=skip,
        )
        provider.synced_cache_mode = bool(lib.get('synced_cache_mode', False))
        cached = load_scan_cache_fast(provider, scan_dir)
        if cached:
            entries.extend(cached)

    favs = load_favorites(os.path.join(pkg_root, 'favorites.json'))
    tag_lookup: Dict[str, Iterable[str]] = {}
    tag_db = os.path.join(pkg_root, 'asset_tags.sqlite3')
    if os.path.isfile(tag_db):
        try:
            tag_lookup = TagStore(tag_db).assignments()
        except Exception:
            tag_lookup = {}

    _COLD_CACHE_SIG = sig
    _COLD_CACHE_DATA = (entries, favs, tag_lookup)
    return entries, panel_content, favs, tag_lookup


def _target_network_editor():
    import hou

    desktop = hou.ui.curDesktop()
    if desktop is None:
        return None
    pane = desktop.paneTabUnderCursor()
    if pane is not None and pane.type() == hou.paneTabType.NetworkEditor:
        return pane
    return desktop.paneTabOfType(hou.paneTabType.NetworkEditor)


def _standalone_loader():
    from .asset_loader import AssetLoader, _DEFAULT_IMPORT_SETTINGS
    from .renderers.karma import KarmaBuilder
    from . import library_paths, machine_config

    machine_config.apply_env(machine_config.load())
    cfg = _load_config_dict()
    loader = AssetLoader()
    loader.register_renderer(KarmaBuilder())
    prefs = dict(_DEFAULT_IMPORT_SETTINGS)
    prefs.update(cfg)
    loader.configure(prefs)
    libs = cfg.get('libraries', []) or []
    if libs:
        loader.set_path_roots(library_paths.path_roots(libs))
    return loader, cfg


def import_entry_interactive(entry, panel_content=None) -> bool:
    """Prompt interactive node placement in the active Network Editor and import *entry*."""
    global _PLACING
    if entry is None or _PLACING:
        return False

    import hou

    _PLACING = True
    try:
        pane = _target_network_editor()
        pos = None
        if pane is not None:
            try:
                pane.setIsCurrentTab()
            except Exception:
                pass
            try:
                if not pane.listMode():
                    pos = pane.selectPosition()
                    if pos is None:
                        return False
            except (hou.OperationInterrupted, KeyboardInterrupt):
                return False

        if panel_content is not None:
            loader = panel_content._loader
            renderer = getattr(panel_content, '_default_renderer', 'Karma') or 'Karma'
            use_abs = bool(getattr(panel_content, '_use_absolute_paths', False))
            if not loader.ensure_local([entry]):
                return False
        else:
            loader, cfg = _standalone_loader()
            renderer = cfg.get('default_renderer', 'Karma') or 'Karma'
            use_abs = bool(cfg.get('use_absolute_paths', False))
            if not loader.ensure_local([entry]):
                return False

        loader.set_drop_net_pos(pane, pos)
        try:
            with hou.undos.group('SoulAssetLib: Quick Place'):
                loader.begin_batch()
                try:
                    if panel_content is not None and hasattr(panel_content, '_load_guarded'):
                        panel_content._load_guarded(
                            [entry.name],
                            lambda: loader.load(entry, renderer, use_absolute=use_abs),
                        )
                    else:
                        loader.load(entry, renderer, use_absolute=use_abs)
                finally:
                    loader.end_batch()
        finally:
            loader.set_drop_net_pos(None, None)

        if panel_content is not None:
            for fn_name, args in (
                ('_show_import_notes', ()),
                ('_refresh_sync_after_load', ([entry],)),
            ):
                fn = getattr(panel_content, fn_name, None)
                if callable(fn):
                    try:
                        fn(*args)
                    except Exception:
                        pass
            pop_err = getattr(loader, 'pop_renderer_unavailable', None)
            warn_err = getattr(panel_content, '_warn_renderer_unavailable', None)
            if callable(pop_err) and callable(warn_err):
                try:
                    err = pop_err()
                    if err:
                        warn_err(err)
                except Exception:
                    pass

        record_recent_entry(entry)
        return True
    finally:
        _PLACING = False


# ---------------------------------------------------------------------------
# Frameless Qt Quick-Search Popup
# ---------------------------------------------------------------------------

def _is_qt_valid(obj) -> bool:
    if obj is None:
        return False
    try:
        from shiboken6 import isValid
        return bool(isValid(obj))
    except ImportError:
        try:
            from shiboken2 import isValid
            return bool(isValid(obj))
        except ImportError:
            return True


def close_quick_search() -> bool:
    """Close the active Quick Search popup if open. Returns True if closed."""
    global _ACTIVE_DIALOG
    dlg = _ACTIVE_DIALOG
    if dlg is None:
        return False
    if not _is_qt_valid(dlg):
        _ACTIVE_DIALOG = None
        return False
    try:
        was_visible = bool(dlg.isVisible())
        if was_visible:
            dlg.close()
        _ACTIVE_DIALOG = None
        return was_visible
    except Exception:
        _ACTIVE_DIALOG = None
        return False


def _cache_root(panel_content) -> str:
    if panel_content is not None:
        val = getattr(panel_content, '_thumbnail_cache_path', '') or ''
        if val:
            return val
    cfg = _load_config_dict()
    val = cfg.get('thumbnail_cache_path', '') or ''
    if val:
        return val
    env = os.environ.get('SOUL_ASSET_BROWSER_CACHE', '')
    if env:
        return env
    return os.path.join(_package_root(), 'cache', 'thumbnails')


def _put_icon_cache(key: str, icon) -> None:
    _ICON_CACHE[key] = icon
    _ICON_CACHE.move_to_end(key)
    while len(_ICON_CACHE) > _MAX_ICON_CACHE:
        _ICON_CACHE.popitem(last=False)


def _get_icon_cache(key: str):
    icon = _ICON_CACHE.get(key)
    if icon is not None:
        _ICON_CACHE.move_to_end(key)
    return icon


def _put_missing_icon_cache(key: str) -> None:
    _MISSING_ICON_CACHE[key] = None
    _MISSING_ICON_CACHE.move_to_end(key)
    while len(_MISSING_ICON_CACHE) > _MAX_MISSING_ICON_CACHE:
        _MISSING_ICON_CACHE.popitem(last=False)


def _is_missing_icon_cached(key: str) -> bool:
    if key in _MISSING_ICON_CACHE:
        _MISSING_ICON_CACHE.move_to_end(key)
        return True
    return False


def _decode_scaled_qimage(preview_path: str, cache_root: str, decode_px: int, keep_ar, qimage_reader_cls):
    """Decode *preview_path* (or its cached thumbnail) into a scaled QImage off the GUI thread."""
    from .thumbnail_cache import cached_thumb_if_valid

    cached = cached_thumb_if_valid(preview_path, cache_root)
    path = cached or (preview_path if os.path.isfile(preview_path) else '')
    if not path:
        return None
    reader = qimage_reader_cls(path)
    orig = reader.size()
    if orig.isValid() and (orig.width() > decode_px or orig.height() > decode_px):
        reader.setScaledSize(orig.scaled(decode_px, decode_px, keep_ar))
    img = reader.read()
    if img.isNull():
        return None
    return img


def show_quick_search() -> None:
    """Toggle/open the Quick-Search Assets popup near the cursor."""
    global _ACTIVE_DIALOG

    try:
        from PySide6.QtCore import Qt, QEvent, QSize, QTimer
        from PySide6.QtGui import QColor, QCursor, QIcon, QImageReader, QPainter, QPen, QPixmap
        from PySide6.QtWidgets import (
            QApplication, QDialog, QHBoxLayout, QLabel, QLineEdit,
            QListWidget, QListWidgetItem, QPushButton, QStyleOptionViewItem,
            QStyledItemDelegate, QVBoxLayout, QWidget,
        )
        pyside6 = True
    except ImportError:
        from PySide2.QtCore import Qt, QEvent, QSize, QTimer
        from PySide2.QtGui import QColor, QCursor, QIcon, QImageReader, QPainter, QPen, QPixmap
        from PySide2.QtWidgets import (
            QApplication, QDialog, QHBoxLayout, QLabel, QLineEdit,
            QListWidget, QListWidgetItem, QPushButton, QStyleOptionViewItem,
            QStyledItemDelegate, QVBoxLayout, QWidget,
        )
        pyside6 = False

    if close_quick_search():
        return

    from .theme import theme

    entries, panel_content, favorites, tag_lookup = collect_available_entries()
    search_index = get_search_index(entries, tag_lookup=tag_lookup)
    cache_root = _cache_root(panel_content)

    _POPUP = Qt.WindowType.Popup if pyside6 else Qt.Popup
    _FRAMELESS = Qt.WindowType.FramelessWindowHint if pyside6 else Qt.FramelessWindowHint
    _SC_OVR = QEvent.Type.ShortcutOverride if pyside6 else QEvent.ShortcutOverride
    _KEY_PRESS = QEvent.Type.KeyPress if pyside6 else QEvent.KeyPress
    _RET = Qt.Key.Key_Return if pyside6 else Qt.Key_Return
    _ENT = Qt.Key.Key_Enter if pyside6 else Qt.Key_Enter
    _ESC = Qt.Key.Key_Escape if pyside6 else Qt.Key_Escape
    _UP = Qt.Key.Key_Up if pyside6 else Qt.Key_Up
    _DOWN = Qt.Key.Key_Down if pyside6 else Qt.Key_Down
    _TAB = Qt.Key.Key_Tab if pyside6 else Qt.Key_Tab
    _BACKTAB = Qt.Key.Key_Backtab if pyside6 else Qt.Key_Backtab
    _PGUP = Qt.Key.Key_PageUp if pyside6 else Qt.Key_PageUp
    _PGDOWN = Qt.Key.Key_PageDown if pyside6 else Qt.Key_PageDown
    _CTRL = Qt.KeyboardModifier.ControlModifier if pyside6 else Qt.ControlModifier
    _ROLE_ENTRY = Qt.ItemDataRole.UserRole.value if pyside6 else Qt.UserRole
    _ROLE_IS_VARIANT = _ROLE_ENTRY + 1
    _ROLE_IS_LAST_VARIANT = _ROLE_ENTRY + 2
    _NO_SCROLL_H = Qt.ScrollBarPolicy.ScrollBarAlwaysOff if pyside6 else Qt.ScrollBarAlwaysOff
    _HAND = Qt.CursorShape.PointingHandCursor if pyside6 else Qt.PointingHandCursor
    _KEEP_AR = Qt.AspectRatioMode.KeepAspectRatio if pyside6 else Qt.KeepAspectRatio
    _EMPTY_ICON = QIcon()
    _ICON_DECODE_PX = 48

    def _hou_parent():
        try:
            import hou
            if hou.isUIAvailable():
                return hou.qt.mainWindow()
        except Exception:
            pass
        return None

    class _QuickSearchItemDelegate(QStyledItemDelegate):
        _INDENT = 24

        def paint(self, painter, option, index):
            if not index.data(_ROLE_IS_VARIANT):
                super().paint(painter, option, index)
                return

            r = option.rect
            cx = r.left() + 12
            cy = r.center().y()
            is_last = bool(index.data(_ROLE_IS_LAST_VARIANT))

            painter.save()
            painter.setPen(QPen(QColor(theme.border_strong), 1))
            painter.drawLine(cx, r.top(), cx, cy if is_last else r.bottom())
            painter.drawLine(cx, cy, r.left() + self._INDENT - 4, cy)
            painter.restore()

            opt = QStyleOptionViewItem(option)
            opt.rect = option.rect.adjusted(self._INDENT, 0, 0, 0)
            opt.decorationSize = QSize(22, 22)
            super().paint(painter, opt, index)

    class QuickSearchDialog(QDialog):
        def __init__(self, parent=None):
            super().__init__(parent)
            self._committed = False
            self._populate_gen = 0
            self._pending_query: Optional[str] = None
            self._icon_queue: queue.SimpleQueue = queue.SimpleQueue()
            self._inflight_icons = 0
            self._preset_cache: dict = {}

            self.setWindowFlags(_POPUP | _FRAMELESS)
            self.setObjectName('SoulQuickSearchPopup')
            self.setMinimumWidth(460)
            self.resize(520, 420)

            self.setStyleSheet(
                f'QDialog#SoulQuickSearchPopup {{'
                f' background: {theme.surface_panel};'
                f' border: 1px solid {theme.border_strong};'
                f' border-radius: {theme.radius_panel};'
                f'}}'
                f'QLineEdit#QuickSearchInput {{'
                f' background: {theme.input_bg};'
                f' color: {theme.text_primary};'
                f' border: 1px solid {theme.accent};'
                f' border-radius: {theme.radius_pill};'
                f' padding: 7px 14px;'
                f' font-size: 13px;'
                f'}}'
                f'QListWidget#QuickSearchList {{'
                f' background: {theme.surface_canvas};'
                f' color: {theme.text_primary};'
                f' border: 1px solid {theme.border_subtle};'
                f' border-radius: {theme.radius_lg};'
                f' outline: none;'
                f'}}'
                f'QListWidget#QuickSearchList::item {{'
                f' padding: 5px 8px;'
                f' border-radius: {theme.radius_sm};'
                f'}}'
                f'QListWidget#QuickSearchList::item:selected {{'
                f' background: {theme.accent_soft};'
                f' color: {theme.text_on_accent_soft};'
                f' border: 1px solid {theme.accent_border_soft};'
                f'}}'
                f'QListWidget#QuickSearchList::item:hover:!selected {{'
                f' background: {theme.surface_elevated};'
                f'}}'
            )

            self._search_timer = QTimer(self)
            self._search_timer.setSingleShot(True)
            self._search_timer.setInterval(_SEARCH_DEBOUNCE_MS)
            self._search_timer.timeout.connect(self._flush_pending_query)

            self._icon_drain_timer = QTimer(self)
            self._icon_drain_timer.setInterval(16)
            self._icon_drain_timer.timeout.connect(self._drain_icon_queue)

            root = QVBoxLayout(self)
            root.setContentsMargins(10, 10, 10, 8)
            root.setSpacing(8)

            top_row = QHBoxLayout()
            top_row.setContentsMargins(0, 0, 0, 0)
            top_row.setSpacing(8)

            self._input = QLineEdit(self)
            self._input.setObjectName('QuickSearchInput')
            self._input.setPlaceholderText(
                'Search assets & presets…  (m: mat  g: geo  h: hdri  t: tex  c: ocl  p: preset  f: fav)'
            )
            self._input.installEventFilter(self)
            self._input.textChanged.connect(self._on_text_changed)

            self._count_lbl = QLabel('', self)
            self._count_lbl.setStyleSheet(theme.secondary_label_style())

            top_row.addWidget(self._input, 1)
            top_row.addWidget(self._count_lbl)
            root.addLayout(top_row)

            self._list = QListWidget(self)
            self._list.setObjectName('QuickSearchList')
            self._list.setHorizontalScrollBarPolicy(_NO_SCROLL_H)
            self._list.setIconSize(QSize(32, 32))
            self._list.setUniformItemSizes(False)
            self._list.setItemDelegate(_QuickSearchItemDelegate(self._list))
            self._list.itemClicked.connect(self._activate_item)
            root.addWidget(self._list, 1)

            footer = QHBoxLayout()
            footer.setContentsMargins(2, 0, 2, 0)
            footer.setSpacing(8)
            hint = QLabel('Enter: Place node   •   Ctrl+Enter: Browse in Panel   •   Esc: Close', self)
            hint.setStyleSheet(theme.secondary_label_style())

            browse_btn = QPushButton('Open in Browser', self)
            browse_btn.setAutoDefault(False)
            browse_btn.setDefault(False)
            browse_btn.setCursor(_HAND)
            browse_btn.setStyleSheet(theme.contrast_btn_style())
            browse_btn.clicked.connect(self._open_in_browser)

            footer.addWidget(hint, 1)
            footer.addWidget(browse_btn)
            root.addLayout(footer)

            self._populate('')

        def _on_text_changed(self, text: str) -> None:
            self._pending_query = text
            self._search_timer.start()

        def _flush_pending_query(self) -> None:
            if self._search_timer.isActive():
                self._search_timer.stop()
            if self._pending_query is not None:
                q = self._pending_query
                self._pending_query = None
                self._populate(q)

        def _submit_icon_job(self, gen: int, row_indices: List[int], pp: str) -> None:
            q = self._icon_queue

            def _job():
                img = None
                try:
                    img = _decode_scaled_qimage(pp, cache_root, _ICON_DECODE_PX, _KEEP_AR, QImageReader)
                except Exception:
                    img = None
                q.put((gen, row_indices, pp, img))

            self._inflight_icons += 1
            _get_icon_executor().submit(_job)

        def _populate(self, query: str) -> None:
            self._populate_gen += 1
            gen = self._populate_gen
            self._inflight_icons = 0
            while True:
                try:
                    self._icon_queue.get_nowait()
                except queue.Empty:
                    break

            matches = search_index.search(
                query,
                favorites=favorites,
                limit=30,
            )
            rows = expand_results_with_variants(
                matches,
                search_index,
                include_presets=True,
                preset_cache=self._preset_cache,
                query=query,
            )
            if not search_index:
                self._count_lbl.setText('No cached assets')
            else:
                self._count_lbl.setText(f'{len(matches)} of {len(search_index)}')

            prefix, tokens = parse_query(query)
            selected_row = 0
            if rows and (prefix == 'p' or tokens):
                first_row = rows[0]
                parent_name = (first_row.title or '').casefold()
                parent_matches = bool(tokens) and all(t in parent_name for t in tokens)
                if prefix == 'p' or (tokens and not parent_matches):
                    for r_idx in range(1, len(rows)):
                        r = rows[r_idx]
                        if not r.is_variant:
                            break
                        if r.subtitle == 'Preset' and (
                            not tokens or any(t in (r.title or '').casefold() for t in tokens)
                        ):
                            selected_row = r_idx
                            break

            pending_by_path: Dict[str, List[int]] = {}
            self._list.setUpdatesEnabled(False)
            try:
                self._list.clear()
                total_rows = len(rows)
                for row_idx, row in enumerate(rows):
                    pp = row.preview_path or ''
                    icon = _get_icon_cache(pp) if pp else None
                    if icon is None:
                        icon = _EMPTY_ICON
                        if pp and not _is_missing_icon_cached(pp):
                            pending_by_path.setdefault(pp, []).append(row_idx)
                    item = QListWidgetItem(
                        icon,
                        f'{row.title}\n{row.subtitle}',
                    )
                    item.setSizeHint(QSize(0, 40 if row.is_variant else 44))
                    item.setData(_ROLE_ENTRY, row.entry)
                    item.setData(_ROLE_IS_VARIANT, row.is_variant)
                    is_last = row.is_variant and (
                        row_idx + 1 >= total_rows or not rows[row_idx + 1].is_variant
                    )
                    item.setData(_ROLE_IS_LAST_VARIANT, is_last)
                    self._list.addItem(item)

                if self._list.count() > 0:
                    self._list.setCurrentRow(selected_row)
                    if selected_row == 0:
                        self._list.scrollToTop()
            finally:
                self._list.setUpdatesEnabled(True)

            if pending_by_path:
                for pp, row_indices in pending_by_path.items():
                    self._submit_icon_job(gen, row_indices, pp)
                if not self._icon_drain_timer.isActive():
                    self._icon_drain_timer.start()
            elif self._icon_drain_timer.isActive():
                self._icon_drain_timer.stop()

        def _drain_icon_queue(self) -> None:
            if not self.isVisible():
                self._icon_drain_timer.stop()
                return
            applied = 0
            while applied < 12:
                try:
                    gen, row_indices, pp, img = self._icon_queue.get_nowait()
                except queue.Empty:
                    break
                if gen != self._populate_gen:
                    continue
                self._inflight_icons = max(0, self._inflight_icons - 1)
                if img is None:
                    _put_missing_icon_cache(pp)
                    continue
                icon = _get_icon_cache(pp)
                if icon is None:
                    pm = QPixmap.fromImage(img)
                    if pm.isNull():
                        _put_missing_icon_cache(pp)
                        continue
                    icon = QIcon(pm)
                    _put_icon_cache(pp, icon)
                for row_idx in row_indices:
                    item = self._list.item(row_idx)
                    if item is not None:
                        item.setIcon(icon)
                applied += 1
            if self._inflight_icons <= 0 and self._icon_queue.empty():
                self._icon_drain_timer.stop()

        def _selected_entry(self):
            self._flush_pending_query()
            item = self._list.currentItem()
            if item is None:
                return None
            return item.data(_ROLE_ENTRY)

        def _activate_item(self, item) -> None:
            if item is None:
                return
            entry = item.data(_ROLE_ENTRY)
            self._place_entry(entry)

        def _place_entry(self, entry) -> None:
            if entry is None or self._committed:
                return
            self._committed = True
            self.close()
            QTimer.singleShot(
                0,
                lambda e=entry, pc=panel_content: import_entry_interactive(e, panel_content=pc),
            )

        def _open_in_browser(self) -> None:
            if self._committed:
                return
            self._committed = True
            query = self._input.text().strip()
            self.close()
            from .pane_toggle import focus_asset_browser
            QTimer.singleShot(0, lambda q=(query or None): focus_asset_browser(search_text=q))

        def _move_selection(self, delta: int) -> None:
            self._flush_pending_query()
            count = self._list.count()
            if count <= 0:
                return
            row = self._list.currentRow()
            if row < 0:
                new_row = 0
            else:
                new_row = max(0, min(count - 1, row + delta))
            self._list.setCurrentRow(new_row)

        def _teardown(self) -> None:
            global _ACTIVE_DIALOG
            self._populate_gen += 1
            self._inflight_icons = 0
            while True:
                try:
                    self._icon_queue.get_nowait()
                except queue.Empty:
                    break
            if self._icon_drain_timer.isActive():
                self._icon_drain_timer.stop()
            if self._search_timer.isActive():
                self._search_timer.stop()
            if _ACTIVE_DIALOG is self:
                _ACTIVE_DIALOG = None

        def hideEvent(self, ev):
            self._teardown()
            super().hideEvent(ev)

        def closeEvent(self, ev):
            self._teardown()
            super().closeEvent(ev)

        def eventFilter(self, obj, ev):
            if obj is self._input:
                etype = ev.type()
                if etype == _SC_OVR and ev.key() in (_RET, _ENT, _ESC, _UP, _DOWN, _PGUP, _PGDOWN, _TAB, _BACKTAB):
                    ev.accept()
                    return True
                if etype == _KEY_PRESS:
                    key = ev.key()
                    if key == _ESC:
                        self.close()
                        return True
                    if key in (_UP, _BACKTAB):
                        self._move_selection(-1)
                        return True
                    if key in (_DOWN, _TAB):
                        self._move_selection(1)
                        return True
                    if key == _PGUP:
                        self._move_selection(-6)
                        return True
                    if key == _PGDOWN:
                        self._move_selection(6)
                        return True
                    if key in (_RET, _ENT):
                        if ev.isAutoRepeat():
                            return True
                        if ev.modifiers() & _CTRL:
                            self._open_in_browser()
                        else:
                            self._place_entry(self._selected_entry())
                        return True
            return super().eventFilter(obj, ev)

        def place_near_cursor(self) -> None:
            pos = QCursor.pos()
            screen = QApplication.screenAt(pos) or QApplication.primaryScreen()
            if screen is not None:
                avail = screen.availableGeometry()
                w, h = self.width(), self.height()
                x = max(avail.left() + 8, min(pos.x() - w // 2, avail.right() - w - 8))
                y = max(avail.top() + 8, min(pos.y() - 28, avail.bottom() - h - 8))
                self.move(x, y)

    dlg = QuickSearchDialog(_hou_parent())
    _ACTIVE_DIALOG = dlg
    dlg.place_near_cursor()
    dlg.show()
    dlg.raise_()
    dlg.activateWindow()
    dlg._input.setFocus()
    if panel_content is None:
        def _maybe_warm_docked_panel():
            try:
                from .pane_toggle import ensure_docked_panel_started
                ensure_docked_panel_started()
            except Exception:
                pass
        QTimer.singleShot(50, _maybe_warm_docked_panel)

"""KitBash3D Cargo reader — claims the current Cargo app's native library
layout: ``kits/<pack>/<uuid>/{geometries,materials,primaries,textures}``
(distinct from the old flat bgeo bridge export ``kb3d_cargo_bridge.py``
handles, and from the native FBX pack layout ``kb3d.py`` handles).

Each ``primaries/<KitGroup>_grp.usd`` is a fully self-contained, portable USD
asset: it references its part geometries (``../geometries/*.usd``) and
already carries real ``material:binding:full``/``:preview`` relationships
resolved via a native ``shading`` variant set — verified live against the
real library (KitBash3D's own generated USD, not SoulAssetLib's code). The existing
generic ``.usd`` import path (both OBJ/SOP's ``usdimport``+``unpackusd`` and
Solaris's ``reference``/``sublayer`` in ``_load_model_lop``) already handles
a file like this with no changes — this reader only needs to enumerate and
name the entries, no texture/material grouping of its own.

A ``*_grp.EXT.usd`` sidecar (e.g. ``_grp.jpg2k.usd``) is a thin variant
override, not a standalone asset — only the bare ``*_grp.usd`` is emitted.

Cargo claims at the PACK folder level (``kits/<pack>``), not per version-UUID
subfolder, because some packs carry more than one UUID subfolder from
separate Cargo download/update events, and a kit-group name can collide
between them with genuinely different content. No local metadata reliably
says which UUID is "current", so on a collision both are emitted, suffixed
by a short UUID tag, rather than silently guessing a winner.

Most of this tree is ENCRYPTED, and that is Cargo working as designed rather
than damage: ``kits/`` is Cargo's private download cache, and the folder meant
for DCCs is the ``kitbash3d_cargo/`` tree Cargo writes when you run "import to
Houdini" (see ``kb3d_cargo_houdini.py``, which claims it and runs first).
Measured on a real 85-pack library: 11,910 of 11,918 ``primaries/*.usd`` carry
a ``\\x02\\x05x`` magic and ~7.6 bits/byte of entropy; only 8 files across 3
packs are real USD.

So an all-encrypted pack returns SUPPRESS rather than ``[]``. Returning ``[]``
left descent open, and the generic grouper then walked in and emitted every
encrypted ``.usd`` as a model — one pack alone produced 354 entries, 334 of
them backed by files that cannot open, each rendering a blank thumbnail and
importing as empty geometry with no error to explain why.
"""
import os
import re

from . import SUPPRESS
from .kb3d import _listing

NAME = 'kb3d_cargo'

_ASSET_REF_RE = re.compile(r'@([^@]+)@')

_PRIMARIES_DIR = 'primaries'
_GEOMETRIES_DIR = 'geometries'


def _is_kit_version_dir(path):
    return (os.path.isdir(os.path.join(path, _PRIMARIES_DIR))
            and os.path.isdir(os.path.join(path, _GEOMETRIES_DIR)))


def _is_readable_usd(path):
    """Cheap plain/binary USD signature check — a file that matches neither
    would otherwise import as empty geometry with no cook error to explain
    why."""
    try:
        with open(path, 'rb') as fh:
            head = fh.read(8)
    except OSError:
        return False
    return head.startswith(b'#usda') or head.startswith(b'PXR-USDC')


def sniff(dirpath, filenames, dirnames=None):
    if dirnames is not None:
        # The walker already separated directories from files. Only child
        # directories can be Cargo versions; never stat every texture file.
        return any(_is_kit_version_dir(os.path.join(dirpath, n)) for n in dirnames)
    try:
        names = os.listdir(dirpath)
    except OSError:
        return False
    return any(_is_kit_version_dir(os.path.join(dirpath, n)) for n in names
               if os.path.isdir(os.path.join(dirpath, n)))


def _kit_names(library, uuid_dir):
    """({kit_key: abs path to its canonical <kit_key>_grp.usd}, candidate count) —
    variant sidecars excluded (a sidecar's stem is '<kit_key>_grp.<variant>',
    which does not end in '_grp'). The count includes unreadable/encrypted
    candidates, so the caller can tell "encrypted Cargo pack" from "USD tree
    that merely looks Cargo-shaped"."""
    prim_dir = os.path.join(uuid_dir, _PRIMARIES_DIR)
    out = {}
    candidates = 0
    names, _dirs = _listing(library, prim_dir)
    for f in names:
        if not f.lower().endswith('.usd'):
            continue
        stem = f[:-len('.usd')]
        if not stem.endswith('_grp'):
            continue
        candidates += 1
        path = os.path.join(prim_dir, f)
        if not _is_readable_usd(path):
            continue
        out[stem[:-len('_grp')]] = path
    return out, candidates


def read(dirpath, filenames, root, library):
    from ..base import AssetEntry

    _files, all_dirs = _listing(library, dirpath)
    uuid_dirs = sorted(n for n in all_dirs
                       if _is_kit_version_dir(os.path.join(dirpath, n)))
    if not uuid_dirs:
        return []

    # name -> [(uuid, path), ...], built across every version folder so a
    # same-name kit-group in two UUID dirs is detected as a collision.
    by_name = {}
    candidates = 0
    for u in uuid_dirs:
        named, n = _kit_names(library, os.path.join(dirpath, u))
        candidates += n
        for name, path in named.items():
            by_name.setdefault(name, []).append((u, path))

    if not by_name:
        # Cargo-named but unreadable = the encrypted cache: claim + prune. No
        # _grp.usd candidates at all = merely Cargo-shaped: leave it unclaimed.
        return SUPPRESS if candidates else []

    pack = os.path.basename(dirpath)
    lib_name = getattr(library, '_name', '')
    product_code = 'Cargo/{}'.format(pack)

    entries = []
    for name, sources in sorted(by_name.items()):
        multi = len(sources) > 1
        for u, path in sources:
            entry_name = '{} ({})'.format(name, u[:8]) if multi else name
            entries.append(AssetEntry(
                name=entry_name,
                asset_type='model',
                folder_path=os.path.join(dirpath, u),
                preview_path=None,
                metadata={
                    'tags':        'model',
                    'library':     lib_name,
                    'productCode': product_code,
                    'file':        path,
                    '_reader':     NAME,
                },
                library=library,
            ))
    return entries


def _all_dependencies(usd_path):
    """Every file *usd_path* transitively depends on — composition arcs
    (references to geometries/materials) AND asset-valued attributes (a
    material's ``asset inputs:file`` texture binding), which are NOT the
    same thing: ``Sdf.Layer.GetExternalReferences()`` only covers the
    former (verified live — it silently omits every texture). Prefers
    ``UsdUtils.ComputeAllDependencies`` — the real USD asset-localization
    API, correct for both plain-text and binary (.usdc) layers — falling
    back to a plain-text regex scan only when ``pxr`` isn't importable
    (e.g. a pure-Python scan outside Houdini); the fallback can't see
    references inside a binary layer or attribute values in general."""
    try:
        from pxr import UsdUtils
    except ImportError:
        return _all_dependencies_text(usd_path)

    layers, assets, _unresolved = UsdUtils.ComputeAllDependencies(usd_path)
    paths = [layer.realPath for layer in layers] + list(assets)
    return {os.path.normpath(p) for p in paths if p and os.path.isfile(p)}


def _all_dependencies_text(usd_path):
    seen = set()
    frontier = [usd_path]
    while frontier:
        current = frontier.pop()
        base_dir = os.path.dirname(current)
        try:
            with open(current, 'r', encoding='utf-8', errors='ignore') as fh:
                text = fh.read()
        except OSError:
            continue
        for m in _ASSET_REF_RE.finditer(text):
            rel = m.group(1)
            if '://' in rel:
                continue
            ref = os.path.normpath(os.path.join(base_dir, rel))
            if ref in seen or not os.path.isfile(ref):
                continue
            seen.add(ref)
            if ref.lower().endswith('.usd'):
                frontier.append(ref)
    return seen


def get_files(entry):
    """The primary ``_grp.usd`` plus every file it transitively depends on
    (geometries, materials, and the textures those materials point to) — a
    synced/on-demand-cached library must pull all of it, or USD composition
    silently resolves to missing/incomplete geometry."""
    meta = entry.metadata or {}
    f = meta.get('file')
    if not f:
        return {}

    deps = _all_dependencies(f) - {os.path.normpath(f)}
    result = {'file': f}
    for i, path in enumerate(sorted(deps)):
        result['dep_{}'.format(i)] = path
    return result

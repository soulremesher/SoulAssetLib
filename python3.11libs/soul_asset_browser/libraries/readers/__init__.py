"""Per-vendor asset readers for the generic library provider.

Each reader is a self-contained, independently DELETABLE module exposing:
    NAME: str
    sniff(dirpath, filenames, dirnames=None) -> bool   # cheap signature test (no file opens; use the walker-provided dirnames over any listdir)
    read(dirpath, filenames, root, library) -> list[AssetEntry]   # [] on malformed → chain falls through
    get_files(entry) -> dict[str, str]         # live re-resolution at load time

``read()`` may also return :data:`SUPPRESS` for a folder it recognises but which
must contribute nothing — distinct from ``[]``, which means "not mine, keep
looking". ``[]`` leaves descent open, so a subtree of files the generic grouper
would misread still floods the library; SUPPRESS claims the folder AND prunes.

Deleting a reader file (vendor takedown) drops it from REGISTRY automatically —
its assets then demote to the generic PBR-grouping fallback instead of breaking.
Order matters: the first reader whose sniff() claims a folder wins.
"""

from ..user import SUPPRESS_SUBTREE as SUPPRESS

REGISTRY = []

# Guarded imports — a missing/removed reader module is skipped, never fatal.
for _modname in ('polyhaven', 'gsg', 'quixel', 'fab', 'kb3d', 'kb3d_cargo_houdini',
                 'kb3d_cargo', 'kb3d_cargo_bridge'):
    try:
        _mod = __import__('soul_asset_browser.libraries.readers.' + _modname,
                          fromlist=[_modname])
    except Exception:
        continue
    if hasattr(_mod, 'sniff') and hasattr(_mod, 'read'):
        REGISTRY.append(_mod)


def reader_by_name(name):
    """Return the registered reader module whose NAME matches, or None
    (e.g. an entry scanned before its reader was deleted)."""
    for mod in REGISTRY:
        if getattr(mod, 'NAME', None) == name:
            return mod
    return None

"""The single typeless library provider.

Walks any folder and, at each directory, runs the deletable-reader chain
(``libraries.readers.REGISTRY``) first; the first reader whose ``sniff()`` claims
the folder and yields entries wins and descent is pruned. Folders no reader
claims fall through to the generic PBR-grouping / single-file / HDRI / palette /
node-tree detection inherited from :class:`UserLibraryProvider`.

Deleting a reader module (vendor takedown) drops it from the registry, so its
assets demote to the generic grouper instead of breaking. Read-only is a
per-library config flag, not a reader or type concern.
"""
import os

from .user import UserLibraryProvider
from . import readers


class GenericLibraryProvider(UserLibraryProvider):
    def __init__(self, name, root, read_only=False,
                 ignore_patterns='', ignore_dir_patterns='', prefer_16bit=False,
                 numbered_files=None, skip_dirs=None, default_numbered_mode='auto'):
        super().__init__(name, root,
                         ignore_patterns=ignore_patterns,
                         ignore_dir_patterns=ignore_dir_patterns,
                         prefer_16bit=prefer_16bit,
                         numbered_files=numbered_files,
                         skip_dirs=skip_dirs,
                         default_numbered_mode=default_numbered_mode)
        self.read_only = bool(read_only)
        self._detection_readers = set()

    def _detect_foreign_assets(self, dirpath, visible_files, product_code, scan_root,
                               dirnames=None):
        for reader in readers.REGISTRY:
            try:
                if not reader.sniff(dirpath, visible_files, dirnames):
                    continue
                got = reader.read(dirpath, visible_files, scan_root, self)
            except Exception:
                continue
            if got:
                self._detection_readers.add(reader.NAME)
                # A SUPPRESS verdict is truthy and flows through to the walker's prune check.
                return got
        return []

    def get_asset_files(self, entry):
        reader_name = (entry.metadata or {}).get('_reader')
        if reader_name:
            reader = readers.reader_by_name(reader_name)
            if reader is not None:
                return reader.get_files(entry)
        return super().get_asset_files(entry)

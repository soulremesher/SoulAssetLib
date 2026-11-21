"""Persistent UUIDs, legacy aliases and conservative same-filesystem move recovery."""
import os
from pathlib import Path
import sqlite3
import uuid
from .project_collections import legacy_asset_key


def default_path():
    return Path(os.environ.get('SOUL_ASSET_ID_DB', str(Path(__file__).resolve().parents[2] / 'asset_ids.sqlite3')))


def known_identifier(path):
    database = default_path()
    if not database.exists(): return None
    db = sqlite3.connect(str(database))
    try:
        source = os.path.normcase(os.path.abspath(path))
        rows = db.execute('SELECT id FROM assets WHERE source=? AND kind=?', (source, 'node_tree')).fetchall()
        return rows[0][0] if len(rows) == 1 else None
    finally:
        db.close()


def representative(entry):
    meta = entry.metadata or {}
    if meta.get('file'):
        return meta['file']
    def paths(value):
        if isinstance(value, str) and os.path.isabs(value):
            yield value
        elif isinstance(value, dict):
            for child in value.values(): yield from paths(child)
        elif isinstance(value, (list, tuple)):
            for child in value: yield from paths(child)
    return next(iter(sorted(paths(meta.get('channels', {})))) , '')


_INITIALIZED_DBS = set()


class IdentityStore:
    def __init__(self, path=None):
        self.path = Path(path or default_path())
        key_dir_done = False
        try:
            st = os.stat(self.path)
            if st.st_size > 0 and (str(self.path), st.st_dev, st.st_ino, st.st_ctime_ns) in _INITIALIZED_DBS:
                key_dir_done = True
        except OSError:
            pass
        if key_dir_done:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(str(self.path), timeout=10)
        try:
            db.execute('PRAGMA journal_mode=TRUNCATE')
            db.execute('PRAGMA synchronous=NORMAL')
            db.executescript('''CREATE TABLE IF NOT EXISTS assets(
                id TEXT PRIMARY KEY, source TEXT, token TEXT, kind TEXT);
                CREATE INDEX IF NOT EXISTS identity_token ON assets(token,kind);
                CREATE INDEX IF NOT EXISTS identity_source ON assets(source,kind);
                CREATE TABLE IF NOT EXISTS aliases(alias TEXT PRIMARY KEY, id TEXT NOT NULL);''')
        finally:
            db.close()
        try:
            st = os.stat(self.path)
            if st.st_size > 0:
                if len(_INITIALIZED_DBS) > 64:
                    _INITIALIZED_DBS.clear()
                _INITIALIZED_DBS.add((str(self.path), st.st_dev, st.st_ino, st.st_ctime_ns))
        except OSError:
            pass

    def assign(self, entries):
        db = sqlite3.connect(str(self.path), timeout=10)
        try:
            db.execute('PRAGMA busy_timeout=5000')
            db.execute('PRAGMA synchronous=NORMAL')
            # Pre-load known aliases and assets in two bulk read queries (avoid write lock on no-op scans)
            existing_aliases = {}
            for a_alias, a_id, b_src, b_tok, b_kind in db.execute(
                'SELECT a.alias, a.id, b.source, b.token, b.kind FROM aliases a JOIN assets b ON b.id=a.id'
            ):
                existing_aliases[a_alias] = (a_id, b_src, b_tok, b_kind)

            assets_by_id = {}
            assets_by_source_kind = {}
            assets_by_token_kind = {}
            for aid, src, tok, kind in db.execute('SELECT id, source, token, kind FROM assets'):
                assets_by_id[aid] = src
                if src:
                    assets_by_source_kind.setdefault((src, kind), []).append(aid)
                if tok:
                    assets_by_token_kind.setdefault((tok, kind), []).append((aid, src))

            claimed = set()
            exists_cache = {}

            def _path_exists(p):
                if not p:
                    return False
                res = exists_cache.get(p)
                if res is None:
                    res = os.path.exists(p)
                    exists_cache[p] = res
                return res

            assets_to_write = []
            aliases_to_write = []

            for entry in entries:
                if entry.asset_type == 'folder':
                    continue
                alias = legacy_asset_key(entry)
                source = representative(entry)
                source = os.path.normcase(os.path.abspath(source)) if source else ''
                row = existing_aliases.get(alias)

                # Fast path: unchanged alias, source, and kind already verified in DB -> skip os.stat()
                if (
                    row
                    and row[0] not in claimed
                    and row[1] == source
                    and row[3] == entry.asset_type
                    and (row[2] or not source or source.startswith('\\\\'))
                ):
                    identifier = row[0]
                    claimed.add(identifier)
                    entry.metadata['soul_asset_id'] = identifier
                    continue

                token = ''
                if source and not source.startswith('\\\\'):
                    try:
                        info = os.stat(source)
                        if info.st_ino:
                            token = '{}:{}'.format(info.st_dev, info.st_ino)
                    except OSError:
                        pass

                identifier = (
                    row[0]
                    if row and row[0] not in claimed and (row[1] == source or not row[1] or not _path_exists(row[1]))
                    else None
                )
                embedded = entry.metadata.get('soul_asset_id', '')
                if not identifier and isinstance(embedded, str) and len(embedded) == 32 and embedded not in claimed:
                    existing_src = assets_by_id.get(embedded)
                    if existing_src is None or existing_src == source or not _path_exists(existing_src):
                        identifier = embedded
                if not identifier and source:
                    matches = assets_by_source_kind.get((source, entry.asset_type))
                    if matches and len(matches) == 1 and matches[0] not in claimed:
                        identifier = matches[0]
                if not identifier and token:
                    tmatches = assets_by_token_kind.get((token, entry.asset_type)) or ()
                    moved = [(key, old) for key, old in tmatches if key not in claimed and old and not _path_exists(old)]
                    if len(moved) == 1:
                        identifier = moved[0][0]
                identifier = identifier or uuid.uuid4().hex
                claimed.add(identifier)
                if not row or row != (identifier, source, token, entry.asset_type):
                    assets_to_write.append((identifier, source, token, entry.asset_type))
                if not row or row[0] != identifier:
                    aliases_to_write.append((alias, identifier))
                entry.metadata['soul_asset_id'] = identifier

            if assets_to_write or aliases_to_write:
                db.execute('BEGIN IMMEDIATE')
                if assets_to_write:
                    db.executemany('INSERT OR REPLACE INTO assets VALUES(?,?,?,?)', assets_to_write)
                if aliases_to_write:
                    db.executemany('INSERT OR REPLACE INTO aliases VALUES(?,?)', aliases_to_write)
                db.commit()
        except Exception:
            if db.in_transaction:
                db.rollback()
            raise
        finally:
            db.close()

    def aliases(self):
        db = sqlite3.connect(str(self.path), timeout=10)
        try:
            db.execute('PRAGMA busy_timeout=5000')
            return {alias: 'id:' + identifier for alias, identifier in db.execute('SELECT alias,id FROM aliases')}
        finally:
            db.close()

    def relocate_entries(self, moved_records):
        """Atomically update asset source paths and aliases after a move.

        *moved_records* is an iterable of ``(entry, old_alias, new_alias)``.
        Preserves existing UUIDs without scanning the rest of the library.
        """
        records = list(moved_records)
        if not records:
            return
        db = sqlite3.connect(str(self.path), timeout=10)
        try:
            db.execute('PRAGMA busy_timeout=5000')
            db.execute('PRAGMA synchronous=NORMAL')
            db.execute('BEGIN IMMEDIATE')
            for entry, old_alias, new_alias in records:
                source = representative(entry)
                source = os.path.normcase(os.path.abspath(source)) if source else ''
                identifier = (entry.metadata or {}).get('soul_asset_id', '')
                if not identifier and old_alias:
                    row = db.execute('SELECT id FROM aliases WHERE alias=?', (old_alias,)).fetchone()
                    if row:
                        identifier = row[0]
                if not identifier:
                    continue
                entry.metadata['soul_asset_id'] = identifier
                token = ''
                if source and not source.startswith('\\\\'):
                    try:
                        info = os.stat(source)
                        if info.st_ino:
                            token = '{}:{}'.format(info.st_dev, info.st_ino)
                    except OSError:
                        pass
                db.execute('INSERT OR REPLACE INTO assets VALUES(?,?,?,?)',
                           (identifier, source, token, entry.asset_type))
                if old_alias and old_alias != new_alias:
                    db.execute('DELETE FROM aliases WHERE alias=?', (old_alias,))
                if new_alias:
                    db.execute('INSERT OR REPLACE INTO aliases VALUES(?,?)', (new_alias, identifier))
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

"""Custom tag metadata and an in-memory inverted index. No asset files are edited."""
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import sqlite3
import unicodedata
from contextlib import contextmanager
from .project_collections import asset_key

_SUGGEST_TOKEN_RE = re.compile(r'[^\W\d_]{3,}')


@lru_cache(maxsize=4096)
def normalize(value):
    value = ' '.join(unicodedata.normalize('NFKC', str(value)).casefold().split())
    if not value or len(value) > 80 or any(ord(c) < 32 for c in value) or ',' in value:
        raise ValueError('Use tags of 1–80 characters without commas or control characters.')
    return value


def parse_filter(text):
    include, exclude = set(), set()
    for piece in text.split(','):
        piece = piece.strip()
        if piece:
            negative = piece.startswith('-')
            (exclude if negative else include).add(normalize(piece[1:] if negative else piece))
    return include, exclude


def vendor_tags(directory):
    """Use local Poly Haven metadata during scans; no network or guessing."""
    try:
        from .scan_session import read_json
        data = read_json(Path(directory) / 'info.json')
        if data.get('type') not in (0, 1, 2) or not isinstance(data.get('name'), str):
            return []
        result = set()
        for field in ('tags', 'categories'):
            for value in data.get(field, []):
                if isinstance(value, str) and value.strip() and len(value) <= 80 and ',' not in value:
                    result.add(normalize(value))
        return sorted(result)
    except (ValueError, OSError, TypeError, AttributeError):
        return []


_INITIALIZED_TAG_DBS = set()


class TagStore:
    def __init__(self, path):
        self.path = Path(path)
        try:
            st = os.stat(self.path)
            if st.st_size > 0 and (str(self.path), st.st_dev, st.st_ino, st.st_ctime_ns) in _INITIALIZED_TAG_DBS:
                return
        except OSError:
            pass
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute('PRAGMA journal_mode=TRUNCATE')
            db.execute('PRAGMA synchronous=NORMAL')
            version = db.execute('PRAGMA user_version').fetchone()[0]
            if version not in (0, 1):
                raise ValueError('Unsupported tag database version; existing data was preserved.')
            db.executescript('''CREATE TABLE IF NOT EXISTS tags(
                asset TEXT NOT NULL, tag TEXT NOT NULL, PRIMARY KEY(asset,tag));
                CREATE INDEX IF NOT EXISTS tags_by_tag ON tags(tag,asset);
                CREATE TABLE IF NOT EXISTS views(name TEXT PRIMARY KEY COLLATE NOCASE, rule TEXT NOT NULL);
                PRAGMA user_version=1;''')
        try:
            st = os.stat(self.path)
            if st.st_size > 0:
                if len(_INITIALIZED_TAG_DBS) > 64:
                    _INITIALIZED_TAG_DBS.clear()
                _INITIALIZED_TAG_DBS.add((str(self.path), st.st_dev, st.st_ino, st.st_ctime_ns))
        except OSError:
            pass

    @contextmanager
    def connect(self):
        db = sqlite3.connect(str(self.path), timeout=5)
        try:
            db.execute('PRAGMA busy_timeout=5000')
            db.execute('PRAGMA synchronous=NORMAL')
            with db:
                yield db
        finally:
            db.close()

    def assignments(self):
        result = {}
        with self.connect() as db:
            for key, tag in db.execute('SELECT asset,tag FROM tags'):
                result.setdefault(key, set()).add(tag)
        return result

    def migrate_keys(self, aliases):
        with self.connect() as db:
            for (old,) in db.execute('SELECT DISTINCT asset FROM tags').fetchall():
                new = aliases.get(old)
                if not new: continue
                db.execute('INSERT OR IGNORE INTO tags SELECT ?,tag FROM tags WHERE asset=?', (new, old))
                db.execute('DELETE FROM tags WHERE asset=?', (old,))

    def edit(self, keys, tags, remove=False):
        keys, tags = set(keys), {normalize(t) for t in tags}
        if any(t.startswith('-') for t in tags):
            raise ValueError('Custom tag names cannot begin with a minus sign.')
        with self.connect() as db:
            db.executemany('DELETE FROM tags WHERE asset=? AND tag=?' if remove else
                           'INSERT OR IGNORE INTO tags(asset,tag) VALUES(?,?)',
                           ((key, tag) for key in keys for tag in tags))

    def rename(self, old, new):
        old, new = normalize(old), normalize(new)
        if new.startswith('-'):
            raise ValueError('Tag names cannot begin with a minus sign.')
        with self.connect() as db:
            db.execute('INSERT OR IGNORE INTO tags SELECT asset,? FROM tags WHERE tag=?', (new, old))
            if old != new:
                db.execute('DELETE FROM tags WHERE tag=?', (old,))
            # Update exact tag clauses in saved views when renaming/merging.
            for name, raw in db.execute('SELECT name,rule FROM views').fetchall():
                rule = json.loads(raw)
                positive, negative = parse_filter(rule['tags'])
                if old in positive: positive.remove(old); positive.add(new)
                if old in negative: negative.remove(old); negative.add(new)
                rule['tags'] = ', '.join(sorted(positive) + ['-' + t for t in sorted(negative)])
                db.execute('UPDATE views SET rule=? WHERE name=?', (json.dumps(rule), name))

    def delete(self, tag):
        with self.connect() as db:
            db.execute('DELETE FROM tags WHERE tag=?', (normalize(tag),))

    def views(self):
        with self.connect() as db:
            return [(name, json.loads(rule)) for name, rule in db.execute('SELECT name,rule FROM views ORDER BY name')]

    def save_view(self, name, rule):
        name = name.strip()
        if not name or len(name) > 120:
            raise ValueError('Use a view name of 1–120 characters.')
        parse_filter(rule['tags'])
        with self.connect() as db:
            db.execute('INSERT INTO views(name,rule) VALUES(?,?)', (name, json.dumps(rule)))

    def delete_view(self, name):
        with self.connect() as db:
            db.execute('DELETE FROM views WHERE name=?', (name,))


class TagIndex:
    def __init__(self, entries, assignments):
        self.postings, self.keys, self.custom = {}, set(), assignments
        for entry in entries:
            if entry.asset_type == 'folder':
                continue
            key = asset_key(entry)
            self.keys.add(key)
            tags = set(getattr(entry, '_soul_base_tags', getattr(entry, '_filter_tags', ())))
            entry._soul_base_tags = frozenset(tags)
            meta = entry.metadata or {}
            entry._soul_asset_key = key
            for field in ('categories', 'keywords', 'source_tags'):
                values = meta.get(field, [])
                if isinstance(values, str): values = values.split(',')
                if isinstance(values, (list, tuple)):
                    tags.update(normalize(v) for v in values if isinstance(v, str) and v.strip() and len(v) <= 80 and ',' not in v)
            tags.add('type:' + entry.asset_type)
            raw_file = meta.get('file', '')
            extension = os.path.splitext(raw_file)[1].lower().lstrip('.') if raw_file else ''
            if extension: tags.add('format:' + extension)
            renderer = getattr(entry, '_filter_renderer', '')
            if renderer: tags.add('renderer:' + renderer.casefold())
            tags.update(assignments.get(key, ()))
            entry._filter_tags = frozenset(tags)
            for tag in tags:
                self.postings.setdefault(tag, set()).add(key)

    def select(self, text, mode='ALL'):
        positive, negative = parse_filter(text)
        if not positive:
            result = set(self.keys)
        elif mode == 'ANY':
            result = set().union(*(self.postings.get(t, set()) for t in positive))
        else:
            groups = sorted((self.postings.get(t, set()) for t in positive), key=len)
            result = set(groups[0]).intersection(*groups[1:])
        for tag in negative:
            result.difference_update(self.postings.get(tag, ()))
        return result

    def suggestions(self, entries):
        counts = {}
        for entry in entries:
            for token in set(_SUGGEST_TOKEN_RE.findall(entry.name.casefold())):
                if token not in {'blend', 'usd', 'usdc', 'jpg', 'png', 'lod', 'asset'}:
                    counts[token] = counts.get(token, 0) + 1
        return sorted(counts, key=lambda t: (-counts[t], t))[:20]

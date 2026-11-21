"""SoulAssetLib project collections. Metadata only; never moves asset files."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import uuid


def legacy_asset_key(entry):
    """Library-relative identity, independent of a machine's library root.

    Library names and asset names remain part of identity. Renaming those or
    moving an asset inside its library requires removing/re-adding membership.
    """
    library = getattr(entry, 'library', None)
    root = getattr(library, 'root', '') or ''
    folder = os.path.normpath(entry.folder_path or '.')
    scope = 'absolute'
    if root:
        try:
            relative = os.path.relpath(folder, root)
            if relative != '..' and not relative.startswith('..' + os.sep):
                folder, scope = relative, 'relative'
        except ValueError:
            pass
    return json.dumps([getattr(library, 'name', ''), scope,
                       os.path.normcase(folder).replace('\\', '/'),
                       entry.name, entry.asset_type], ensure_ascii=False)


def asset_key(entry):
    identifier = (getattr(entry, 'metadata', None) or {}).get('soul_asset_id')
    return 'id:' + identifier if isinstance(identifier, str) and len(identifier) == 32 else legacy_asset_key(entry)


class CollectionStore:
    def __init__(self, path):
        self.path = Path(path)

    def read(self):
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return {'schema_version': 1, 'collections': []}
        except (OSError, ValueError) as exc:
            raise ValueError('Cannot read project collections. The existing file was preserved: ' + str(exc)) from exc
        if (not isinstance(data, dict) or data.get('schema_version') != 1
                or not isinstance(data.get('collections'), list)):
            raise ValueError('Unsupported project collections file; no changes were made.')
        seen_ids, seen_names = set(), set()
        for item in data['collections']:
            if (not isinstance(item, dict) or not isinstance(item.get('id'), str)
                    or not item['id'] or not isinstance(item.get('name'), str)
                    or not item['name'].strip() or not isinstance(item.get('members'), list)
                    or not all(isinstance(key, str) for key in item['members'])
                    or item['id'] in seen_ids or item['name'].casefold() in seen_names):
                raise ValueError('Invalid project collection data; no changes were made.')
            seen_ids.add(item['id'])
            seen_names.add(item['name'].casefold())
        return data

    def list(self):
        return sorted(self.read()['collections'], key=lambda item: item['name'].casefold())

    def migrate_keys(self, aliases):
        if not any(k in aliases for item in self.read()['collections'] for k in item['members']):
            return
        def operation(items):
            for item in items:
                item['members'] = sorted({aliases.get(k, k) for k in item['members']})
        self._edit(operation)

    def _edit(self, operation):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = self.path.with_suffix('.lock')
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError as exc:
            raise ValueError('Another process is editing project collections. Retry shortly. '
                             'If Houdini crashed, close all instances before removing ' + str(lock)) from exc
        temporary = None
        try:
            os.close(fd)
            data = self.read()  # Re-read under lock; other panels cannot lose changes.
            result = operation(data['collections'])
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8',
                    dir=self.path.parent, prefix='.collections-', suffix='.tmp', delete=False) as stream:
                temporary = stream.name
                json.dump(data, stream, ensure_ascii=False, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            temporary = None
            return result
        finally:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)
            lock.unlink()

    @staticmethod
    def _find(items, identifier):
        for item in items:
            if item['id'] == identifier:
                return item
        raise ValueError('That collection no longer exists. Refresh the collection list.')

    @staticmethod
    def _name(items, value, exclude=None):
        value = value.strip()
        if not value or len(value) > 120:
            raise ValueError('Use a collection name between 1 and 120 characters.')
        if any(i['id'] != exclude and i['name'].casefold() == value.casefold() for i in items):
            raise ValueError('A collection with that name already exists.')
        return value

    def create(self, name, keys=()):
        def operation(items):
            item = {'id': uuid.uuid4().hex, 'name': self._name(items, name),
                    'members': sorted(set(keys))}
            items.append(item)
            return item['id']
        return self._edit(operation)

    def rename(self, identifier, name):
        def operation(items):
            item = self._find(items, identifier)
            item['name'] = self._name(items, name, identifier)
        self._edit(operation)

    def delete(self, identifier):
        def operation(items):
            items.remove(self._find(items, identifier))
        self._edit(operation)

    def update_members(self, identifier, keys, remove=False):
        def operation(items):
            item = self._find(items, identifier)
            members = set(item['members'])
            before = len(members)
            members.difference_update(keys) if remove else members.update(keys)
            item['members'] = sorted(members)
            return abs(len(members) - before)
        return self._edit(operation)

import hashlib
import json
import os
from collections import OrderedDict
from weakref import WeakSet


# Normal panel reloads leave this module alive; dev_reload drops the entire package.
MAX_BYTES = 64 * 1024 * 1024
MAX_LIBRARIES = 128
_records = OrderedDict()
_serial = 0
_tickets = WeakSet()


class _Ticket:
    def __init__(self, slot, key, serial):
        self.slot = slot
        self.key = key
        self.serial = serial
        self.valid = True


def identity(provider, remote_root='', namespace=''):
    from .scan_cache import _SCHEMA_VERSION, _provider_scan_identity, _registry_names
    from .detection_stamp import DETECTION_STAMP

    return json.dumps({
        'namespace': namespace,
        'provider': _provider_scan_identity(provider),
        'root': provider.root,
        'remote': remote_root,
        'remote_config': getattr(provider, 'remote_root', ''),
        'read_only': bool(getattr(provider, 'read_only', False)),
        'synced': bool(getattr(provider, 'synced_cache_mode', False)),
        'cloud': bool(getattr(provider, '_cloud_backed', False)),
        'cache_enabled': provider._cache_enabled(),
        'on_demand': provider._on_demand(),
        'trust_reload': bool(getattr(provider, 'trust_cache_on_reload', False)),
        'ignore': getattr(provider, '_ignore_raw', ''),
        'ignore_dirs': getattr(provider, '_ignore_dir_raw', ''),
        'prefer_16bit': getattr(provider, '_prefer_16bit', False),
        'schema': _SCHEMA_VERSION,
        'readers': _registry_names(),
        'detection': DETECTION_STAMP,
    }, sort_keys=True)


def encode(entries):
    from copy import copy
    from .scan_cache import _entry_to_dict

    rows = []
    for entry in entries:
        source = copy(entry)
        source.preview_path = getattr(entry, '_scan_preview_path', entry.preview_path)
        row = _entry_to_dict(source)
        row['preview_is_remote'] = bool(getattr(entry, '_scan_preview_is_remote', entry.preview_is_remote))
        rows.append(row)
    return json.dumps(rows, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')


def decode(payload, provider):
    from .scan_cache import _entry_from_dict

    entries = []
    for row in json.loads(payload):
        entry = _entry_from_dict(row, provider)
        entry.preview_is_remote = row['preview_is_remote']
        entries.append(entry)
    return entries


def digest(payload):
    return hashlib.sha256(payload).digest()


def reuse_unchanged(previous, incoming, old_payload, new_payload):
    from .scan_cache import _relativize_path

    old_rows = json.loads(old_payload)
    new_rows = json.loads(new_payload)
    if len(old_rows) != len(previous) or len(new_rows) != len(incoming) or not previous:
        return incoming
    provider = previous[0].library
    old = {}
    for entry, row in zip(previous, old_rows):
        key = (entry.name, entry.asset_type, _relativize_path(entry.folder_path, provider.root))
        if key != (row['name'], row['asset_type'], row['folder_path']):
            return incoming
        old[key] = (entry, row)
    result = []
    for entry, row in zip(incoming, new_rows):
        match = old.get((row['name'], row['asset_type'], row['folder_path']))
        if match is not None and match[1] == row:
            entry = match[0]
        entry.library = provider
        result.append(entry)
    return result


def begin(namespace, name, key):
    global _serial
    _serial += 1
    slot = (namespace, name)
    old = _records.pop(slot, None)
    payload = old[2] if old is not None and old[0] == key else None
    _records[slot] = (key, _serial, payload)
    _trim()
    ticket = _Ticket(slot, key, _serial)
    _tickets.add(ticket)
    return ticket


def current(ticket):
    record = _records.get(ticket.slot)
    return ticket.valid and record is not None and record[:2] == (ticket.key, ticket.serial)


def valid(ticket):
    return ticket.valid


def lookup(namespace, name, key):
    slot = (namespace, name)
    record = _records.get(slot)
    if record is None or record[0] != key:
        return None
    _records.move_to_end(slot)
    return record[2]


def publish(ticket, payload):
    if not current(ticket):
        return False
    slot, key, serial = ticket.slot, ticket.key, ticket.serial
    _records[slot] = (key, serial, payload if len(payload) <= MAX_BYTES else None)
    _records.move_to_end(slot)
    _trim()
    return True


def invalidate(namespace, names=None):
    for ticket in list(_tickets):
        if ticket.slot[0] == namespace and (names is None or ticket.slot[1] in names):
            ticket.valid = False
    for slot in list(_records):
        if slot[0] == namespace and (names is None or slot[1] in names):
            del _records[slot]


def invalidate_paths(namespace, paths):
    paths = [os.path.normcase(os.path.abspath(path)) for path in paths if path]
    identities = {(slot, record[0]) for slot, record in _records.items()}
    identities.update((ticket.slot, ticket.key) for ticket in _tickets if ticket.valid)
    for slot, key in identities:
        if slot[0] != namespace:
            continue
        roots = json.loads(key)
        for raw_root in (roots['root'], roots['remote']):
            if not raw_root:
                continue
            root = os.path.normcase(os.path.abspath(raw_root))
            for path in paths:
                try:
                    common = os.path.commonpath((root, path))
                except ValueError:
                    continue
                if common in (root, path):
                    invalidate(namespace, {slot[1]})
                    break


def clear():
    for ticket in list(_tickets):
        ticket.valid = False
    _records.clear()


def retained_bytes():
    return sum(len(record[2]) for record in _records.values() if record[2] is not None)


def _trim():
    while len(_records) > MAX_LIBRARIES:
        _records.popitem(last=False)
    total = retained_bytes()
    for slot, (key, serial, payload) in list(_records.items()):
        if total <= MAX_BYTES:
            break
        if payload is not None:
            total -= len(payload)
            _records[slot] = (key, serial, None)

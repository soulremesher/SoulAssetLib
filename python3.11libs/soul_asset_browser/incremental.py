"""Conservative subtree rescans using the existing scanner and grouping rules."""
from copy import copy
import os


def under(path, root):
    try:
        return os.path.commonpath([os.path.abspath(path), os.path.abspath(root)]) == os.path.abspath(root)
    except ValueError:
        return False


def scoped_provider(provider, previous, changed_paths):
    from .libraries.user import _ALL_EXTS, _is_node_tree_json
    if getattr(provider, '_remote_backed', lambda: False)():
        return None
    root = os.path.abspath(provider.root)
    try:
        with os.scandir(root) as items:
            if any(item.is_file() and (os.path.splitext(item.name)[1].lower() in _ALL_EXTS
                   or (item.name.lower().endswith('.json') and _is_node_tree_json(item.path))) for item in items):
                return None
    except OSError:
        return None
    scopes = set()
    for path in changed_paths:
        if not under(path, root): return None
        relative = os.path.relpath(os.path.abspath(path), root)
        scope = os.path.join(root, relative.split(os.sep)[0])
        if relative == '.' or not os.path.isdir(scope): return None
        scopes.add(scope)
    if not scopes: return None
    clone = copy(provider)
    clone._soul_scan_scopes = sorted(scopes)
    clone._soul_previous_entries = list(previous)
    clone._soul_original_provider = provider
    return clone


def merge(provider, fresh):
    original = provider._soul_original_provider
    retained = [entry for entry in provider._soul_previous_entries
                if not any(under(entry.folder_path, scope) for scope in provider._soul_scan_scopes)]
    for entry in fresh:
        entry.library = original
    return retained + fresh

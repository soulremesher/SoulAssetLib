"""Original native, editable material-network snapshots; no HDA conversion."""
import base64
import hashlib
import json
import os
from pathlib import Path
import tempfile
import datetime
import uuid
import re

FORMAT = 'soul-native-material-network-v1'


def is_material_selection(nodes):
    def material(node):
        if node.type().category().name() in ('Vop', 'Shop'):
            return True
        category = node.childTypeCategory()
        return (category is not None and category.name() in ('Vop', 'Shop')) or 'materiallibrary' in node.type().name().lower()
    return bool(nodes) and all(material(n) for n in nodes)


def save(nodes, filepath, expected_checksum=None, revision=1, portable=False, material_only=True):
    import hou
    nodes = list(dict.fromkeys(nodes))
    if not nodes:
        raise ValueError('Select at least one node to save.')
    if material_only and not is_material_selection(nodes):
        raise ValueError('Select material builders, Material Library nodes, or shader nodes.')
    parent = nodes[0].parent()
    if any(n.parent() != parent for n in nodes):
        raise ValueError('Save a selection from one parent network at a time.')
    filepath = Path(filepath)
    filepath.parent.mkdir(parents=True, exist_ok=True)
    from soul_asset_browser.asset_identity import known_identifier
    identifier = known_identifier(filepath)
    if not identifier and filepath.exists():
        try:
            identifier = json.loads(filepath.read_text(encoding='utf-8')).get('soul_asset_id')
        except (ValueError, OSError, AttributeError):
            pass
    identifier = identifier or uuid.uuid4().hex
    external_inputs = [n.path() for n in nodes if any(i not in nodes for i in n.inputs() if i is not None)]
    data = {'schema_version': 3, 'soul_format': FORMAT, 'mode': 'flat',
            'soul_asset_id': identifier,
            'revision': revision,
            'source_parent_category': parent.childTypeCategory().name(),
            'source_parent_type': parent.type().name(), 'source_parent_path': parent.path(),
            'houdini_version': hou.applicationVersionString(), 'root_material_flag': material_only,
            'nodes': [{'name': n.name(), 'type': n.type().name()} for n in nodes],
            'external_input_nodes': external_inputs,
            'dependency_policy': 'References and expressions are preserved; external files are not embedded.'}
    node_types = [n.type().name().casefold() for n in nodes]
    for node in nodes:
        node_types.extend(n.type().name().casefold() for n in getattr(node, 'allSubChildren', lambda: ())())
    joined = ' '.join(node_types)
    data['renderer'] = 'karma' if 'mtlx' in joined or 'karma' in joined else ''
    # Native payload and metadata live in a single movable library asset.
    with tempfile.TemporaryDirectory(dir=filepath.parent, prefix='.soul-material-') as staging:
        binary = Path(staging) / 'network.cpio'
        parent.saveItemsToFile(tuple(nodes), str(binary), save_hda_fallbacks=True)
        payload = binary.read_bytes()
        data['payload_sha256'] = hashlib.sha256(payload).hexdigest()
        data['payload_base64'] = base64.b64encode(payload).decode('ascii')
        manifest = Path(staging) / 'asset.json'
        manifest.write_text(json.dumps(data, separators=(',', ':'), ensure_ascii=False), encoding='utf-8')
        if expected_checksum is not None and hashlib.sha256(filepath.read_bytes()).hexdigest() != expected_checksum:
            raise ValueError('The library asset changed while saving. Refresh and retry; no changes were applied.')
        os.replace(manifest, filepath)
    resolved_path = str(filepath.resolve())
    for n in nodes:
        try:
            n.setUserData('soul_asset_path', resolved_path)
        except Exception:
            pass
    return data


def update(nodes, filepath, portable=None, material_only=None):
    """Update a saved native/legacy network at the same path, with an exact backup."""
    filepath = Path(filepath)
    previous = filepath.read_bytes()
    data = json.loads(previous)
    if not isinstance(data, dict) or 'nodes' not in data or 'schema_version' not in data:
        raise ValueError('Only saved node-network assets can be updated from nodes.')
    nodes = list(nodes)
    if not nodes:
        raise ValueError('Select at least one node to update this asset.')
    material_only = bool(data.get('root_material_flag', True)) if material_only is None else material_only
    if material_only and not is_material_selection(nodes):
        raise ValueError('Select a material builder, Material Library or shader nodes to update this asset.')
    category = data.get('source_parent_category')
    if category and any(n.parent().childTypeCategory().name() != category for n in nodes):
        raise ValueError('The dragged nodes belong to a different network category than the saved asset.')
    from .revisions import history_dir
    history = history_dir(filepath)
    history.mkdir(parents=True, exist_ok=True)
    identifier = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S') + '-' + uuid.uuid4().hex[:8]
    backup = history / (identifier + '.json')
    with backup.open('xb') as stream:
        stream.write(previous)
    result = save(nodes, filepath, expected_checksum=hashlib.sha256(previous).hexdigest(),
                  revision=int(data.get('revision', 0)) + 1,
                  material_only=material_only,
                  portable=bool(data.get('dependency_manifest')) if portable is None else portable)
    return result, str(backup)


def load(filepath, target, position=None, allow_fallback=True):
    import hou
    data = json.loads(Path(filepath).read_text(encoding='utf-8'))
    if data.get('soul_format') != FORMAT:
        raise ValueError('Not a SoulAssetLib native material network.')
    payload = base64.b64decode(data['payload_base64'], validate=True)
    if hashlib.sha256(payload).hexdigest() != data['payload_sha256']:
        raise ValueError('Material network checksum mismatch.')
    if data.get('packaged_references'):
        from .files import resolve_files
        for reference in data['packaged_references']:
            if not resolve_files(Path(filepath).parent / reference['path']):
                raise ValueError('A packaged material dependency is missing: ' + reference['path'])
    def compatible(candidate):
        if candidate is None or candidate.childTypeCategory() is None:
            return False
        return (candidate.childTypeCategory().name() == data['source_parent_category']
                and (data['source_parent_category'] != 'Vop'
                     or data['source_parent_path'] in ('/mat', '/shop')
                     or candidate.type().name() == data['source_parent_type']))
    if allow_fallback and not compatible(target) and data['source_parent_path'] in ('/mat', '/shop', '/stage'):
        target = hou.node(data['source_parent_path'])
    if not compatible(target) and not data.get('root_material_flag', True) and target is not None:
        from soul_asset_browser.node_serializer import _WRAPPER_FOR_CATEGORY
        wrapper_type = _WRAPPER_FOR_CATEGORY.get(data['source_parent_category'])
        if wrapper_type:
            target = target.createNode(wrapper_type, data['nodes'][0]['name'] + '_net')
    if not compatible(target):
        raise ValueError('Open a compatible network first: {} ({} children).'.format(
            data['source_parent_type'], data['source_parent_category']))
    if not target.isEditable():
        raise ValueError('The destination network is locked.')
    before = set(target.allItems())
    with hou.undos.group('SoulAssetLib: Import Material Network'):
        try:
            with tempfile.TemporaryDirectory(prefix='soul-material-') as staging:
                binary = Path(staging) / 'network.cpio'
                binary.write_bytes(payload)
                target.loadItemsFromFile(str(binary), ignore_load_warnings=False)
            added = [n for n in target.children() if n not in before]
            top_map, available = {}, list(added)
            for original in data['nodes']:
                matches = [n for n in available if n.name() == original['name']]
                if not matches:
                    base = re.sub(r'\d+$', '', original['name'])
                    matches = [n for n in available if n.type().name() == original['type'] and re.fullmatch(re.escape(base) + r'\d*', n.name())]
                if len(matches) == 1:
                    top_map[original['name']] = matches[0]
                    available.remove(matches[0])
            for reference in data.get('packaged_references', []):
                top = top_map.get(reference['top'])
                if top is None:
                    raise ValueError('Cannot safely map a packaged material node after a name collision.')
                parm = top.parm(reference['parm'])
                if parm is None or parm.isLocked() or parm.keyframes():
                    raise ValueError('Cannot remap packaged material parameter: ' + reference['parm'])
                parm.set(str((Path(filepath).parent / reference['path']).resolve()).replace('\\', '/'))
            if position is not None and added:
                offset = position - added[0].position()
                for node in added:
                    node.setPosition(node.position() + offset)
            resolved_path = str(Path(filepath).resolve())
            for i, node in enumerate(added):
                try:
                    node.setUserData('soul_asset_path', resolved_path)
                except Exception:
                    pass
                node.setSelected(True, clear_all_selected=i == 0)
            return added
        except Exception:
            for item in reversed(target.allItems()):
                if item not in before:
                    item.destroy()
            raise

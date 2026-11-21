"""In-place card replacement, preserving asset identity and exact previous bytes."""
import datetime
import hashlib
import json
import os
from pathlib import Path
import tempfile
import uuid

HDA_EXTENSIONS = {'.hda', '.hdalc', '.hdanc', '.otl', '.otllc', '.otlnc'}


def _definition_key(definition):
    return definition.nodeTypeCategory().name(), definition.nodeTypeName()


def validate(nodes, filepath):
    """Validate the drop before displaying the existing update confirmation."""
    nodes = list(nodes)
    if not nodes:
        raise ValueError('Drag at least one node onto the asset to update it.')
    path = Path(filepath)
    if not path.is_file() or path.is_symlink():
        raise ValueError('The existing asset must be a regular library file.')
    if path.suffix.lower() == '.json':
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict) or 'schema_version' not in data or 'nodes' not in data:
            raise ValueError('This card is not a saved node-network asset.')
        from soul_pipeline.material_networks import is_material_selection
        if data.get('root_material_flag', True) and not is_material_selection(nodes):
            raise ValueError('Drag material builders or shader nodes onto this material asset.')
        parent = nodes[0].parent()
        if any(n.parent() != parent for n in nodes):
            raise ValueError('Drag nodes from one parent network at a time.')
        if data.get('source_parent_category') and parent.childTypeCategory().name() != data['source_parent_category']:
            raise ValueError('The dragged nodes belong to a different network category than the saved asset.')
        return 'network'
    if path.suffix.lower() in HDA_EXTENSIONS:
        import hou
        if len(nodes) != 1:
            raise ValueError('Drag exactly one instance of the digital asset to update its HDA file.')
        definition = nodes[0].type().definition()
        if definition is None:
            raise ValueError('The dragged node must be a digital asset instance.')
        if _definition_key(definition) not in {_definition_key(d) for d in hou.hda.definitionsInFile(str(path))}:
            raise ValueError('The dragged HDA type and version do not match a definition in this asset file.')
        return 'hda'
    raise ValueError('Drop onto a saved node-network or HDA card. Drop onto empty space to create a new asset.')


def update(nodes, filepath):
    nodes = list(nodes)
    kind = validate(nodes, filepath)
    if kind == 'network':
        from soul_pipeline.material_networks import update as update_network
        result, backup = update_network(nodes, filepath)
        return dict(kind=kind, revision=result['revision'], backup=backup)
    import hou
    path = Path(filepath)
    previous = path.read_bytes()
    checksum = hashlib.sha256(previous).digest()
    before_keys = {_definition_key(d) for d in hou.hda.definitionsInFile(str(path))}
    node = nodes[0]
    definition = node.type().definition()
    # Never save back to the source definition or relock/unlock the scene node.
    # Updating a staged copy keeps unrelated definitions in a multi-HDA file.
    with tempfile.TemporaryDirectory(dir=path.parent, prefix='.soul-hda-update-') as directory:
        staged = Path(directory) / path.name
        staged.write_bytes(previous)
        template = None if node.matchesCurrentDefinition() else node
        definition.save(str(staged), template_node=template, create_backup=False)
        after_keys = {_definition_key(d) for d in hou.hda.definitionsInFile(str(staged))}
        if after_keys != before_keys:
            raise ValueError('The saved HDA would change the other definitions in this library; no file was replaced.')
        if hashlib.sha256(path.read_bytes()).digest() != checksum:
            raise ValueError('The library asset changed while saving. Refresh and retry; no changes were applied.')
        from soul_pipeline.revisions import history_dir
        history = history_dir(path)
        history.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S')
        backup = history / (stamp + '-' + uuid.uuid4().hex[:8] + path.suffix)
        with backup.open('xb') as stream:
            stream.write(previous)
        os.replace(staged, path)
    return dict(kind=kind, backup=str(backup), definition=_definition_key(definition))

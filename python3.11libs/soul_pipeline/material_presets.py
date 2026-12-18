"""Named, data-only parameter snapshots. Never execute preset code or replace nodes."""
import datetime
import json
import os
from pathlib import Path
import tempfile
import uuid

FORMAT = 'soul-material-parameter-preset-v1'
KINDS = {'Float', 'Int', 'Toggle', 'String', 'Menu', 'Ramp'}


def _kind(parm):
    return parm.parmTemplate().type().name()


def _parent_multiparm(parm):
    is_mp = getattr(parm, 'isMultiParmInstance', None)
    if callable(is_mp):
        try:
            if not is_mp():
                return None
        except Exception:
            pass
    parent_fn = getattr(parm, 'parentMultiParm', None)
    if not callable(parent_fn):
        return None
    try:
        return parent_fn()
    except Exception:
        return None


def _value(parm):
    kind = _kind(parm)
    if kind == 'Ramp':
        ramp = parm.evalAsRamp()
        return {'basis': [b.name() for b in ramp.basis()], 'keys': list(ramp.keys()),
                'values': list(ramp.values())}
    if kind == 'String':
        try:
            return parm.unexpandedString()
        except Exception:
            return parm.evalAsString()
    return parm.eval()


def capture(node, label, names=None):
    """Capture exposed parms at the current frame; multiparm layouts stay scene-owned."""
    parameters, skipped = {}, []
    for parm in node.parms():
        if names is not None and parm.name() not in names:
            continue
        parent = _parent_multiparm(parm)
        if parent is not None:
            try:
                if _kind(parent) == 'Ramp':
                    continue
            except Exception:
                pass
        try:
            kind = _kind(parm)
        except Exception:
            skipped.append(parm.name())
            continue
        if kind not in KINDS:
            skipped.append(parm.name())
            continue
        try:
            value = _value(parm)
            # Ensure snapshots contain only serializable values, including ramps.
            json.dumps(value, allow_nan=False)
            template = parm.parmTemplate()
            parameters[parm.name()] = {'kind': kind, 'value': value, 'label': template.label(),
                                      'menu': list(template.menuItems()) if kind == 'Menu' else []}
        except Exception:
            skipped.append(parm.name())
    if not parameters:
        raise ValueError('No supported parameter values were selected.')
    return {'soul_format': FORMAT, 'name': label.strip() or node.name(),
            'node_type': node.type().name(), 'category': node.type().category().name(),
            'parameters': parameters, 'skipped_capture': skipped,
            'captured_at': datetime.datetime.now(datetime.timezone.utc).isoformat()}


def directory(folder):
    return Path(folder) / '.soulassetlib-presets'


def save(folder, data, identifier=None):
    if data.get('soul_format') != FORMAT or not data.get('parameters'):
        raise ValueError('Not a material parameter preset.')
    if identifier is not None and (len(identifier) != 32 or any(c not in '0123456789abcdef' for c in identifier)):
        raise ValueError('Invalid preset identifier.')
    identifier = identifier or uuid.uuid4().hex
    dest = directory(folder)
    dest.mkdir(parents=True, exist_ok=True)
    path = dest / (identifier + '.json')
    payload = dict(data, id=identifier)
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=dest, suffix='.tmp', delete=False) as stream:
        temporary = Path(stream.name)
        json.dump(payload, stream, indent=2, allow_nan=False)
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return payload


def save_preset_file(filepath, data):
    """Save preset directly to the given filepath."""
    if data.get('soul_format') != FORMAT or not data.get('parameters'):
        raise ValueError('Not a material parameter preset.')
    dest = Path(filepath).parent
    dest.mkdir(parents=True, exist_ok=True)
    payload = dict(data)
    if not payload.get('id'):
        payload['id'] = uuid.uuid4().hex
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=dest, suffix='.tmp', delete=False) as stream:
        temporary = Path(stream.name)
        json.dump(payload, stream, indent=2, allow_nan=False)
    try:
        os.replace(temporary, filepath)
    finally:
        temporary.unlink(missing_ok=True)
    return payload


def list_presets(folder):
    rows = []
    seen = set()
    dirs = [directory(folder), Path(folder)]
    for d in dirs:
        if not d.is_dir():
            continue
        for path in d.glob('*.json'):
            if path.name.startswith('.'):
                continue
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
                if data.get('soul_format') == FORMAT:
                    identifier = data.get('id') or path.stem
                    if identifier not in seen:
                        seen.add(identifier)
                        rows.append(data)
            except (ValueError, OSError, AttributeError):
                continue
    return sorted(rows, key=lambda row: row.get('name', '').casefold())


def plan(node, data, names=None, match_names=False):
    if data.get('soul_format') != FORMAT:
        raise ValueError('Not a material parameter preset.')
    if not match_names and (node.type().name() != data['node_type'] or
                            node.type().category().name() != data['category']):
        raise ValueError('This preset targets {} ({}). Select that node type, or enable name matching and review the compatible fields.'.format(data['node_type'], data['category']))
    ready, skipped = [], []
    for name, spec in data['parameters'].items():
        if names is not None and name not in names:
            continue
        parm = node.parm(name)
        reason = ''
        if parm is None:
            reason = 'missing parameter (populate the editing interface first)'
        elif _kind(parm) != spec['kind']:
            reason = 'different parameter type'
        elif parm.isLocked():
            reason = 'locked'
        elif parm.keyframes():
            reason = 'animated or driven by an expression'
        elif spec['kind'] == 'Menu' and list(parm.parmTemplate().menuItems()) != spec.get('menu', []):
            reason = 'different menu choices'
        if reason:
            skipped.append((name, reason))
        else:
            ready.append((parm, spec))
    return ready, skipped


def _set(parm, kind, value):
    import hou
    if kind == 'Ramp':
        value = hou.Ramp(tuple(getattr(hou.rampBasis, b) for b in value['basis']),
                         value['keys'], value['values'])
    parm.set(value, follow_parm_reference=False)


def apply(node, data, names=None, match_names=False):
    """Apply compatible static values in one undo group; roll back on a setter failure."""
    import hou
    ready, skipped = plan(node, data, names, match_names)
    if not ready:
        raise ValueError('No compatible editable parameters. ' + '; '.join(n + ': ' + r for n, r in skipped))
    before = [(parm, spec['kind'], _value(parm)) for parm, spec in ready]
    changed = []
    with hou.undos.group('SoulAssetLib: Apply material preset ' + data['name']):
        try:
            for (parm, spec), old in zip(ready, before):
                changed.append(old)
                _set(parm, spec['kind'], spec['value'])
        except Exception as exc:
            failures = []
            for parm, kind, value in reversed(changed):
                try:
                    _set(parm, kind, value)
                except Exception:
                    failures.append(parm.name())
            if failures:
                raise RuntimeError('Preset failed; use Houdini Undo to restore: ' + ', '.join(failures)) from exc
            raise
    return {'applied': [p.name() for p, _ in ready], 'skipped': skipped}


# ---------------------------------------------------------------------------
# Per-Asset Presets (attached to an HDA, saved network, material, or wrangle)
# ---------------------------------------------------------------------------

def _capture_node_parms_dict(node):
    """Capture all supported parameters on *node* without raising if empty."""
    parameters, skipped = {}, []
    for parm in getattr(node, 'parms', lambda: ())():
        parent = _parent_multiparm(parm)
        if parent is not None:
            try:
                if _kind(parent) == 'Ramp':
                    continue
            except Exception:
                pass
        try:
            kind = _kind(parm)
        except Exception:
            skipped.append(parm.name())
            continue
        if kind not in KINDS:
            skipped.append(parm.name())
            continue
        try:
            value = _value(parm)
            json.dumps(value, allow_nan=False)
            template = parm.parmTemplate()
            parameters[parm.name()] = {
                'kind': kind,
                'value': value,
                'label': template.label(),
                'menu': list(template.menuItems()) if kind == 'Menu' else [],
            }
        except Exception:
            skipped.append(parm.name())
    return parameters, skipped


def _is_locked_hda(node) -> bool:
    """True if *node* is a locked HDA instance whose internal children shouldn't be traversed."""
    try:
        defn = node.type().definition()
        if defn is None:
            return False
        return not node.isEditable() or bool(getattr(node, 'isLockedHDA', lambda: False)())
    except Exception:
        return False


def _skip_children_for_node(node) -> bool:
    """True when capturing *node* should stop at its top-level parameter interface.

    Locked HDAs and custom (non-$HFS) HDAs expose their controls at the HDA
    boundary; serializing hundreds of internal SOP/VOP nodes even when unlocked
    creates huge preset files and slows down saving.
    """
    if _is_locked_hda(node):
        return True
    try:
        defn = node.type().definition()
        lib_path = defn.libraryFilePath() if defn is not None else ''
    except Exception:
        return False
    if not lib_path or lib_path == 'Embedded':
        return False
    hfs = ''
    try:
        import hou
        hfs = hou.getenv('HFS') or ''
    except Exception:
        pass
    if not hfs:
        hfs = os.environ.get('HFS', '')
    if hfs:
        try:
            norm_lib = os.path.normcase(os.path.normpath(lib_path))
            norm_hfs = os.path.normcase(os.path.normpath(hfs)).rstrip('\\/') + os.sep
            if norm_lib.startswith(norm_hfs):
                return False
        except Exception:
            pass
    return True


def capture_for_asset(nodes, label: str) -> dict:
    """Capture a preset for one or more nodes belonging to a library asset.

    Works for HDAs, single nodes (wrangles, shaders), container networks
    (Karma Material Builders, Material Libraries, Subnets, Geo), and flat
    multi-node networks.
    """
    if not isinstance(nodes, (list, tuple)):
        nodes = [nodes]
    nodes = [n for n in nodes if n is not None]
    if not nodes:
        raise ValueError('Select at least one node to capture a preset.')

    root = nodes[0]
    root_parms, root_skipped = _capture_node_parms_dict(root)

    def _capture_children(container):
        child_map = {}
        if _skip_children_for_node(container):
            return child_map
        sub_children = getattr(container, 'allSubChildren', None)
        if not callable(sub_children):
            return child_map
        root_path = container.path().rstrip('/')
        for child in sub_children():
            try:
                c_parms, _ = _capture_node_parms_dict(child)
                if c_parms:
                    c_path = child.path()
                    rel = c_path[len(root_path) + 1:] if c_path.startswith(root_path + '/') else child.name()
                    child_map[rel] = {
                        'node_type': child.type().name(),
                        'parameters': c_parms,
                    }
            except Exception:
                continue
        return child_map

    child_parameters = _capture_children(root)

    node_presets = []
    if len(nodes) > 1:
        for n in nodes:
            np_parms, _ = _capture_node_parms_dict(n)
            np_children = _capture_children(n)
            node_presets.append({
                'node_name': n.name(),
                'node_type': n.type().name(),
                'category': n.type().category().name(),
                'parameters': np_parms,
                'child_parameters': np_children,
            })

    if not root_parms and not child_parameters and not any(
        np.get('parameters') or np.get('child_parameters') for np in node_presets
    ):
        raise ValueError('No supported parameter values were found on the selected node(s).')

    payload = {
        'soul_format': FORMAT,
        'id': uuid.uuid4().hex,
        'name': label.strip() or root.name(),
        'node_type': root.type().name(),
        'category': root.type().category().name(),
        'parameters': root_parms,
        'skipped_capture': root_skipped,
        'captured_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }
    if child_parameters:
        payload['child_parameters'] = child_parameters
    if node_presets:
        payload['node_presets'] = node_presets
    return payload


def _apply_parms_to_node(node, parms_dict: dict):
    """Apply a {parm_name: spec} dictionary to *node* safely.

    Returns (applied_names, skipped_pairs).
    """
    applied = []
    skipped = []
    if node is None or not parms_dict:
        return applied, skipped
    for name, spec in parms_dict.items():
        try:
            parm = node.parm(name)
            if parm is None:
                skipped.append((name, 'missing parameter'))
                continue
            if _kind(parm) != spec.get('kind'):
                skipped.append((name, 'different parameter type'))
                continue
            if parm.isLocked():
                skipped.append((name, 'locked'))
                continue
            if parm.keyframes():
                skipped.append((name, 'animated or driven by an expression'))
                continue
            if spec.get('kind') == 'Menu' and list(parm.parmTemplate().menuItems()) != spec.get('menu', []):
                skipped.append((name, 'different menu choices'))
                continue
            _set(parm, spec['kind'], spec['value'])
            applied.append(name)
        except Exception as exc:
            skipped.append((name, str(exc)))
            continue
    return applied, skipped


def apply_to_asset_nodes(target_nodes, preset_data: dict) -> dict:
    """Apply a preset captured by ``capture_for_asset`` (or ``capture``) onto
    the newly placed node(s) of an asset."""
    import hou
    if not preset_data or not isinstance(preset_data, dict):
        return {'applied': [], 'skipped': []}
    if not isinstance(target_nodes, (list, tuple)):
        target_nodes = [target_nodes]
    target_nodes = [n for n in target_nodes if n is not None]
    if not target_nodes:
        return {'applied': [], 'skipped': []}

    applied = []
    skipped = []
    preset_name = preset_data.get('name', 'Preset')
    with hou.undos.group('SoulAssetLib: Apply Preset ' + str(preset_name)):
        node_presets = preset_data.get('node_presets')
        if node_presets and len(target_nodes) > 1:
            remaining = list(target_nodes)
            for np_spec in node_presets:
                orig_name = np_spec.get('node_name', '')
                orig_type = np_spec.get('node_type', '')
                match = next((n for n in remaining if n.name() == orig_name), None)
                if match is None:
                    match = next((n for n in remaining if n.type().name() == orig_type), None)
                if match is None and remaining:
                    match = remaining[0]
                if match is not None:
                    if match in remaining:
                        remaining.remove(match)
                    a, s = _apply_parms_to_node(match, np_spec.get('parameters', {}))
                    applied.extend(a)
                    skipped.extend(s)
                    for rel_path, c_spec in (np_spec.get('child_parameters') or {}).items():
                        child_node = getattr(match, 'node', lambda _p: None)(rel_path)
                        if child_node is not None:
                            ca, cs = _apply_parms_to_node(child_node, c_spec.get('parameters', {}))
                            applied.extend(ca)
                            skipped.extend(cs)
        else:
            root = target_nodes[0]
            a, s = _apply_parms_to_node(root, preset_data.get('parameters', {}))
            applied.extend(a)
            skipped.extend(s)
            for rel_path, c_spec in (preset_data.get('child_parameters') or {}).items():
                child_node = getattr(root, 'node', lambda _p: None)(rel_path)
                if child_node is not None:
                    ca, cs = _apply_parms_to_node(child_node, c_spec.get('parameters', {}))
                    applied.extend(ca)
                    skipped.extend(cs)
    return {'applied': applied, 'skipped': skipped}


def asset_presets_file(asset_path) -> Path:
    """Return the hidden sidecar JSON path storing presets for *asset_path*."""
    p = Path(asset_path)
    return p.parent / '.soulassetlib-presets' / (p.name + '.presets.json')


def list_asset_presets(asset_path) -> list:
    """Return all saved presets for *asset_path*, ordered by name."""
    if not asset_path:
        return []
    sidecar = asset_presets_file(asset_path)
    if not sidecar.is_file():
        return []
    try:
        raw = json.loads(sidecar.read_text(encoding='utf-8'))
        items = raw.get('presets', []) if isinstance(raw, dict) else []
        valid = [
            item for item in items
            if isinstance(item, dict) and item.get('name')
        ]
        return sorted(valid, key=lambda r: r.get('name', '').casefold())
    except Exception:
        return []


def get_asset_preset(asset_path, preset_name: str):
    """Return the preset dict named *preset_name* for *asset_path*, or None."""
    if not asset_path or not preset_name:
        return None
    presets_list = list_asset_presets(asset_path)
    for p in presets_list:
        if p.get('name') == preset_name:
            return p
    target_lower = preset_name.casefold()
    for p in presets_list:
        if p.get('name', '').casefold() == target_lower:
            return p
    return None


def _write_asset_presets_list(asset_path, presets_list: list) -> None:
    sidecar = asset_presets_file(asset_path)
    if not presets_list:
        try:
            if sidecar.is_file():
                sidecar.unlink()
        except OSError:
            pass
        return
    dest = sidecar.parent
    dest.mkdir(parents=True, exist_ok=True)
    payload = {'soul_format': 'soul-asset-presets-v1', 'presets': presets_list}
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=dest, suffix='.tmp', delete=False) as stream:
        temporary = Path(stream.name)
        json.dump(payload, stream, indent=2, allow_nan=False)
    try:
        os.replace(temporary, sidecar)
    finally:
        temporary.unlink(missing_ok=True)


def save_asset_preset(asset_path, preset_data: dict) -> dict:
    """Save or overwrite a preset by name under *asset_path*."""
    if not asset_path:
        raise ValueError('Missing asset path for preset.')
    name = (preset_data.get('name') or '').strip()
    if not name:
        raise ValueError('Preset name cannot be empty.')
    existing = list_asset_presets(asset_path)
    updated = False
    payload = dict(preset_data, name=name)
    if not payload.get('id'):
        payload['id'] = uuid.uuid4().hex
    for i, item in enumerate(existing):
        if item.get('name', '').casefold() == name.casefold():
            payload['id'] = item.get('id') or payload['id']
            existing[i] = payload
            updated = True
            break
    if not updated:
        existing.append(payload)
    _write_asset_presets_list(asset_path, existing)
    try:
        from soul_asset_browser.preset_index import invalidate_preset_index
        invalidate_preset_index(str(asset_path))
    except Exception:
        pass
    return payload


def rename_asset_preset(asset_path, old_name: str, new_name: str) -> bool:
    """Rename preset *old_name* to *new_name* for *asset_path*."""
    new_name = (new_name or '').strip()
    if not asset_path or not old_name or not new_name or new_name.casefold() == 'default':
        return False
    existing = list_asset_presets(asset_path)
    target_idx = next(
        (i for i, item in enumerate(existing) if item.get('name', '').casefold() == old_name.casefold()),
        None,
    )
    if target_idx is None:
        return False
    # Remove any colliding target with new_name (if different index)
    filtered = [
        item for i, item in enumerate(existing)
        if i == target_idx or item.get('name', '').casefold() != new_name.casefold()
    ]
    for item in filtered:
        if item.get('name', '').casefold() == old_name.casefold():
            item['name'] = new_name
            break
    _write_asset_presets_list(asset_path, filtered)
    try:
        from soul_asset_browser.preset_index import invalidate_preset_index
        invalidate_preset_index(str(asset_path))
    except Exception:
        pass
    return True


def delete_asset_preset(asset_path, preset_name: str) -> bool:
    """Delete preset *preset_name* from *asset_path*."""
    if not asset_path or not preset_name:
        return False
    existing = list_asset_presets(asset_path)
    remaining = [
        item for item in existing
        if item.get('name', '').casefold() != preset_name.casefold()
    ]
    if len(remaining) == len(existing):
        return False
    _write_asset_presets_list(asset_path, remaining)
    try:
        from soul_asset_browser.preset_index import invalidate_preset_index
        invalidate_preset_index(str(asset_path))
    except Exception:
        pass
    return True


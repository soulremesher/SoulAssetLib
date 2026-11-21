"""
node_serializer.py — generic Houdini node tree serializer/deserializer.

Captures any network container (redshift_vopnet, octane_vopnet, subnet, geo, etc.)
as a JSON file and rebuilds it from that file.  No renderer-specific logic.
"""
import contextlib
import json
import os

import hou


# Category name → wrapper container type used when flat-loading a selection
# into a parent that cannot host that category directly.
_WRAPPER_FOR_CATEGORY = {
    'Sop':      'geo',
    'Vop':      'matnet',
    'Shop':     'matnet',
    'Dop':      'dopnet',
    'Cop2':     'cop2net',
    'Chop':     'chopnet',
    'Lop':      'lopnet',
    'Rop':      'ropnet',
    'TopNet':   'topnet',
    'Driver':   'ropnet',
}


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def serialize_node_tree(root_node):
    """Return a JSON-serialisable dict representing *root_node* and all its children.

    *root_node* is the network container (e.g. a redshift_vopnet or geo node).
    Its children are captured; the container itself is described by
    ``root_network_type`` and ``root_name`` so it can be recreated on load.
    """
    nodes = []
    for child in root_node.children():
        try:
            nodes.append(_serialize_node(child))
        except Exception:
            pass  # skip unserializable children silently

    connections = _collect_connections(root_node)

    spare = []
    for pt in root_node.spareParms():
        spare.append(_parm_template_to_dict(pt.parmTemplate()))

    root_material_flag = False
    with contextlib.suppress(Exception):
        root_material_flag = bool(root_node.isMaterialFlagSet())

    return {
        'schema_version':    2,
        'root_network_type': root_node.type().name(),
        'root_name':         root_node.name(),
        'root_material_flag': root_material_flag,
        'spare_parms':       spare,
        'extra_folders':     _serialize_extra_folders(root_node),
        'parms':             _serialize_parms(root_node),
        'nodes':             nodes,
        'connections':       connections,
        'network_boxes':     _serialize_network_boxes(root_node),
    }


def save_node_tree(root_node, filepath):
    from soul_pipeline.material_networks import save
    return save([root_node], filepath, material_only=False)


def serialize_nodes(nodes):
    """Serialise a flat list of sibling nodes + their inter-connections.

    Use when the user wants to save a loose selection (e.g. a group of SOPs in
    /obj/geo1) as one asset without wrapping them in a container node. On load
    the nodes are recreated directly in the target parent.
    """
    nodes = list(nodes)
    if not nodes:
        raise ValueError('serialize_nodes: empty selection')
    # Validate all siblings live in the same parent — otherwise
    # inter-connections aren't meaningful.
    parents = {n.parent() for n in nodes}
    if len(parents) > 1:
        raise ValueError('serialize_nodes: all nodes must share a parent')
    parent = parents.pop()
    serialised = []
    for n in nodes:
        with contextlib.suppress(Exception):
            serialised.append(_serialize_node(n))
    return {
        'schema_version':         2,
        'mode':                   'flat',
        'source_parent_category': parent.childTypeCategory().name() if parent else '',
        'nodes':                  serialised,
        'connections':            _collect_connections_among(nodes),
        'network_boxes':          _serialize_network_boxes(parent, member_filter=set(nodes)) if parent else [],
    }


def save_nodes(nodes, filepath):
    from soul_pipeline.material_networks import save
    return save(nodes, filepath, material_only=False)


def _python_components(p) -> list:
    return [i for i, lang in enumerate(p.get('languages') or []) if lang == 'python']


def _is_python_parm(p) -> bool:
    return p.get('language') == 'python' or bool(_python_components(p))


def _is_python_menu(t) -> bool:
    # _create_parm_template rebuilds any language it cannot resolve as Python, so only an explicit Hscript is safe
    return bool(t.get('item_generator_script')) and t.get('item_generator_script_language') != 'Hscript'


def _templates(data) -> list:
    out = list(data.get('spare_parms', []))
    for folder in data.get('extra_folders', []):
        out.extend(folder.get('parm_templates', []))
    return out


def _has_python_expressions(data) -> bool:
    return (any(_is_python_parm(p) for p in data.get('parms', []))
            or any(_is_python_menu(t) for t in _templates(data))
            or any(_has_python_expressions(n) for n in data.get('nodes', [])))


def _strip_python_expressions(data) -> None:
    kept = []
    for p in data.get('parms', []):
        if p.get('language') == 'python':
            continue
        py = _python_components(p)
        if py:
            exprs = [None if i in py else e for i, e in enumerate(p.get('expressions') or [])]
            if not any(e is not None for e in exprs):
                continue
            p = dict(p, expressions=exprs,
                     languages=['hscript' if lang == 'python' else lang for lang in p['languages']])
        kept.append(p)
    data['parms'] = kept
    for t in _templates(data):
        if _is_python_menu(t):
            t.pop('item_generator_script', None)
            t.pop('item_generator_script_language', None)
    for n in data.get('nodes', []):
        _strip_python_expressions(n)


def _python_expressions_allowed() -> bool:
    try:
        return hou.isUIAvailable()
    except Exception:
        return False


def load_node_tree(filepath, parent_node):
    """Recreate a previously serialised network inside *parent_node*.

    Creates a new container node of ``root_network_type``, populates it with
    the serialised children, and returns the container node.

    If ``parent_node`` (typically ``hou.pwd()``) does not support the node
    type — e.g. the NE is showing ``/obj`` but the saved type is a material
    builder — the function falls back to ``/mat`` then ``/obj`` so the node
    always lands somewhere usable.
    """
    with open(filepath, 'r', encoding='utf-8') as f:
        data = json.load(f)
    if data.get('soul_format') == 'soul-native-material-network-v1':
        from soul_pipeline.material_networks import load
        imported = load(filepath, parent_node)
        return imported[0] if len(imported) == 1 else parent_node
    if _has_python_expressions(data) and not _python_expressions_allowed():
        _strip_python_expressions(data)

    # Flat mode: a loose sibling selection — no container, just drop the nodes
    # into the current parent directly. If the current parent can't host this
    # node category (e.g. flat SOP group dropped at /obj), auto-wrap them in a
    # matching container (geo / matnet / subnet).
    resolved_filepath = str(os.path.abspath(filepath)) if filepath else ''
    if data.get('mode') == 'flat':
        target = parent_node if parent_node is not None else hou.node('/obj')
        src_cat = data.get('source_parent_category', '')
        try:
            tgt_cat = target.childTypeCategory().name()
        except Exception:
            tgt_cat = ''
        # Offset incoming positions so duplicates land next to existing nodes
        # instead of stacking on top of them.
        _offset_flat_positions(target, data)
        if src_cat and tgt_cat and src_cat != tgt_cat:
            wrap_type = _WRAPPER_FOR_CATEGORY.get(src_cat)
            if wrap_type is None:
                raise hou.OperationFailed(
                    'Cannot import flat {} selection into {} context — no '
                    'wrapper container known for this category.'.format(
                        src_cat, tgt_cat))
            wrapper_name = data.get('nodes', [{}])[0].get('name', 'imported')
            container = target.createNode(wrap_type, wrapper_name + '_net')
            _populate_container(container, data)
            _flag_terminal_output(container)
            if resolved_filepath:
                with contextlib.suppress(Exception):
                    container.setUserData('soul_asset_path', resolved_filepath)
            return container
        before_flat = set(target.children()) if target is not None else set()
        _populate_container(target, data)
        if resolved_filepath and target is not None:
            for c in target.children():
                if c not in before_flat:
                    with contextlib.suppress(Exception):
                        c.setUserData('soul_asset_path', resolved_filepath)
        return target

    net_type  = data['root_network_type']
    net_name  = data.get('root_name', 'imported')

    resolved_parent = _resolve_parent(net_type, parent_node)
    # Container: run_init_scripts=False because we're about to populate it
    # ourselves and don't want default children/wires fighting our data.
    container = resolved_parent.createNode(
        net_type, net_name, run_init_scripts=False)
    if container.name() != net_name:
        with contextlib.suppress(Exception):
            container.setName(net_name, unique_name=True)

    _populate_container(container, data)
    _flag_terminal_output(container)
    if resolved_filepath:
        with contextlib.suppress(Exception):
            container.setUserData('soul_asset_path', resolved_filepath)
    return container


def _offset_flat_positions(target, data):
    """Shift every top-level node position in *data* so the incoming group
    sits to the right of whatever already exists in *target*.

    Mutates data['nodes'] in place. No-op if there are no existing siblings
    or no positioned nodes in the payload.
    """
    existing = list(target.children()) if target is not None else []
    if not existing:
        return
    positioned = [n for n in data.get('nodes', []) if n.get('position')]
    if not positioned:
        return
    try:
        existing_max_x = max(c.position()[0] for c in existing)
    except Exception:
        return
    incoming_min_x = min(n['position'][0] for n in positioned)
    margin = 3.0
    dx = (existing_max_x + margin) - incoming_min_x
    if dx <= 0:
        return
    for n in data.get('nodes', []):
        pos = n.get('position')
        if pos:
            n['position'] = [pos[0] + dx, pos[1]]


def _flag_terminal_output(container):
    """Set display/render flag on the terminal OUT null of a SOP container.

    On rebuild, Houdini leaves the flag on whichever child was created last
    (often the import File SOP). We prefer the OUT null at the end of the
    main chain so the network previews its final result.
    """
    try:
        if container.childTypeCategory() != hou.sopNodeTypeCategory():
            return
    except Exception:
        return
    children = container.children()
    if not children:
        return
    # If any child already carries an explicit display flag (restored from
    # JSON), trust the user's saved choice and skip the heuristic.
    try:
        if any(c.isDisplayFlagSet() for c in children):
            return
    except Exception:
        pass
    # Prefer a null node whose name starts with OUT and which has no outputs.
    candidates = [
        c for c in children
        if c.type().name() == 'null'
        and c.name().upper().startswith('OUT')
        and not c.outputs()
    ]
    # Fallback: any null with no outputs.
    if not candidates:
        candidates = [
            c for c in children
            if c.type().name() == 'null' and not c.outputs()
        ]
    # Fallback: any child with no outputs (terminal of main chain).
    if not candidates:
        candidates = [c for c in children if not c.outputs()]
    if not candidates:
        return
    target = candidates[0]
    try:
        target.setDisplayFlag(True)
        target.setRenderFlag(True)
    except Exception:
        pass


def _populate_container(container, data):
    """Recreate child nodes + wires inside *container* from serialised *data*."""
    # Restore parm folders grafted onto the container itself (e.g. the
    # OGLTextures folder added to redshift_vopnet) before applying values.
    if data.get('root_material_flag'):
        with contextlib.suppress(Exception):
            container.setMaterialFlag(True)
    _apply_extra_folders(container, data.get('extra_folders', []))
    _apply_spare_parms(container, data.get('spare_parms', []))
    for p in data.get('parms', []):
        _apply_parm(container, p)

    node_map = {}
    for n in data.get('nodes', []):
        try:
            # If this child has its own nested network data, suppress init
            # scripts (we'll populate it); otherwise run them so leaf VOP
            # nodes register conditional input slots (RS bump, etc.).
            has_nested = bool(n.get('nodes'))
            node = container.createNode(
                n['type'], n['name'],
                run_init_scripts=not has_nested)
            if node.name() != n['name']:
                with contextlib.suppress(Exception):
                    node.setName(n['name'], unique_name=True)
            if n.get('position'):
                node.setPosition(hou.Vector2(*n['position']))
            if n.get('color'):
                with contextlib.suppress(Exception):
                    node.setColor(hou.Color(tuple(n['color'])))
            if n.get('material_flag'):
                with contextlib.suppress(Exception):
                    node.setMaterialFlag(True)
            if n.get('display_flag'):
                with contextlib.suppress(Exception):
                    node.setDisplayFlag(True)
            if n.get('render_flag'):
                with contextlib.suppress(Exception):
                    node.setRenderFlag(True)
            if n.get('shape'):
                with contextlib.suppress(Exception):
                    node.setUserData('nodeshape', n['shape'])
            # Recreate spare/extra parm folders BEFORE applying values so
            # ogl_tex1 etc. exist on the freshly created node.
            _apply_extra_folders(node, n.get('extra_folders', []))
            _apply_spare_parms(node, n.get('spare_parms', []))
            for p in n.get('parms', []):
                _apply_parm(node, p)
            if has_nested:
                _populate_container(node, n)
            node_map[n['name']] = node
        except Exception:
            pass  # missing node type — skip gracefully

    # Wire connections after all nodes exist.
    # Primary: named connector (stable across RS/Octane/Karma versions).
    # Fallback: numeric index (covers nodes without named inputs).
    # Sort by (destination, input index) so multi-input nodes (e.g. merge SOP)
    # have their inputs wired in ascending order — ``setInput(N, ...)`` on a
    # node whose current input count is < N silently no-ops, so an out-of-order
    # wire to index 1 before index 0 would drop the connection entirely.
    sorted_conns = sorted(
        data.get('connections', []),
        key=lambda c: (c.get('to_node', ''), c.get('to_input_index', 0)),
    )
    for conn in sorted_conns:
        from_node = node_map.get(conn.get('from_node'))
        to_node   = node_map.get(conn.get('to_node'))
        if from_node is None or to_node is None:
            continue
        from_out = conn.get('from_output', 0)
        to_idx   = conn.get('to_input_index', 0)
        to_name  = conn.get('to_input_name', '')
        wired = False
        if to_name:
            try:
                to_node.setNamedInput(to_name, from_node, from_out)
                wired = True
            except Exception:
                pass
        if not wired:
            with contextlib.suppress(Exception):
                to_node.setInput(to_idx, from_node, from_out)

    _apply_network_boxes(container, data.get('network_boxes', []), node_map)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _resolve_parent(net_type, preferred):
    """Return the best parent node that can create *net_type* as a child.

    Material builders (vopnets, matnets, …) must never land inside another
    Vop/Shop context — nesting them causes RS/Octane to restructure or destroy
    the parent network.  So we filter out any VOP/Shop candidate and try
    ``/mat`` first, then the (non-VOP) preferred node, then ``/obj``.

    The type-existence check uses ``hou.nodeType(category, name)`` rather than
    ``category.nodeTypes()[name]`` so that short names match versioned/
    namespaced entries (e.g. ``redshift_vopnet`` finds ``redshift_vopnet::2.0``).
    """
    # Skip preferred if it IS a Vop/Shop node itself (i.e. navigated inside a
    # material builder).  A matnet container whose *children* are VOPs is fine —
    # we check the node's own type category, not its childTypeCategory.
    safe_preferred = None
    if preferred is not None:
        try:
            if preferred.type().category().name() not in ('Vop', 'Shop'):
                safe_preferred = preferred
        except Exception:
            safe_preferred = preferred

    for candidate in filter(None, [safe_preferred, hou.node('/mat'), hou.node('/obj')]):
        try:
            if hou.nodeType(candidate.childTypeCategory(), net_type) is not None:
                return candidate
        except Exception:
            continue
    return preferred  # last resort — let createNode raise its own error


# ---------------------------------------------------------------------------
# Serialization helpers
# ---------------------------------------------------------------------------

def _serialize_node(node):
    pos = node.position()
    entry = {
        'name':     node.name(),
        'type':     node.type().name(),
        'position': [pos[0], pos[1]],
        'parms':    _serialize_parms(node),
    }
    # User-set colour override (only when the node is non-default coloured).
    try:
        if node.isGenericFlagSet(hou.nodeFlag.Colored):
            c = node.color()
            entry['color'] = [c.rgb()[0], c.rgb()[1], c.rgb()[2]]
    except Exception:
        try:
            c = node.color()
            entry['color'] = [c.rgb()[0], c.rgb()[1], c.rgb()[2]]
        except Exception:
            pass
    # Material flag (Karma mtlx subnets etc.)
    try:
        if node.isMaterialFlagSet():
            entry['material_flag'] = True
    except Exception:
        pass
    # Display / render flag — captured per node so multi-container saves
    # round-trip the user's chosen displayed SOP, instead of always
    # falling back to the terminal-OUT heuristic on load.
    try:
        if node.isDisplayFlagSet():
            entry['display_flag'] = True
    except Exception:
        pass
    try:
        if node.isRenderFlagSet():
            entry['render_flag'] = True
    except Exception:
        pass
    # User-set shape, if any.
    try:
        shape = node.userData('nodeshape')
        if shape:
            entry['shape'] = shape
    except Exception:
        pass
    # Spare parms (e.g. the OGLTextures folder we graft onto material nodes)
    # aren't part of the node type template, so they must be recreated on load
    # before their values can be applied.
    try:
        spares = list(node.spareParms())
    except Exception:
        spares = []
    if spares:
        seen = set()
        spare_entries = []
        for sp in spares:
            # A ramp/multiparm's instance parms (tr1pos, tr1interp, …) are
            # generated by their parent template, never independently
            # creatable. Recreating them as standalone spares collides with the
            # names the rebuilt parent generates, truncating it to its default
            # key count — silently wrong data, worse than the parm going missing.
            try:
                if sp.isMultiParmInstance():
                    continue
            except Exception:
                pass
            pt = sp.parmTemplate()
            name = pt.name()
            if name in seen:
                continue
            seen.add(name)
            spare_entries.append(_parm_template_to_dict(pt))
        entry['spare_parms'] = spare_entries
    extra_folders = _serialize_extra_folders(node)
    if extra_folders:
        entry['extra_folders'] = extra_folders
    # Recurse into container nodes (matnets, geos, subnets, vopnets, …) so
    # nested networks round-trip with their contents and wires intact.
    try:
        children = node.children()
    except Exception:
        children = ()
    if children:
        nested = []
        for c in children:
            with contextlib.suppress(Exception):
                nested.append(_serialize_node(c))
        entry['nodes']         = nested
        entry['connections']   = _collect_connections(node)
        entry['network_boxes'] = _serialize_network_boxes(node)
    return entry


def _serialize_parms(node):
    result = []
    seen_tuples = set()

    for parm in node.parms():
        pt = parm.parmTemplate()

        # Skip hidden parms
        if pt.isHidden():
            continue

        ptuple = parm.tuple()

        # Multi-component parm (color3, vector3, …) — emit once via the tuple
        if len(ptuple) > 1:
            tname = ptuple.name()
            if tname not in seen_tuples:
                seen_tuples.add(tname)
                entry = _serialize_parm_tuple(ptuple)
                if entry is not None:
                    result.append(entry)
            continue

        # Single-component parm
        name    = parm.name()
        pt_type = pt.type()

        # Ramp
        if pt_type == hou.parmTemplateType.Ramp:
            with contextlib.suppress(Exception):
                result.append({'name': name, 'ramp': _ramp_to_list(parm.evalAsRamp())})
            continue

        # Expression — record the language or a Python expression restores as
        # Hscript (red parm); omitted for Hscript so older files stay byte-stable.
        try:
            expr = parm.expression()
        except hou.OperationFailed:
            expr = None
        if expr is not None:
            entry = {'name': name, 'expression': expr}
            try:
                if parm.expressionLanguage() == hou.exprLanguage.Python:
                    entry['language'] = 'python'
            except Exception:
                pass
            result.append(entry)
            continue

        # Value — skip if at default
        try:
            is_path = _is_path_parm(pt)
            is_string = pt.type() == hou.parmTemplateType.String
            val = parm.unexpandedString() if is_string else parm.eval()
            default = pt.defaultValue()
            if isinstance(default, (list, tuple)) and len(default) == 1:
                default = default[0]
            if val == default:
                continue
            entry = {'name': name, 'value': val}
            if is_path:
                entry['is_path'] = True
            result.append(entry)
        except Exception:
            pass

    return result


def _serialize_parm_tuple(ptuple):
    """Serialise a multi-component parm tuple (e.g. color3, vector3) as one entry."""
    pt = ptuple.parmTemplate()

    # Per-component expressions (any subset of components may be expressions)
    exprs = []
    langs = []
    any_expr = False
    for parm in ptuple:
        try:
            expr = parm.expression()
        except hou.OperationFailed:
            exprs.append(None)
            langs.append(None)
            continue
        exprs.append(expr)
        try:
            langs.append('python' if parm.expressionLanguage() == hou.exprLanguage.Python
                         else None)
        except Exception:
            langs.append(None)
        any_expr = True
    if any_expr:
        entry = {'name': ptuple.name(), 'expressions': exprs,
                 'values': [None if expr is not None else (parm.unexpandedString() if pt.type() == hou.parmTemplateType.String else parm.eval())
                            for parm, expr in zip(ptuple, exprs)]}
        if any(langs):
            entry['languages'] = langs
        return entry

    try:
        is_path = _is_path_parm(pt)
        if pt.type() == hou.parmTemplateType.String:
            vals = []
            for p in ptuple:
                try:
                    vals.append(p.unexpandedString())
                except Exception:
                    vals.append(p.eval())
        else:
            vals = [p.eval() for p in ptuple]
        defaults = list(pt.defaultValue())
        if vals == defaults:
            return None
        entry = {'name': ptuple.name(), 'value': vals}
        if is_path:
            entry['is_path'] = True
        return entry
    except Exception:
        return None


def _collect_connections(root_node):
    """Serialise all internal wires among the direct children of *root_node*."""
    return _collect_connections_among(root_node.children())


def _collect_connections_among(nodes):
    """Serialise wires where both endpoints are in *nodes*.

    Notes on Houdini's NodeConnection naming (confusing but important):
      - conn.outputNode()  = DOWNSTREAM destination
      - conn.inputNode()   = UPSTREAM source (= child being iterated)
      - conn.outputIndex() = OUTPUT-port index on the source
      - conn.inputIndex()  = INPUT-port index on the destination
    """
    children_set = set(nodes)
    connections  = []
    for child in children_set:
        for conn in child.outputConnections():
            dest = conn.outputNode()          # downstream destination
            if dest not in children_set:
                continue
            from_out = conn.outputIndex()     # source's output port
            dest_in  = conn.inputIndex()      # destination's input port
            in_name = out_name = ''
            with contextlib.suppress(Exception):
                in_name = dest.inputName(dest_in) or ''
            with contextlib.suppress(Exception):
                out_name = child.outputName(from_out) or ''
            connections.append({
                'from_node':        child.name(),
                'from_output':      from_out,
                'from_output_name': out_name,
                'to_node':          dest.name(),
                'to_input_index':   dest_in,
                'to_input_name':    in_name,
            })
    return connections


def _serialize_network_boxes(parent, member_filter=None):
    """Serialise the network boxes belonging to *parent*.

    If *member_filter* is given (a set of nodes — used by flat-mode saves),
    only boxes whose members intersect the filter are emitted, and only the
    intersecting member names are stored.
    """
    result = []
    try:
        boxes = parent.networkBoxes()
    except Exception:
        return result
    for box in boxes:
        try:
            members = list(box.nodes())
            if member_filter is not None:
                members = [m for m in members if m in member_filter]
                if not members:
                    continue
            entry = {'name': box.name(), 'members': [m.name() for m in members]}
            with contextlib.suppress(Exception):
                entry['comment'] = box.comment() or ''
            try:
                pos = box.position()
                entry['position'] = [pos[0], pos[1]]
            except Exception:
                pass
            try:
                size = box.size()
                entry['size'] = [size[0], size[1]]
            except Exception:
                pass
            try:
                c = box.color().rgb()
                entry['color'] = [c[0], c[1], c[2]]
            except Exception:
                pass
            result.append(entry)
        except Exception:
            pass
    return result


def _apply_network_boxes(parent, box_entries, node_map):
    """Recreate network boxes inside *parent* from serialised entries."""
    if not box_entries:
        return
    for entry in box_entries:
        try:
            box = parent.createNetworkBox(entry.get('name') or None)
        except Exception:
            continue
        try:
            if entry.get('comment'):
                box.setComment(entry['comment'])
        except Exception:
            pass
        try:
            if entry.get('position'):
                box.setPosition(hou.Vector2(*entry['position']))
        except Exception:
            pass
        try:
            if entry.get('size'):
                box.setSize(hou.Vector2(*entry['size']))
        except Exception:
            pass
        try:
            if entry.get('color'):
                box.setColor(hou.Color(tuple(entry['color'])))
        except Exception:
            pass
        for mname in entry.get('members', []):
            node = node_map.get(mname)
            if node is None:
                continue
            with contextlib.suppress(Exception):
                box.addNode(node)


def _ramp_to_list(ramp):
    bases     = ramp.basis()
    positions = ramp.keys()
    values    = ramp.values()
    result = []
    for i, pos in enumerate(positions):
        val = values[i]
        if isinstance(val, (hou.Vector2, hou.Vector3, hou.Vector4)):
            val = list(val)
        elif isinstance(val, (tuple, list)):
            val = list(val)
        basis_name = bases[i].name() if hasattr(bases[i], 'name') else str(bases[i])
        result.append({'pos': pos, 'value': val, 'basis': basis_name})
    return result


def _is_path_parm(pt):
    """Return True for string parms that should be captured *unexpanded* — file
    references (preserve $HIP/$JOB) and node references (preserve relative
    paths like ``../matnet/shader`` that ``eval()`` would otherwise resolve
    against the saving context)."""
    try:
        if pt.type() != hou.parmTemplateType.String:
            return False
        st = pt.stringType()
        return st in (
            hou.stringParmType.FileReference,
            hou.stringParmType.NodeReference,
            hou.stringParmType.NodeReferenceList,
        )
    except Exception:
        return False


def _parm_template_to_dict(pt):
    """Capture a spare parm template as a plain dict (best-effort).

    Stores enough info to recreate common types (String, Toggle, Float, Int,
    Menu, Ramp) via ``_create_parm_template``.
    """
    try:
        default = pt.defaultValue()
        if isinstance(default, (tuple, list)):
            default = list(default)
    except AttributeError:
        default = None  # FolderSetParmTemplate and similar have no defaultValue
    data = {
        'name':    pt.name(),
        'label':   pt.label(),
        'type':    pt.type().name(),
        'default': default,
    }
    with contextlib.suppress(Exception):
        data['num_components'] = pt.numComponents()
    with contextlib.suppress(Exception):
        data['look'] = pt.look().name()
    with contextlib.suppress(Exception):
        data['naming_scheme'] = pt.namingScheme().name()
    if isinstance(pt, hou.StringParmTemplate):
        with contextlib.suppress(Exception):
            data['string_type'] = pt.stringType().name()
        with contextlib.suppress(Exception):
            data['file_type'] = pt.fileType().name()
    with contextlib.suppress(Exception):
        items = pt.menuItems()
        if items:
            data['menu_items'] = list(items)
            data['menu_labels'] = list(pt.menuLabels())
    with contextlib.suppress(Exception):
        # StringReplace is the editable-text-plus-presets form; rebuilding it as
        # a plain Normal menu locks the field to the captured items
        data['menu_type'] = pt.menuType().name()
    with contextlib.suppress(Exception):
        if pt.isButtonStrip():
            data['is_button_strip'] = True
    with contextlib.suppress(Exception):
        script = pt.itemGeneratorScript()
        if script:
            data['item_generator_script'] = script
            data['item_generator_script_language'] = \
                pt.itemGeneratorScriptLanguage().name()
    with contextlib.suppress(Exception):
        if pt.type() == hou.parmTemplateType.Ramp:
            # a ramp's Float/Color kind reads off parmType(); the instance has
            # no rampParmType(), despite the constructor keyword being named so
            data['ramp_parm_type'] = pt.parmType().name()
    return data


# the types _create_parm_template can rebuild — _serialize_extra_folders filters
# on this, so a type missing here is dropped at SAVE time and cannot be recovered
_RECREATABLE_PARM_TYPES = ('String', 'Toggle', 'Float', 'Int', 'Menu', 'Ramp')


def _create_parm_template(d):
    """Recreate a hou.ParmTemplate from a dict produced by _parm_template_to_dict."""
    tname   = d.get('type', '')
    name    = d['name']
    label   = d.get('label', name)
    default = d.get('default')
    ncomp   = d.get('num_components', 1) or 1

    menu_kwargs = {}
    if d.get('menu_items'):
        menu_kwargs['menu_items'] = tuple(d['menu_items'])
        menu_kwargs['menu_labels'] = tuple(d.get('menu_labels') or ())

    pt = None
    try:
        if tname == 'String':
            string_type = getattr(hou.stringParmType,
                                  d.get('string_type', 'Regular'),
                                  hou.stringParmType.Regular)
            if isinstance(default, list):
                dflt = tuple(default)
            elif default is None:
                dflt = ('',) * ncomp
            else:
                dflt = (default,) * ncomp
            pt = hou.StringParmTemplate(
                name, label, ncomp,
                default_value=dflt,
                string_type=string_type,
                **menu_kwargs)
            ftype_name = d.get('file_type')
            if ftype_name:
                with contextlib.suppress(Exception):
                    pt.setFileType(getattr(hou.fileType, ftype_name))
        elif tname == 'Toggle':
            pt = hou.ToggleParmTemplate(
                name, label,
                default_value=bool(default) if default is not None else False)
        elif tname == 'Float':
            if isinstance(default, list):
                dflt = tuple(default)
            elif default is None:
                dflt = (0.0,) * ncomp
            else:
                dflt = (float(default),) * ncomp
            pt = hou.FloatParmTemplate(name, label, ncomp, default_value=dflt)
        elif tname == 'Int':
            if isinstance(default, list):
                dflt = tuple(default)
            elif default is None:
                dflt = (0,) * ncomp
            else:
                dflt = (int(default),) * ncomp
            pt = hou.IntParmTemplate(name, label, ncomp, default_value=dflt,
                                     **menu_kwargs)
        elif tname == 'Menu':
            # a menu with neither items nor a generator script would rebuild as
            # a permanently empty dropdown — dropping it keeps the old, honest
            # behaviour instead of showing an unusable control
            if not menu_kwargs.get('menu_items') \
                    and not d.get('item_generator_script'):
                return None
            pt = hou.MenuParmTemplate(
                name, label,
                menu_kwargs.get('menu_items', ()),
                menu_labels=menu_kwargs.get('menu_labels', ()),
                default_value=int(default) if default is not None else 0)
        elif tname == 'Ramp':
            ramp_type = getattr(hou.rampParmType,
                                d.get('ramp_parm_type', 'Float'),
                                hou.rampParmType.Float)
            pt = hou.RampParmTemplate(
                name, label, ramp_type,
                default_value=int(default) if default is not None else 2)
    except Exception:
        return None
    if pt is None:
        return None

    look_name = d.get('look')
    if look_name:
        look = getattr(hou.parmLook, look_name, None)
        if look is not None:
            with contextlib.suppress(Exception):
                pt.setLook(look)
    scheme_name = d.get('naming_scheme')
    if scheme_name:
        scheme = getattr(hou.parmNamingScheme, scheme_name, None)
        if scheme is not None:
            with contextlib.suppress(Exception):
                pt.setNamingScheme(scheme)
    mtype_name = d.get('menu_type')
    if mtype_name:
        mtype = getattr(hou.menuType, mtype_name, None)
        if mtype is not None:
            with contextlib.suppress(Exception):
                pt.setMenuType(mtype)
    if d.get('is_button_strip'):
        with contextlib.suppress(Exception):
            pt.setAsButtonStrip()
    script = d.get('item_generator_script')
    if script:
        with contextlib.suppress(Exception):
            pt.setItemGeneratorScript(script)
            lang = getattr(hou.scriptLanguage,
                           d.get('item_generator_script_language', 'Python'),
                           None)
            if lang is not None:
                pt.setItemGeneratorScriptLanguage(lang)
    return pt


def _collect_type_folder_labels(node_type):
    """Return the set of folder labels defined by *node_type*'s default ptg at
    the top level (both standalone FolderParmTemplate and folders inside any
    top-level FolderSetParmTemplate)."""
    labels = set()
    try:
        ptg = node_type.parmTemplateGroup()
        entries = list(ptg.entries())
    except Exception:
        return labels
    for e in entries:
        if isinstance(e, hou.FolderParmTemplate):
            with contextlib.suppress(Exception):
                labels.add(e.label())
        elif isinstance(e, hou.FolderSetParmTemplate):
            try:
                for lbl in e.folderNames():
                    labels.add(lbl)
            except Exception:
                pass
    return labels


def _serialize_extra_folders(node):
    """Capture top-level folders on *node*'s live parmTemplateGroup that aren't
    defined by its node type — e.g. the OGLTextures folder grafted onto a
    redshift_vopnet by add_or_update_OGLTextures, or any user-added spare
    folder. Each entry is ``{name, label, parm_templates: [...]}``.

    Tab folders appended after node creation may be merged by Houdini into a
    ``FolderSetParmTemplate`` together with the type's built-in tabs — so we
    walk both standalone ``FolderParmTemplate`` entries and the folders inside
    any top-level ``FolderSetParmTemplate``.
    """
    result = []
    try:
        ptg = node.parmTemplateGroup()
    except Exception:
        return result
    type_folder_labels = _collect_type_folder_labels(node.type())

    def _emit(folder_pt, after_name):
        try:
            fname = folder_pt.name()
            flabel = folder_pt.label()
        except Exception:
            return
        # Skip folders that are part of the type's default ptg — match by
        # label (the user-visible name), which is stable across FolderSet
        # merging, rather than by internal name.
        if flabel in type_folder_labels:
            return
        try:
            children = [_parm_template_to_dict(p) for p in folder_pt.parmTemplates()]
        except Exception:
            children = []
        children = [c for c in children
                    if c.get('type') in _RECREATABLE_PARM_TYPES]
        if not children:
            return
        try:
            ftype_name = folder_pt.folderType().name()
        except Exception:
            ftype_name = 'Tabs'
        result.append({
            'name':           fname,
            'label':          flabel,
            'folder_type':    ftype_name,
            'after':          after_name,
            'parm_templates': children,
        })

    try:
        entries = list(ptg.entries())
    except Exception:
        return result

    for idx, e in enumerate(entries):
        prev_name = ''
        if idx > 0:
            with contextlib.suppress(Exception):
                prev_name = entries[idx - 1].name()
        if isinstance(e, hou.FolderParmTemplate):
            _emit(e, prev_name)
        elif isinstance(e, hou.FolderSetParmTemplate):
            # A FolderSet bundles sibling Tab folders. Look up each folder by
            # label via findFolder so we get a real FolderParmTemplate we can
            # introspect independently.
            try:
                folder_labels = list(e.folderNames())
            except Exception:
                folder_labels = []
            for flabel in folder_labels:
                if flabel in type_folder_labels:
                    continue
                try:
                    fpt = ptg.findFolder((flabel,))
                except Exception:
                    fpt = None
                if fpt is None:
                    try:
                        fpt = ptg.findFolder(flabel)
                    except Exception:
                        fpt = None
                if fpt is not None:
                    _emit(fpt, prev_name)
    return result


def _apply_extra_folders(node, folders):
    """Recreate captured extra folders on *node*."""
    if not folders:
        return
    try:
        ptg = node.parmTemplateGroup()
    except Exception:
        return
    added = False
    for f in folders:
        # Skip if a folder with this label already exists (handles folders
        # that have been merged into a FolderSet).
        flabel = f.get('label', f.get('name', ''))
        exists = False
        if flabel:
            try:
                if ptg.findFolder((flabel,)) is not None:
                    exists = True
            except Exception:
                pass
        if not exists and f.get('name'):
            try:
                if node.parm(f['name']) is not None or node.parmTuple(f['name']) is not None:
                    # A parm inside this folder already lives on the node.
                    # Not a reliable existence check for the folder itself,
                    # so ignore.
                    pass
            except Exception:
                pass
        if exists:
            continue
        ftype = getattr(hou.folderType, f.get('folder_type', 'Tabs'), hou.folderType.Tabs)
        folder = hou.FolderParmTemplate(
            f.get('name', 'extra'),
            f.get('label', f.get('name', 'Extra')),
            folder_type=ftype,
        )
        for child in f.get('parm_templates', []):
            pt = _create_parm_template(child)
            if pt is not None:
                folder.addParmTemplate(pt)
        # Insert after the captured anchor entry if we can find it; otherwise
        # append at the end.
        anchor_name = f.get('after', '')
        anchor = None
        if anchor_name:
            try:
                for e in ptg.entries():
                    if e.name() == anchor_name:
                        anchor = e
                        break
            except Exception:
                anchor = None
        try:
            if anchor is not None:
                ptg.insertAfter(anchor, folder)
            else:
                ptg.append(folder)
        except Exception:
            try:
                ptg.append(folder)
            except Exception:
                continue
        added = True
    if added:
        with contextlib.suppress(Exception):
            node.setParmTemplateGroup(ptg)


def _apply_spare_parms(node, spare_entries):
    """Graft a list of serialised spare parms onto *node* in a dedicated folder."""
    if not spare_entries:
        return
    ptg = node.parmTemplateGroup()
    folder = hou.FolderParmTemplate(
        'soul_spare', 'Imported', folder_type=hou.folderType.Tabs)
    added = False
    for entry in spare_entries:
        # Skip if the parm already exists on the node (built-in or type default).
        if node.parm(entry['name']) is not None or node.parmTuple(entry['name']) is not None:
            continue
        pt = _create_parm_template(entry)
        if pt is None:
            continue
        folder.addParmTemplate(pt)
        added = True
    if added:
        ptg.append(folder)
        with contextlib.suppress(Exception):
            node.setParmTemplateGroup(ptg)


# ---------------------------------------------------------------------------
# Deserialisation helpers
# ---------------------------------------------------------------------------

def _apply_parm(node, p):
    """Apply one serialised parm entry to *node*."""
    name = p.get('name', '')

    if 'expressions' in p:
        ptuple = node.parmTuple(name)
        if ptuple is None:
            return
        langs = p.get('languages') or []
        for i, (component, expr) in enumerate(zip(ptuple, p['expressions'])):
            if expr is None:
                values = p.get('values', [])
                if i < len(values):
                    component.set(values[i])
                continue
            try:
                # explicit Hscript, never None: the session default may be Python, and the gate only vets 'python'
                component.setExpression(expr, language=(
                    hou.exprLanguage.Python
                    if i < len(langs) and langs[i] == 'python' else hou.exprLanguage.Hscript))
            except Exception:
                pass
        return

    if 'expression' in p:
        parm = node.parm(name) or node.parmTuple(name)
        if parm is None:
            return
        _lang = hou.exprLanguage.Python if p.get('language') == 'python' else hou.exprLanguage.Hscript
        try:
            if isinstance(parm, hou.ParmTuple):
                for component in parm:
                    with contextlib.suppress(Exception):
                        component.setExpression(p['expression'], language=_lang)
            else:
                parm.setExpression(p['expression'], language=_lang)
        except Exception:
            pass
        return

    if 'ramp' in p:
        parm = node.parm(name)
        if parm is None:
            return
        try:
            keyframes = p['ramp']
            positions = [k['pos']   for k in keyframes]
            values    = [k['value'] for k in keyframes]
            bases     = [_basis_from_name(k['basis']) for k in keyframes]
            # Convert list values back to tuples for colour ramps
            values = [tuple(v) if isinstance(v, list) else v for v in values]
            parm.set(hou.Ramp(bases, positions, values))
        except Exception:
            pass
        return

    if 'value' in p:
        val = p['value']
        # Try parm tuple first (multi-component)
        ptuple = node.parmTuple(name)
        if ptuple is not None and isinstance(val, list):
            with contextlib.suppress(Exception):
                ptuple.set(tuple(val))
            return
        parm = node.parm(name)
        if parm is None:
            return
        try:
            if isinstance(val, list):
                parm.set(tuple(val))
            else:
                parm.set(val)
        except Exception:
            pass


def _basis_from_name(name):
    """Convert a basis name string back to a hou.rampBasis constant."""
    mapping = {
        'constant':    hou.rampBasis.Constant,
        'linear':      hou.rampBasis.Linear,
        'catmullrom':  hou.rampBasis.CatmullRom,
        'monotonecubic': hou.rampBasis.MonotoneCubic,
        'bezier':      hou.rampBasis.Bezier,
        'bspline':     hou.rampBasis.BSpline,
        'hermite':     hou.rampBasis.Hermite,
    }
    return mapping.get(name.lower(), hou.rampBasis.Linear)

import hashlib
import json
import math
import os
import shutil
import struct
import sys
from urllib.parse import unquote

from .base import _expand_path
from .. import fs_utils


_MAP_CHANNELS = {
    'map_kd': 'basecolor', 'map_ks': 'specular', 'map_d': 'opacity',
    'map_ke': 'emissive', 'map_pr': 'roughness', 'map_pm': 'metalness',
    'map_ns': 'glossiness', 'bump': 'bump', 'map_bump': 'bump',
    'norm': 'normal', 'map_kn': 'normal', 'disp': 'displacement',
}
_OPTION_COUNTS = {
    '-bm': 1, '-boost': 1, '-clamp': 1, '-blendu': 1, '-blendv': 1,
    '-cc': 1, '-imfchan': 1, '-texres': 1, '-type': 1, '-mm': 2,
    '-o': 3, '-s': 3, '-t': 3,
}

_FBX_EXTS = ('.fbx',)

_GLTF_EXTS = ('.gltf', '.glb')

# What H22's glTF SOP stamps per primitive when material import is on
# (`materialnameattrib`'s default). It is the only per-primitive material identity
# the importer offers, and only in Flattened Geometry mode.
GLTF_MATERIAL_ATTRIB = 'gltf_material_name'

# Entry metadata that means a vendor path already owns this asset's materials.
_VENDOR_MATERIAL_KEYS = ('_reader', 'channels', 'mat_channels')


def gltf_material_names_available() -> bool:
    """True when this Houdini's glTF SOP can stamp per-primitive material names.

    H22 ships the glTF 2.0 SOP, which has `materialnameattrib` + `enablematerialimport`.
    H20.5/H21 ship only the glTF 1.0 SOP, which has NEITHER, so a generic glTF there has
    no material identity to key slots on. Reading its materials anyway is worse than not
    reading them: the specs are keyed by material name while the only probeable attribute
    holds mesh names, so nothing matches and the loader builds one blank material per mesh
    AND stops consulting the folder's texture set, turning one textured material into N
    untextured ones. The reader therefore applies only where its identity can exist.

    Imported lazily and tolerantly: this module is also exercised without Houdini.
    """
    try:
        import hou
    except ImportError:
        return True
    try:
        # Any gltf-typed SOP may carry it, and an unversioned name does not reliably
        # answer to the version createNode() would actually resolve (H22's
        # nodeType('gltf') is the 1.0 definition while createNode('gltf') is the 2.0
        # one) — so sweep the family rather than trusting the bare name. nodeTypes()
        # yields NAMES, not objects.
        category = hou.sopNodeTypeCategory()
        for listed in category.nodeTypes():
            name = listed if isinstance(listed, str) else listed.name()
            if name != 'gltf' and not name.startswith('gltf::'):
                continue
            node_type = category.nodeType(name)
            if node_type is None:
                continue
            if any(t.name() == 'materialnameattrib' for t in node_type.parmTemplates()):
                return True
        return False
    except Exception:
        # Fail CLOSED. Returning True here would silently re-enable the reader on a
        # Houdini whose SOP cannot stamp the attribute — the exact regression this
        # gate exists to prevent. A broken probe must instead cost the feature on
        # H22, where test_obj_mtl_houdini.py::check_gltf catches it loudly.
        return False


def gltf_slot_attrib(metadata, material_names=None) -> str:
    """The slot attribute a generic glTF/GLB model needs, or '' for anything else.

    '' means "use the loader preference as before" — an OBJ, a vendor glTF (whose
    metadata already carries its materials), or a Houdini whose glTF SOP cannot stamp
    material names (:func:`gltf_material_names_available`), where the probe has nothing
    to key on and must keep the behaviour it had before this reader existed. One
    predicate decides both the import flag and the slot probe, because turning material
    import on also authors `shop_materialpath` as '.', which would otherwise win every
    probe and collapse the asset to a single nameless slot.
    """
    md = metadata or {}
    if not md.get('file', '').lower().endswith(_GLTF_EXTS):
        return ''
    if any(md.get(key) for key in _VENDOR_MATERIAL_KEYS):
        return ''
    if material_names is None:
        material_names = gltf_material_names_available()
    if not material_names:
        return ''
    return GLTF_MATERIAL_ATTRIB


def _stamp(path):
    try:
        st = os.stat(path)
        return st.st_mtime_ns, st.st_size
    except OSError:
        return None


def _tokens(value):
    value = value.replace('\\', '/')
    tokens = []
    position = 0
    while position < len(value):
        if value[position].isspace():
            position += 1
            continue
        start = position
        quote = value[position]
        if quote == '#':
            break
        if quote in ('"', "'"):
            end = value.find(quote, position + 1)
            if end >= 0 and (end + 1 == len(value) or value[end + 1].isspace()):
                tokens.append(value[position + 1:end])
                position = end + 1
                continue
            if quote == '"':
                raise ValueError(value)
        while position < len(value) and not value[position].isspace():
            position += 1
        tokens.append(value[start:position])
    return tokens


def _map_file(value):
    tokens = _tokens(value)
    options = {}
    while tokens and tokens[0].startswith('-'):
        option = tokens.pop(0).lower()
        count = _OPTION_COUNTS.get(option)
        if count is None:
            return '', {}, False
        args = []
        for _ in range(count):
            if not tokens:
                break
            if option in ('-o', '-s', '-t'):
                try:
                    float(tokens[0])
                except ValueError:
                    break
            args.append(tokens.pop(0))
        if not args or (option not in ('-o', '-s', '-t') and len(args) != count):
            return '', {}, False
        options[option] = args
    defaults = {'-boost': ['1'], '-clamp': ['off'], '-blendu': ['on'],
                '-blendv': ['on'], '-cc': ['off'], '-mm': ['0', '1']}
    supported = all(
        key in ('-bm', '-texres')
        or (key in ('-o', '-t') and all(float(v) == 0 for v in args))
        or (key == '-s' and all(float(v) == 1 for v in args))
        or args == defaults.get(key)
        for key, args in options.items())
    return ' '.join(tokens), options, supported


def _model_source(metadata):
    """The model file an entry will actually import.

    A grouped LOD asset keeps ``metadata['file']`` on the first LOD while ``selected_lod`` picks
    another — the same substitution :func:`model_bake_plan` and the LOP loader make. Reading the
    first file's material graph would bind its textures to the picked LOD's geometry.
    """
    md = metadata or {}
    src = md.get('file', '')
    # FBX only: every other route resolves its source exactly as it did, and this function is
    # reached from shared code (`material_stamp`, `copy_references`, `cache_fresh`).
    if md.get('selected_lod') is None or not src.lower().endswith(_FBX_EXTS):
        return src
    chosen = next((d for d in (md.get('lods') or [])
                   if d.get('lod') == md['selected_lod'] and d.get('fbx')), None)
    return chosen['fbx'] if chosen else src


def _reference_resolver(root, watched):
    """``(resolve, references)`` for *root* — one resolver shared by every generic model route.

    An authored path wins. A missing one recovers only through a UNIQUE case-insensitive basename
    inside *root*, excluding generated ``usd`` trees and linked folders; a name that is ambiguous,
    or a folder walk that could not complete, resolves to ``''`` so the caller reports it instead
    of guessing. *watched* collects every path and folder the answer depended on, so a cached
    result can be invalidated by stat alone; *references* keeps the ``(reference, anchor, source)``
    triples a move or copy has to re-point at the destination.
    """
    index = None
    index_ok = True
    references = []

    def index_error(_error):
        nonlocal index_ok
        index_ok = False

    def resolve(reference, anchor):
        nonlocal index
        reference = reference.replace('\\', '/')
        authored = os.path.normpath(os.path.join(anchor, reference))
        watched[authored] = _stamp(authored)
        if os.path.isfile(authored):
            references.append((reference, anchor, authored))
            return authored
        if index is None:
            index = {}
            real_root = os.path.realpath(root)
            for folder, dirs, names in os.walk(root, onerror=index_error, followlinks=False):
                watched[folder] = _stamp(folder)
                dirs[:] = [d for d in dirs if d.casefold() != 'usd' and not os.path.islink(os.path.join(folder, d))
                           and os.path.commonpath((real_root, os.path.realpath(os.path.join(folder, d)))) == real_root]
                for name in names:
                    path = os.path.join(folder, name)
                    if not os.path.islink(path):
                        index.setdefault(name, []).append(path)
        if not index_ok:
            return ''
        name = os.path.basename(reference)
        matches = index.get(name)
        if not matches:
            matches = [p for n, paths in index.items() if n.casefold() == name.casefold() for p in paths]
        if matches and len(matches) == 1:
            watched[matches[0]] = _stamp(matches[0])
            references.append((reference, anchor, matches[0]))
            return matches[0]
        return ''

    return resolve, references


def _native_reader():
    # Retired hardening seam (2026-10-12): only a native Free build still in the field supplies
    # this reader, and it is looked up by name so a panel reload cannot lose the binding.
    loader = sys.modules.get(__package__.rsplit('.', 1)[0] + '.asset_loader')
    reader = getattr(loader, '_catalog_obj_mtl_read', None) if loader is not None else None
    if reader is None:
        return None
    if (type(reader).__name__ != 'cython_function_or_method'
            or getattr(reader, '__module__', None) != loader.__name__):
        raise PermissionError('This asset is not in the current catalog.')
    return reader


def _read_lines(path):
    reader = _native_reader()
    if reader is not None:
        for line in reader(path):
            yield line.strip()
        return
    # Latin-1 preserves source bytes while the text reader normalizes all newline styles.
    with open(path, encoding='latin-1') as stream:
        for line in stream:
            line = line.encode('latin-1')
            try:
                yield line.decode('utf-8-sig').strip()
            except UnicodeDecodeError:
                yield line.decode('cp1252', errors='replace').strip()


def materials(entry):
    """(slot specs, source dependencies, issues) for a generic model — an OBJ with the MTL it
    declares, or an FBX's own material graph — resolved lazily."""
    md = entry.metadata or {}
    src = md.get('file', '')
    if (entry.asset_type != 'model'
            or md.get('_reader') not in (None, '', 'polyhaven')
            or md.get('channels') or md.get('mat_channels')):
        return {}, {}, []
    src = _model_source(md)
    lowered = src.lower()
    if lowered.endswith(_GLTF_EXTS):
        return _gltf_materials(entry, src)
    if lowered.endswith(_FBX_EXTS):
        return _fbx_materials(entry, src)
    if not lowered.endswith('.obj'):
        return {}, {}, []
    src = _expand_path(src)
    cached = getattr(entry, '_obj_mtl_cache', None)
    if cached and len(cached) == 4 and cached[0] == src and all(_stamp(p) == st for p, st in cached[1].items()):
        return cached[2]
    if not os.path.isfile(src) or fs_utils.is_online_only(src):
        return {}, {}, []
    root = os.path.dirname(src)
    watched = {src: _stamp(src), root: _stamp(root)}
    resolve, references = _reference_resolver(root, watched)

    issues = []
    deps = {}
    specs = {}
    read_failed = False

    def material_lines(path):
        nonlocal read_failed
        try:
            yield from _read_lines(path)
        except OSError:
            read_failed = True
            issues.append(path)

    try:
        libraries = []
        for line in _read_lines(src):
            parts = line.split(None, 1)
            if len(parts) == 2 and parts[0].lower() == 'mtllib':
                value = parts[1]
                try:
                    tokens = _tokens(value)
                except ValueError:
                    issues.append(value)
                    continue
                if len(tokens) > 1 and resolve(' '.join(tokens), root):
                    tokens = [' '.join(tokens)]
                libraries.extend(tokens)
        for reference in dict.fromkeys(libraries):
            mtl = resolve(reference, root)
            if not mtl:
                issues.append(reference)
                continue
            deps['dep_mtl_{}'.format(len(deps))] = mtl
            if fs_utils.is_online_only(mtl):
                issues.append(reference)
                continue
            blender = False
            current = None
            blocked_channels = set()
            for line in material_lines(mtl):
                if line.startswith('# Blender '):
                    blender = True
                if not line or line.startswith('#'):
                    continue
                parts = line.split(None, 1)
                if parts[0].lower() == 'newmtl':
                    current = None
                    blocked_channels = set()
                if len(parts) != 2:
                    if parts[0].lower() == 'newmtl':
                        issues.append(line)
                    continue
                key, value = parts[0].lower(), parts[1]
                if key == 'newmtl':
                    try:
                        name = ' '.join(_tokens(value))
                    except ValueError:
                        issues.append(value)
                        continue
                    if not name:
                        issues.append(line)
                        continue
                    if name in specs:
                        issues.append(name)
                        specs[name] = {'textures': {}, 'params': {}}
                        current = None
                    else:
                        current = specs.setdefault(name, {'textures': {}, 'params': {}})
                    continue
                if current is None:
                    continue
                try:
                    ss = current['params'].setdefault('standard_surface', {})
                    if key in _MAP_CHANNELS or key == 'map_refl':
                        filename, options, supported = _map_file(value)
                        if not filename:
                            issues.append(value)
                            continue
                        channel = _MAP_CHANNELS.get(key)
                        # Blender exports roughness, metallic and normal through legacy MTL map fields.
                        if blender:
                            channel = {'map_ns': 'roughness', 'map_refl': 'metalness',
                                       'bump': 'normal', 'map_bump': 'normal'}.get(key, channel)
                        elif key in ('bump', 'map_bump', 'map_ns', 'map_refl'):
                            from .user import _detect_channel_prefix_res
                            detected = _detect_channel_prefix_res(os.path.splitext(os.path.basename(filename))[0])[0]
                            if detected == {'bump': 'normal', 'map_bump': 'normal',
                                            'map_ns': 'roughness', 'map_refl': 'metalness'}[key]:
                                channel = detected
                        path = resolve(filename, os.path.dirname(mtl))
                        if channel is None:
                            if path:
                                deps['dep_map_{}'.format(len(deps))] = path
                            else:
                                issues.append(filename)
                            continue
                        if not supported:
                            issues.append(value)
                            continue
                        if channel in current['textures'] or channel in blocked_channels:
                            current['textures'].pop(channel, None)
                            blocked_channels.add(channel)
                            issues.append(filename)
                            continue
                        if not path:
                            issues.append(filename)
                            continue
                        current['textures'][channel] = path
                        if '-bm' in options and channel == 'normal':
                            strength = float(options['-bm'][0])
                            if math.isfinite(strength):
                                current['params']['normal_map'] = {'strength': strength}
                        elif '-bm' in options and channel == 'bump':
                            issues.append(value)
                    elif key == 'kd':
                        color = [float(v) for v in _tokens(value)]
                        if len(color) == 3 and all(math.isfinite(v) and 0 <= v <= 1 for v in color):
                            ss['base_color'] = color
                            current['params'].setdefault('texture_factors', {})['base_color'] = color
                    elif key in ('d', 'tr', 'pr', 'pm', 'ni', 'ns'):
                        scalar = _tokens(value)
                        val = float(scalar[1] if key == 'd' and len(scalar) == 2 and scalar[0] == '-halo' else value)
                        if not math.isfinite(val):
                            continue
                        if key in ('d', 'tr') and 0 <= val <= 1:
                            if key == 'd' or 'opacity' not in ss:
                                ss['opacity'] = val if key == 'd' else 1 - val
                                current['params'].setdefault('texture_factors', {})['opacity'] = ss['opacity']
                        elif key in ('pr', 'pm') and 0 <= val <= 1:
                            parm = 'specular_roughness' if key == 'pr' else 'metalness'
                            ss[parm] = val
                            current['params'].setdefault('texture_factors', {})[parm] = val
                        elif key == 'ni' and val > 0:
                            ss['specular_IOR'] = val
                        elif key == 'ns' and 0 <= val <= 1000 and 'specular_roughness' not in ss:
                            ss['specular_roughness'] = (1 - math.sqrt(val / 1000) if blender
                                                        else math.sqrt(2 / (val + 2)))
                except (ValueError, OverflowError):
                    issues.append(value)
    except OSError:
        issues.append(src)
    except ValueError:
        issues.append(src)
    for spec in specs.values():
        ss = spec['params'].get('standard_surface', {})
        factors = spec['params'].get('texture_factors', {})
        if ('roughness' in spec['textures'] or 'glossiness' in spec['textures']) and 'specular_roughness' not in factors:
            ss.pop('specular_roughness', None)
    result = specs, deps, sorted(set(issues))
    if not read_failed and not any(fs_utils.is_online_only(p) for p in deps.values()):
        entry._obj_mtl_cache = src, watched, result, references
    return result


def reference_paths(entry):
    specs, deps, _issues = materials(entry)
    return set(deps.values()) | {p for spec in specs.values() for p in spec['textures'].values()}


def copy_references(entry, target, copied=None):
    specs, deps, issues = materials(entry)
    if issues:
        raise FileNotFoundError(issues[0])
    paths = reference_paths(entry)
    if not paths:
        return
    copied = copied if copied is not None else {}
    root = os.path.dirname(_expand_path(_model_source(entry.metadata)))
    # materials() declines to cache when a texture is online-only, so the references
    # may legitimately be absent — notably for a glTF, whose textures are the only
    # things that can be remote (the OBJ path records that as an issue instead).
    cached = getattr(entry, '_obj_mtl_cache', None)
    references = cached[3] if cached and len(cached) == 4 else []
    norm = lambda p: os.path.normcase(os.path.normpath(p))
    real_root = norm(os.path.realpath(root))
    real_target = norm(os.path.realpath(target))
    try:
        nested = real_target != real_root and os.path.commonpath((real_root, real_target)) == real_root
    except ValueError:
        nested = False
    if nested and any(norm(os.path.join(anchor, ref)) != norm(src)
                      for ref, anchor, src in references):
        raise OSError('Moving this asset here would make its material paths ambiguous.')

    def within_target(path):
        try:
            return os.path.commonpath((real_target, norm(os.path.realpath(path)))) == real_target
        except ValueError:
            return False

    planned = {}
    destinations = {}
    for path in paths:
        try:
            relative = os.path.relpath(path, root)
        except ValueError:
            relative = os.path.basename(path)
        if relative == '..' or relative.startswith('..' + os.sep):
            relative = os.path.basename(path)
        destination = os.path.normpath(os.path.join(target, relative))
        if not within_target(destination):
            raise OSError('Material files would be copied outside the destination folder.')
        key = norm(destination)
        if (key in planned and norm(planned[key]) != norm(path)
                or key in copied and norm(copied[key]) != norm(path)
                or os.path.exists(destination) and key not in copied
                or key == norm(os.path.join(target, os.path.basename(entry.metadata['file'])))):
            raise FileExistsError(destination)
        planned[key] = path
        destinations[norm(path)] = destination
    anchors = {norm(root): target}
    anchors.update({norm(os.path.dirname(src)): os.path.dirname(destinations[norm(src)])
                    for src in deps.values()})
    index = None
    for reference, anchor, source in references:
        if norm(source) not in destinations:
            continue
        authored = norm(os.path.join(anchors[norm(anchor)], reference))
        resolved = planned.get(authored) or copied.get(authored)
        if resolved is None and os.path.isfile(authored):
            resolved = authored
        if resolved is None:
            if index is None:
                index = dict(copied, **planned)
                for folder, dirs, names in os.walk(target, followlinks=False):
                    dirs[:] = [d for d in dirs if d.casefold() != 'usd'
                               and not os.path.islink(os.path.join(folder, d))]
                    for name in names:
                        path = os.path.join(folder, name)
                        if not os.path.islink(path):
                            index.setdefault(norm(path), path)
            name = os.path.basename(reference)
            matches = [p for p in index if os.path.basename(p) == os.path.normcase(name)]
            if not matches:
                matches = [p for p in index if os.path.basename(p).casefold() == name.casefold()]
            if len(matches) == 1:
                resolved = index[matches[0]]
        if resolved is None or norm(resolved) != norm(source):
            raise FileExistsError(authored)
    previous = set(copied)
    try:
        for key, path in planned.items():
            if key not in copied:
                destination = destinations[norm(path)]
                if not within_target(destination):
                    raise OSError('Material files would be copied outside the destination folder.')
                os.makedirs(os.path.dirname(destination), exist_ok=True)
                copied[key] = path
                shutil.copy2(path, destination)
    except Exception:
        rollback_references(copied, previous)
        raise


def rollback_references(copied, previous):
    for destination in set(copied) - previous:
        try:
            os.remove(destination)
        except FileNotFoundError:
            pass
        copied.pop(destination)


def slot_params(entry, name, params):
    specs = materials(entry)[0]
    spec = specs.get(name)
    if spec is None:
        matches = [v for k, v in specs.items() if k.casefold() == name.casefold()]
        spec = matches[0] if len(matches) == 1 else {}
    source = (spec or {}).get('params', {})
    result = dict(source, **params)
    if source.get('standard_surface'):
        result['standard_surface'] = dict(source['standard_surface'], **params.get('standard_surface', {}))
    if source.get('texture_factors') and 'texture_factors' not in params:
        result['texture_factors'] = {key: result['standard_surface'].get(key, value)
                                     for key, value in source['texture_factors'].items()}
    return result


def cache_fresh(entry, cached):
    specs, deps, _issues = materials(entry)
    from .. import usd_baker
    # Not `not deps`: a format that declares its materials inside the model itself (an FBX graph)
    # has no sidecar to list, so specs without deps is exactly the case whose textures and recipe
    # stamp must still gate the cache.
    if not deps and not specs:
        md = entry.metadata or {}
        if md.get('_reader') or md.get('channels') or md.get('mat_channels'):
            return True
        source = md.get('file', '').lower()
        # An empty recipe is fresh only against a cache that holds no recipe either. An FBX whose
        # last texture was deleted resolves nothing now, and would otherwise keep the bake it
        # wrote back when it resolved one.
        if source.endswith(_FBX_EXTS) or source.endswith('.obj'):
            # Older Free adapters omit the stamp reader.
            stamp = getattr(usd_baker, 'read_material_stamp', None)
            return True if stamp is None else not stamp(cached, 'soulassetlib_obj_mtl')
        return True
    # glTF carries its materials inline, so `deps` is empty but the model file itself
    # is the dependency an edit moves — is_fresh_with_textures stamps it below.
    paths = dict(deps)
    for name, spec in specs.items():
        paths.update({'{}:{}'.format(name, ch): p for ch, p in spec['textures'].items()})
    # require_graph=False: every caller gates on graph identity before asking (`is_fresh_skel` for
    # a rigged bake), and a UsdSkel cache carries only the skel stamp — re-testing it here rejects
    # the bake on every load.
    if not usd_baker.is_fresh_with_textures(_expand_path(_model_source(entry.metadata)), cached, paths,
                                            require_graph=False):
        return False
    return usd_baker.read_material_stamp(cached, 'soulassetlib_obj_mtl') == material_stamp(entry)


def material_stamp(entry):
    specs, deps, _issues = materials(entry)
    if not deps and not specs:
        return ''
    root = os.path.dirname(_expand_path(_model_source(entry.metadata)))

    def relative(path):
        try:
            return os.path.relpath(path, root).replace('\\', '/')
        except ValueError:
            return path.replace('\\', '/')
    data = {name: {'params': spec['params'],
                   'textures': {ch: relative(p)
                                for ch, p in spec['textures'].items()}}
            for name, spec in specs.items()}
    return '1:' + hashlib.md5(json.dumps(data, sort_keys=True).encode('utf-8')).hexdigest()


# ---------------------------------------------------------------------------
# FBX: the file's own material graph
#
# An FBX names both its materials and the property each texture feeds, so unlike the OBJ path
# nothing below is inferred — not from a sibling MTL, not from a texture's filename. Only the
# reference is left unresolved, for the shared resolver above.
# ---------------------------------------------------------------------------

_FBX_MAGIC = b'Kaydara FBX Binary  \x00'
_FBX_HEADER = 23                      # the magic above (21 bytes) + 0x1A 0x00
_FBX_WIDE_VERSION = 7500              # record offsets widen from uint32 to uint64
_FBX_NODE_BUDGET = 200000
_FBX_PROPERTY_BUDGET = 10000
_FBX_STRING_CAP = 4096

_FBX_SCALARS = {b'Y': 2, b'C': 1, b'I': 4, b'F': 4, b'D': 8, b'L': 8}
_FBX_ARRAYS = frozenset((b'f', b'd', b'l', b'i', b'b'))

_FBX_TOP = frozenset((b'Objects', b'Connections'))
_FBX_OBJECT_TYPES = frozenset((b'Material', b'Texture', b'Video', b'LayeredTexture', b'Geometry'))
_FBX_OBJECT_CHILDREN = frozenset((b'RelativeFilename', b'RelPath', b'FileName', b'Properties70',
                                        b'ModelUVTranslation', b'ModelUVRotation', b'ModelUVScaling'))
_FBX_PATH_NODES = (b'RelativeFilename', b'RelPath', b'FileName')
# UV transforms a Texture may carry, with the identity each is a no-op at. Anything else
# repositions the map, which this reader does not reproduce — so the asset is declined.
_FBX_TRANSFORM_NODES = {b'Translation': (0.0, 0.0, 0.0),
                        b'Rotation': (0.0, 0.0, 0.0),
                        b'Scaling': (1.0, 1.0, 1.0),
                        b'ModelUVTranslation': (0.0, 0.0, 0.0),
                        b'ModelUVRotation': (0.0, 0.0, 0.0),
                        b'ModelUVScaling': (1.0, 1.0, 1.0)}

# Only a property that ALREADY IS the quantity its channel expects is mapped. `specular` is a
# WEIGHT channel in every builder, so a colour map on SpecularColor/Specular stays unmapped. A shininess
# exponent, a transparency sign and a ReflectionFactor map each need a numeric conversion or an
# exporter convention this reader has no evidence for, so they stay unmapped and their texture is
# dropped rather than wired to a wrong input — see KNOWN_ISSUES.
_FBX_CHANNELS = {
    'diffuse': 'basecolor', 'diffusecolor': 'basecolor',
    'basecolor': 'basecolor', 'base_color': 'basecolor',
    'bump': 'bump', 'bumpmap': 'bump',
    'normal': 'normal', 'normalmap': 'normal', 'normalcamera': 'normal',
    'metallic': 'metalness', 'metalness': 'metalness',
    'roughness': 'roughness',
    'emissive': 'emissive', 'emissivecolor': 'emissive',
    'displacement': 'displacement', 'height': 'displacement',
}


def _fbx_channel(property_name):
    """The PBR channel an FBX material property feeds, or '' for one we do not map.

    Slots arrive in several dialects — classic ``DiffuseColor``/``NormalMap``, Maya's
    ``Maya|baseColor``, 3ds Max's ``3dsMax|maps|texmap_diffuse`` — so the name is reduced to its
    last ``|``-separated segment before the lookup."""
    tail = property_name.rsplit('|', 1)[-1].strip().lower()
    if tail.startswith('texmap_'):
        tail = tail[len('texmap_'):]
    return _FBX_CHANNELS.get(tail, '')


def _fbx_property(stream, limit):
    """One file property's value; array and Raw payloads are skipped, never decoded.

    Nothing this reader needs lives in an array, and an embedded image is a Raw blob — so both
    are stepped over by their declared length, which also removes any decompression or
    large-allocation exposure from an untrusted file. *limit* is the enclosing record's end: a
    length that would carry the read past it is a malformed file, not a long payload, and aborting
    there is what stops an overlapping record from re-parsing the same bytes forever. A truncated
    or unknown property cannot be resynchronised either, so it aborts too — the caller falls back
    to geometry only."""
    code = stream.read(1)
    size = _FBX_SCALARS.get(code)
    if size is not None:
        data = stream.read(size)
        if len(data) != size:
            raise ValueError('truncated FBX property')
        if code == b'C':
            return data != b'\x00'
        if code in (b'Y', b'I', b'L'):
            return int.from_bytes(data, 'little', signed=True)
        return struct.unpack('<f' if code == b'F' else '<d', data)[0]
    if code in _FBX_ARRAYS:
        data = stream.read(12)
        if len(data) != 12:
            raise ValueError('truncated FBX array header')
        _count, _encoding, length = struct.unpack('<III', data)
        if length > limit - stream.tell():
            raise ValueError('FBX property runs past its record')
        stream.seek(length, 1)
        return None
    if code in (b'S', b'R'):
        data = stream.read(4)
        if len(data) != 4:
            raise ValueError('truncated FBX property header')
        length = struct.unpack('<I', data)[0]
        if length > limit - stream.tell():
            raise ValueError('FBX property runs past its record')
        if code == b'R' or length > _FBX_STRING_CAP:
            stream.seek(length, 1)
            return None
        data = stream.read(length)
        if len(data) != length:
            raise ValueError('truncated FBX string')
        return data
    raise ValueError('unsupported FBX property type {!r}'.format(code))


def _fbx_walk(stream, state, end, keep, visit):
    """Call *visit*(name, properties, node_end) for each direct child of the list ending at *end*.

    Properties are read only for a name in *keep*; every other node is skipped by its own end
    offset, so the Geometry block's vertex arrays are never read off disk. The stream is left at
    *node_end* after each visit, so a nested walk inside *visit* cannot desynchronise this one.

    A child's end offset is bounded by its own list's *end*, not just by EOF: a record claiming to
    reach past its parent let a nested walk consume later root records and then re-parse them from
    the parent's end — quadratic, and 4 million property reads on a 98 KB fixture."""
    header = 25 if state['wide'] else 13
    while stream.tell() < end:
        head = stream.read(header)
        if len(head) != header:
            raise ValueError('truncated FBX record')
        if state['wide']:
            node_end, count, _length, name_len = struct.unpack('<QQQB', head)
        else:
            node_end, count, _length, name_len = struct.unpack('<IIIB', head)
        if node_end == 0:
            return                                    # null record: the end of this child list
        if not stream.tell() < node_end <= end:
            raise ValueError('invalid FBX record offset')
        name = stream.read(name_len)
        if len(name) != name_len:
            raise ValueError('truncated FBX node name')
        if name not in keep:
            stream.seek(node_end)
            continue
        state['nodes'] += 1
        if state['nodes'] > _FBX_NODE_BUDGET:
            raise ValueError('FBX node budget exceeded')
        if count > _FBX_PROPERTY_BUDGET:
            raise ValueError('implausible FBX property count')
        properties = [_fbx_property(stream, node_end) for _ in range(count)]
        if stream.tell() > node_end:
            raise ValueError('FBX properties run past their record')
        visit(name, properties, node_end)
        stream.seek(node_end)


def _fbx_note_transform(name, values, out):
    """Append *name* to *out* when its three values move a map off the identity.

    The identity (a zero translation, a unit scaling) is a no-op and stays honour-able. Callers
    pass whichever spelling the file used: a ``Properties70`` ``P`` record carries its values from
    index 4 (``[name, type, subtype, flags, v1, v2, v3]``), a direct ``ModelUV*`` child from 0."""
    default = _FBX_TRANSFORM_NODES[name]
    numbers = [value for value in values if isinstance(value, (int, float))][:3]
    # A direct ModelUV* record carries only U and V, so two is the normal arity — requiring
    # three silently skipped every translation and scaling such a file declares.
    if len(numbers) < 2:
        return
    if any(abs(float(value) - expected) > 1e-6 for value, expected in zip(numbers, default)):
        out.append(name)


def _fbx_object_name(properties):
    """The display name of an FBX object, whose second property reads ``b'<Name>\\x00\\x01<Class>'``."""
    value = properties[1] if len(properties) > 1 else None
    if isinstance(value, bytes):
        return value.split(b'\x00', 1)[0].decode('utf-8', 'replace')
    return ''


def _fbx_object_reference(stream, state, node_end):
    """The file a Texture or Video node points at, preferring a relative filename.

    ``RelativeFilename`` is a child node in a 3ds Max export and a ``Properties70`` ``P`` entry in
    Maya's; a Video ``Clip`` carries the same name under ``RelPath``. An absolute ``FileName`` is
    the exporting artist's own path and is only a last resort.

    Returns ``(reference, transformed, uv_name)``. *transformed* is set when the node repositions
    the UVs this map is sampled with — keeping the filename and dropping a ``Translation``/
    ``Rotation``/``Scaling`` would bind the map at the wrong place — and *uv_name* is the UV set
    it selects, which only the geometry can place (see :func:`_fbx_uv_sets`)."""
    found = {}
    transform = []
    uv = []

    def visit(name, properties, child_end):
        if name == b'Properties70':
            def visit_property(prop_name, prop_values, _prop_end):
                if prop_name != b'P' or not prop_values:
                    return
                if (prop_values[0] in _FBX_PATH_NODES
                        and isinstance(prop_values[-1], bytes)):
                    found.setdefault(prop_values[0], prop_values[-1])
                elif prop_values[0] in _FBX_TRANSFORM_NODES:
                    _fbx_note_transform(prop_values[0], prop_values[4:], transform)
                elif prop_values[0] == b'UVSet' and isinstance(prop_values[-1], bytes):
                    uv.append(prop_values[-1].decode('utf-8', 'replace'))
            _fbx_walk(stream, state, child_end, {b'P'}, visit_property)
        elif name in _FBX_TRANSFORM_NODES:
            _fbx_note_transform(name, properties, transform)
        elif properties and isinstance(properties[0], bytes):
            found.setdefault(name, properties[0])

    _fbx_walk(stream, state, node_end, _FBX_OBJECT_CHILDREN, visit)
    for key in _FBX_PATH_NODES:
        value = found.get(key)
        if value:
            return value.decode('utf-8', 'replace'), bool(transform), (uv[0] if uv else '')
    return '', bool(transform), (uv[0] if uv else '')


def _fbx_uv_sets(stream, state, node_end, out):
    """Record the UV sets a Geometry declares: each ``LayerElementUV``'s own index and its ``Name``.

    The NAME does not imply the layer. A real Minotti export declares ``UVMap`` at index 0 and
    ``UVChannel_1`` at index 1, so a texture selecting ``UVChannel_1`` is authored against the
    second layout while the builders sample the first — the index has to come from the geometry."""
    def visit(_name, properties, layer_end):
        index = properties[0] if properties and isinstance(properties[0], int) else None

        def visit_child(name, child_properties, _child_end):
            if name == b'Name' and child_properties and isinstance(child_properties[0], bytes):
                out.setdefault(child_properties[0].decode('utf-8', 'replace'), set()).add(index)

        _fbx_walk(stream, state, layer_end, {b'Name'}, visit_child)

    _fbx_walk(stream, state, node_end, {b'LayerElementUV'}, visit)


def _fbx_declarations(stream):
    """``[(material, [(channel, reference)])]`` — an FBX's own material graph.

    Every Material object is reported, textured or not: a slot the geometry carries but no spec
    names is a slot nothing binds to, and the MTL path keeps its untextured materials for the same
    reason. The file names the material, the property each texture feeds and the texture itself,
    so the only thing left to a heuristic would be the path — and that is the shared resolver's
    job, not this one's. A property name we do not map is dropped, never guessed at.

    Returns ``(declarations, unsupported)``: *unsupported* is set when the file asks for something
    this reader cannot honour — a texture UV transform — so the caller declines the asset rather
    than build a material that samples a map in the wrong place."""
    stream.seek(0, os.SEEK_END)
    size = stream.tell()
    stream.seek(0)
    if stream.read(_FBX_HEADER)[:len(_FBX_MAGIC)] != _FBX_MAGIC:
        raise ValueError('not a binary FBX')
    version = stream.read(4)
    if len(version) != 4:
        raise ValueError('truncated FBX header')
    state = {'wide': struct.unpack('<I', version)[0] >= _FBX_WIDE_VERSION, 'nodes': 0}

    names = {}            # material uid -> name
    media = {}            # Texture/Video uid -> the reference that node declares
    kinds = {}            # Texture/Video uid -> its node type
    clips = {}            # Texture uid -> the Video uid feeding it
    links = []            # (child uid, parent uid, property name)
    uv_sets = {}          # UV set name -> the indices the geometry declares it at
    media_uv = {}         # Texture/Video uid -> the UV set it selects
    unsupported = []

    def visit_object(kind, properties, node_end):
        if kind == b'Geometry':
            _fbx_uv_sets(stream, state, node_end, uv_sets)
            return
        uid = properties[0] if properties and isinstance(properties[0], int) else None
        if uid is None:
            return
        if kind == b'Material':
            name = _fbx_object_name(properties)
            if name:
                names[uid] = name
            return
        kinds[uid] = kind
        reference, transformed, uv_name = _fbx_object_reference(stream, state, node_end)
        if reference:
            media[uid] = reference
        if uv_name:
            media_uv[uid] = uv_name
        if transformed:
            unsupported.append(kind)

    def visit_connection(_kind, properties, _node_end):
        if len(properties) < 3:
            return
        child, parent = properties[1], properties[2]
        if not isinstance(child, int) or not isinstance(parent, int):
            return
        if properties[0] == b'OP' and len(properties) > 3 and isinstance(properties[3], bytes):
            links.append((child, parent, properties[3].decode('utf-8', 'replace')))
        elif (properties[0] == b'OO' and kinds.get(parent) == b'Texture'
                and kinds.get(child) == b'Video'):
            clips[parent] = child

    def visit_root(name, _properties, node_end):
        if name == b'Objects':
            _fbx_walk(stream, state, node_end, _FBX_OBJECT_TYPES, visit_object)
        elif name == b'Connections':
            _fbx_walk(stream, state, node_end, {b'C'}, visit_connection)

    _fbx_walk(stream, state, size, _FBX_TOP, visit_root)

    fed = {}                                          # material uid -> [(channel, reference)]
    for texture_uid, material_uid, property_name in links:
        if material_uid not in names:
            continue
        channel = _fbx_channel(property_name)
        if not channel:
            continue                                  # unmapped slot: drop it, do not guess
        reference = media.get(texture_uid) or media.get(clips.get(texture_uid))
        if not reference:
            unsupported.append(property_name)
            continue
        fed.setdefault(material_uid, []).append((channel, reference, media_uv.get(texture_uid)))

    # Only a set the geometry places at index 0 is the layout the builders sample. A name the
    # geometry does not declare at all cannot be placed either, so it declines too.
    for uv_name in {uv for entries in fed.values() for _c, _r, uv in entries if uv}:
        if uv_sets.get(uv_name) != {0}:
            unsupported.append(uv_name)

    declared = []
    owners = {}
    for material_uid, name in names.items():
        owner = owners.setdefault(name, material_uid)
        if owner != material_uid:
            # Two Material objects sharing a name: the geometry slot is only the name, so they
            # cannot be told apart downstream either. First wins, the second is dropped.
            continue
        channels = []
        seen = set()
        for channel, reference, _uv in fed.get(material_uid, ()):
            if channel in seen:
                continue                              # two textures on one channel: first wins
            seen.add(channel)
            channels.append((channel, reference))
        declared.append((name, channels))
    return declared, bool(unsupported)


def _raw_stream(path):
    """An open seekable binary handle on *path*, or ``None`` when reading it is not lawful here.

    A native Free build's catalog reader yields text lines, so there is no lawful way to read a
    binary model there and an FBX stays geometry-only, exactly as it did before. The ordinary
    build reads the file itself. Returning the handle rather than the bytes lets the
    walk seek past Geometry instead of materialising a large model."""
    native = globals().get('_native_reader')
    if native is None or native() is not None:
        return None
    return open(path, 'rb')


def _fbx_materials(entry, src):
    """(slot specs, source dependencies, issues) for a generic FBX, resolved lazily.

    There is no sidecar declaration to list — the FBX carries its own graph — so *deps* stays
    empty and the textures hang off each spec. An edit to the FBX still re-bakes, because the FBX
    is the source the cache is dated against.

    Some cases deliberately decline and return nothing, because claiming an asset is what displaces
    the routes that already work for it. The rule is that this one may only ever **add** materials
    to an asset nothing else can serve:

    * an asset whose ``<stem>.fbm`` sidecar supplies channels — the exporter's own embedded-media
      folder, and what ``UserLibraryProvider.get_asset_files`` already reads. It is richer than a
      partial graph: a graph that resolved only ``DiffuseColor`` while ``ReflectionFactor`` stayed
      unmapped would otherwise cost the ``.fbm`` its specular map. Checked BEFORE the cache, so a
      sidecar that gains a map mid-session is not masked by a cached parse.

    Beyond those it **honours or declines**: a file asking for something this reader cannot
    reproduce — a texture UV transform, a mapped texture that does not resolve — declines the
    whole asset rather than building a material that samples the wrong image, or the right image in
    the wrong place. A graph that resolved nothing at all has nothing to add either. Declining is
    also what keeps relocation honest: an asset this route never claims has no references to
    validate, exactly as before.

    ``issues`` is always empty for this route: the list is treated as "a referenced file is
    missing" — it refuses a move in ``copy_references`` and prints an MTL-specific note — and a
    slot this reader simply cannot map is neither."""
    src = _expand_path(_model_source(entry.metadata) or src)
    from .user import _fbm_textures
    if _fbm_textures(src):
        return {}, {}, []
    # A picked LOD's own normal map is metadata this route cannot express, and claiming the asset
    # would drop it from the import and from the NAS dependency enumeration alike. Asked through
    # the provider's own predicate so the two cannot disagree about what a LOD normal is.
    lod_normal = getattr(entry.library, '_selected_lod_normal', None)
    if lod_normal is not None and lod_normal(entry):
        return {}, {}, []
    # One entry, several baked FBX files: the gallery and Solaris bake every LOD variant, and this
    # route speaks for a single file — claiming it would apply one LOD's textures to all of them,
    # and keep the others out of hydration and freshness. Declines until per-LOD graphs are read.
    lods = [d for d in (entry.metadata or {}).get('lods') or [] if d.get('fbx')]
    if len(lods) > 1 and (entry.metadata or {}).get('selected_lod') is None:
        return {}, {}, []
    cached = getattr(entry, '_obj_mtl_cache', None)
    if cached and len(cached) == 4 and cached[0] == src and all(_stamp(p) == st for p, st in cached[1].items()):
        return cached[2]
    if not os.path.isfile(src) or fs_utils.is_online_only(src):
        return {}, {}, []
    root = os.path.dirname(src)
    watched = {src: _stamp(src), root: _stamp(root)}
    resolve, references = _reference_resolver(root, watched)
    try:
        stream = _raw_stream(src)
        if stream is None:
            return {}, {}, []
        try:
            declared, unsupported = _fbx_declarations(stream)
        finally:
            stream.close()
    except OSError:
        return {}, {}, []          # transient (a lock, a permission): retry on the next lookup
    except (ValueError, OverflowError):
        declared, unsupported = [], True   # deterministic: cache the rejection below
    specs = {}
    complete = not unsupported
    try:
        for name, channels in declared:
            spec = specs.setdefault(name, {'textures': {}, 'params': {}})
            for channel, reference in channels:
                path = resolve(reference, root)
                if not path:
                    complete = False      # a mapped texture is missing: honour or decline
                    break
                spec['textures'][channel] = path
            if not complete:
                break
    except (OSError, ValueError):
        complete = False              # an illegal path in the file (a NUL, say)
    if not complete or not any(spec['textures'] for spec in specs.values()):
        specs = {}
    # A declined parse is cached too. `get_asset_files()` runs per hover and per selection, and
    # re-reading a binary model on every one of them — over SMB especially — is the cost that
    # avoids; the watched stamps make the negative expire as soon as the file changes.
    result = specs, {}, []
    entry._obj_mtl_cache = src, watched, result, references
    return result


def _gltf_document(src):
    """The glTF JSON for *src*, or None when it cannot be read here.

    A ``.gltf`` is text and goes through the same catalog gate as the MTL path. A
    ``.glb`` needs the binary container's JSON chunk: a native Free build exposed no
    Python-visible byte reader and yielded no materials for one, where the ordinary
    build now reads them. (A GLB's images are normally
    embedded, which this reader does not handle by design.)
    """
    ext = os.path.splitext(src)[1].lower()
    try:
        if ext == '.gltf':
            return json.loads('\n'.join(_read_lines(src)))
        if ext != '.glb' or _native_reader() is not None:
            return None
        with open(src, 'rb') as stream:
            magic, _version, _length = struct.unpack('<III', stream.read(12))
            if magic != 0x46546C67:                      # 'glTF'
                return None
            chunk_length, chunk_type = struct.unpack('<II', stream.read(8))
            if chunk_type != 0x4E4F534A:                 # 'JSON'
                return None
            return json.loads(stream.read(chunk_length).decode('utf-8'))
    except (OSError, ValueError, struct.error):
        return None


def _gltf_identity(material, index):
    """The slot name Houdini stamps as ``gltf_material_name``.

    A nameless glTF material becomes ``Material_<i>``. H22 does NOT disambiguate a
    duplicated name — every primitive carrying it gets the bare name — so two glTF
    materials sharing a name cannot be told apart from the geometry; the first wins
    and the second is dropped rather than silently bound to the wrong textures.
    """
    name = material.get('name')
    return name if isinstance(name, str) and name else 'Material_{}'.format(index)


def _gltf_materials(entry, src):
    """(slot specs, source dependencies, issues) for a generic glTF/GLB.

    Slots are keyed by the name Houdini stamps on the geometry, so they match
    directly. glTF declares its materials inline, so *deps* stays empty — unlike an
    OBJ there is no sidecar declaration file, and the model file itself is already
    the asset (it must not enter reference_paths, which drives move/copy).

    Returns nothing at all where Houdini cannot stamp that name: see
    :func:`gltf_material_names_available` — specs that can never be matched are
    worse than no specs, because they displace the folder texture set.
    """
    if not gltf_material_names_available():
        return {}, {}, []
    src = _expand_path(src)
    cached = getattr(entry, '_obj_mtl_cache', None)
    if cached and len(cached) == 4 and cached[0] == src and all(
            _stamp(p) == st for p, st in cached[1].items()):
        return cached[2]
    if not os.path.isfile(src) or fs_utils.is_online_only(src):
        return {}, {}, []
    root = os.path.dirname(src)
    watched = {src: _stamp(src), root: _stamp(root)}
    doc = _gltf_document(src)
    if not isinstance(doc, dict):
        return {}, {}, []
    references = []
    index = None

    def resolve(uri):
        """Absolute path for a glTF *uri*, resolved against the MODEL's folder.

        Never the process CWD: Houdini's own glTF paths are CWD-relative, so a
        relative URI that looks right in one session points nowhere in the next.
        """
        nonlocal index
        uri = unquote(uri).replace('\\', '/')
        authored = os.path.normpath(os.path.join(root, uri))
        watched[authored] = _stamp(authored)
        if os.path.isfile(authored):
            references.append((uri, root, authored))
            return authored
        if index is None:
            index = {}
            real_root = os.path.realpath(root)
            try:
                for folder, dirs, names in os.walk(root, followlinks=False):
                    watched[folder] = _stamp(folder)
                    dirs[:] = [d for d in dirs
                               if d.casefold() != 'usd'
                               and not os.path.islink(os.path.join(folder, d))
                               and os.path.commonpath((real_root,
                                                       os.path.realpath(os.path.join(folder, d)))) == real_root]
                    for name in names:
                        path = os.path.join(folder, name)
                        if not os.path.islink(path):
                            index.setdefault(name, []).append(path)
            except (OSError, ValueError):
                # A cross-drive commonpath (or an unreadable folder) leaves the
                # authored-path match as the only resolution, rather than escaping
                # materials() — the OBJ path guards the same way.
                index = {}
        name = os.path.basename(uri)
        matches = index.get(name) or [p for n, paths in index.items()
                                      if n.casefold() == name.casefold() for p in paths]
        if matches and len(matches) == 1:
            watched[matches[0]] = _stamp(matches[0])
            references.append((uri, root, matches[0]))
            return matches[0]
        return ''

    materials_json = doc.get('materials') or []
    textures_json = doc.get('textures') or []
    images_json = doc.get('images') or []
    if not all(isinstance(value, list) for value in (materials_json, textures_json, images_json)):
        return {}, {}, []
    issues = []

    def image_path(texture):
        """Resolved path for a glTF texture object, or '' for one we cannot use."""
        if not isinstance(texture, dict):
            return ''
        try:
            index = texture.get('index')
            if type(index) is not int or index < 0:
                issues.append(src)
                return ''
            source = textures_json[index].get('source')
            if source is None:
                return ''
            if type(source) is not int or source < 0:
                issues.append(src)
                return ''
            uri = images_json[source].get('uri') if source is not None else None
        except (IndexError, TypeError, AttributeError):
            issues.append(src)
            return ''
        if uri is not None and not isinstance(uri, str):
            issues.append(src)
            return ''
        if not uri or uri.startswith('data:'):
            return ''            # embedded image — out of scope, geometry only
        path = resolve(uri)
        if not path:
            issues.append(uri)
        return path

    specs = {}
    for position, material in enumerate(materials_json):
        if not isinstance(material, dict):
            continue
        name = _gltf_identity(material, position)
        if name in specs:
            continue
        # A valid-JSON file can still carry the wrong TYPE here ("pbrMetallicRoughness":
        # [1], "extensions": []). Guarding these three keeps the module's promise that a
        # glTF it cannot fully read degrades to geometry only, rather than faulting the
        # whole import from a caller that does not expect materials() to raise.
        pbr = material.get('pbrMetallicRoughness')
        if not isinstance(pbr, dict):
            pbr = {}
        textures = {}
        for source, channel in ((pbr.get('baseColorTexture'), 'basecolor'),
                                (pbr.get('metallicRoughnessTexture'), 'mr_packed'),
                                (material.get('normalTexture'), 'normal'),
                                (material.get('emissiveTexture'), 'emissive')):
            path = image_path(source)
            if path:
                textures[channel] = path
        spec = {'textures': textures, 'params': {}}
        ss = {}
        factor = pbr.get('baseColorFactor')
        if isinstance(factor, list) and len(factor) == 4:
            try:
                rgb = [float(c) for c in factor[:3]]
                alpha = float(factor[3])
            except (TypeError, ValueError):
                rgb, alpha = [1.0, 1.0, 1.0], 1.0
            if (not all(math.isfinite(c) and c >= 0 for c in rgb)
                    or not math.isfinite(alpha) or not 0 <= alpha <= 1):
                rgb, alpha = [1.0, 1.0, 1.0], 1.0
            if rgb != [1.0, 1.0, 1.0]:
                ss['base_color'] = rgb
                spec['params'].setdefault('texture_factors', {})['base_color'] = rgb
            # glTF ignores the alpha channel unless the material declares MASK or
            # BLEND, so an OPAQUE material's baseColorFactor[3] must not make it
            # translucent. alphaCutoff itself is still not applied anywhere.
            if alpha != 1.0 and material.get('alphaMode', 'OPAQUE') != 'OPAQUE':
                ss['opacity'] = alpha
                spec['params'].setdefault('texture_factors', {})['opacity'] = alpha
        for key, parm in (('metallicFactor', 'metalness'),
                          ('roughnessFactor', 'specular_roughness')):
            value = pbr.get(key, 1.0)
            if not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 1:
                value = 1.0
            ss[parm] = float(value)
            if value != 1.0:
                spec['params'].setdefault('texture_factors', {})[parm] = float(value)
        extensions = material.get('extensions')
        ior = extensions.get('KHR_materials_ior', {}) if isinstance(extensions, dict) else {}
        if isinstance(ior, dict) and isinstance(ior.get('ior'), (int, float)) and ior['ior'] > 0:
            ss['specular_IOR'] = float(ior['ior'])
        normal = material.get('normalTexture')
        scale = normal.get('scale') if isinstance(normal, dict) else None
        if isinstance(scale, (int, float)) and scale != 1.0:
            spec['params']['normal_map'] = {'strength': float(scale)}
        if ss:
            spec['params']['standard_surface'] = ss
        specs[name] = spec

    result = specs, {}, sorted(set(issues))
    if not any(fs_utils.is_online_only(source) for _ref, _anchor, source in references):
        entry._obj_mtl_cache = src, watched, result, references
    return result


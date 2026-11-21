from __future__ import annotations

import filecmp
import os
import shutil
import tempfile
from dataclasses import dataclass


class UsdDependencyError(Exception):
    pass


@dataclass
class UsdRef:
    layer_path: str
    raw: str
    expanded: str
    missing: bool
    usd_template: bool = False


@dataclass
class UsdGraph:
    root_path: str
    refs: list[UsdRef]
    files: list[str]
    unresolved: list[str]


def _path(path):
    path = os.fspath(path).replace('\\', '/')
    if '://' in path or (':' in path and not os.path.splitdrive(path)[0]):
        raise UsdDependencyError(f'USD dependency is not a local file path: {path}')
    return os.path.abspath(path).replace('\\', '/')


def _key(path):
    return os.path.normcase(_path(path))


def _inside(path, directory):
    try:
        return _key(os.path.commonpath((os.path.realpath(path), os.path.realpath(directory)))) == _key(os.path.realpath(directory))
    except ValueError:
        return False


def _pxr():
    try:
        from pxr import Ar, Sdf, UsdUtils
    except ImportError as exc:
        raise UsdDependencyError('USD support is unavailable in this Houdini session.') from exc
    return Ar, Sdf, UsdUtils


def _check_file(path, Sdf, validate_file):
    from pxr import Ar
    from soul_asset_browser.fs_utils import is_online_only
    if Ar.IsPackageRelativePath(path) or path.lower().endswith('.usdz'):
        raise UsdDependencyError(f'USD package paths cannot be collected or relinked: {path}')
    if not os.path.isabs(path):
        raise UsdDependencyError(f'USD dependency is not a local file path: {path}')
    if os.path.isdir(path):
        raise UsdDependencyError(f'USD dependency points to a folder: {path}')
    if not os.path.isfile(path):
        return False
    if is_online_only(path):
        raise UsdDependencyError(f'USD dependency is cloud-only. Download it first: {path}')
    if validate_file:
        validate_file(path)
    if path.lower().endswith(('.usd', '.usda', '.usdc')):
        try:
            layer = Sdf.Layer.FindOrOpen(path)
        except Exception as exc:
            raise UsdDependencyError(f'USD layer could not be read: {path}') from exc
        if layer is None:
            raise UsdDependencyError(f'USD layer could not be read: {path}')
    return True


def _resolve(layer, asset, Ar, Sdf):
    from pxr import UsdShade
    anchored = Sdf.ComputeAssetPathRelativeToLayer(layer, asset)
    resolved = str(Ar.GetResolver().Resolve(anchored)) or anchored
    if UsdShade.UdimUtils.IsUdimIdentifier(asset):
        resolved = UsdShade.UdimUtils.ResolveUdimPath(asset, layer) or resolved
    if not os.path.isabs(resolved):
        resolved = os.path.join(os.path.dirname(layer.realPath), resolved)
    return _path(resolved)


def authored_usd_paths(layer):
    _, Sdf, UsdUtils = _pxr()
    copy = Sdf.Layer.CreateAnonymous(os.path.basename(layer.identifier))
    copy.TransferContent(layer)
    def visit(path):
        spec = copy.GetObjectAtPath(path)
        if isinstance(spec, Sdf.PrimSpec):
            for arcs in (spec.referenceList, spec.payloadList):
                arcs.deletedItems = []
                arcs.orderedItems = []
    copy.Traverse(Sdf.Path.absoluteRootPath, visit)
    authored = []
    UsdUtils.ModifyAssetPaths(copy, lambda path: authored.append(path) or path)
    return list(dict.fromkeys(authored))


def _clip_templates(layer, Sdf):
    templates = {}
    required = {'templateAssetPath', 'templateStartTime', 'templateEndTime', 'templateStride'}
    def visit(path):
        spec = layer.GetObjectAtPath(path)
        if not isinstance(spec, Sdf.PrimSpec) or not spec.HasInfo('clips'):
            return
        for clip_set, metadata in spec.GetInfo('clips').items():
            if any(str(key).startswith('template') for key in metadata) and not required.issubset(metadata):
                raise UsdDependencyError(f'USD clip template settings must be complete in one layer. Keep the template path, start, end and stride together ({layer.identifier}).')
            raw = metadata.get('templateAssetPath')
            if raw:
                templates.setdefault(raw, []).append((clip_set, metadata))
    layer.Traverse(Sdf.Path.absoluteRootPath, visit)
    return templates


def _clip_dependencies(metadata_sets, replacement, Sdf):
    from pxr import Usd
    dependencies = []
    for clip_set, metadata in metadata_sets:
        metadata = dict(metadata)
        metadata['templateAssetPath'] = replacement
        copy = Sdf.Layer.CreateAnonymous('clip-dependencies.usda')
        prim = Sdf.CreatePrimInLayer(copy, '/ClipOwner')
        prim.SetInfo('clips', {clip_set: metadata})
        stage = Usd.Stage.Open(copy)
        clips = Usd.ClipsAPI(stage.GetPrimAtPath('/ClipOwner')).ComputeClipAssetPaths(clip_set)
        dependencies.extend(asset.resolvedPath or asset.path for asset in clips)
    return list(dict.fromkeys(dependencies))


def _processor(Ar, Sdf, UsdUtils, replacements, refs, validate_file, progress, used, files, visited,
               pending_layers=None, replacement_lookup=None):
    seen = set()
    templates_by_layer = {}

    def process(layer, info):
        if progress:
            progress()
        layer_path = layer.realPath or layer.identifier
        if not os.path.isabs(layer_path):
            raise UsdDependencyError(f'USD layer is not a local file: {layer_path}')
        layer_path = _path(layer_path)
        visited.add(_key(layer_path))
        raw = info.assetPath
        proposal_key = (_key(layer_path), raw)
        replacement = replacements.get(proposal_key)
        if replacement_lookup:
            proposal_key, replacement = replacement_lookup(layer_path, raw)
        if replacement is not None:
            used.add(proposal_key)
            if not os.path.isabs(replacement):
                raise UsdDependencyError(f'USD replacement is not an absolute file path: {replacement}')
        asset = replacement if replacement is not None else raw
        if not asset:
            return info
        _path(asset)
        expanded = _resolve(layer, asset, Ar, Sdf)
        dependencies = [] if replacement is not None else list(info.dependencies)
        if _key(layer_path) not in templates_by_layer:
            templates_by_layer[_key(layer_path)] = _clip_templates(layer, Sdf)
        metadata_sets = templates_by_layer[_key(layer_path)].get(raw)
        usd_template = metadata_sets is not None
        from pxr import UsdShade
        if usd_template:
            dependencies = _clip_dependencies(metadata_sets, expanded, Sdf)
            if replacement is not None and not dependencies:
                raise UsdDependencyError(f'No usable files match the USD clip template. Enter a template path that matches existing clip files ({replacement}).')
        elif UsdShade.UdimUtils.IsUdimIdentifier(asset):
            dependencies = [path for path, tile in UsdShade.UdimUtils.ResolveUdimTilePaths(asset, layer)]
        paths = dependencies if usd_template else dependencies or [asset]
        exists = bool(dependencies) if usd_template else True
        for dependency in paths:
            _path(dependency)
            resolved = _resolve(layer, dependency, Ar, Sdf)
            found = _check_file(resolved, Sdf, validate_file)
            if found:
                files.add(resolved)
                if pending_layers is not None and resolved.lower().endswith(('.usd', '.usda', '.usdc')):
                    pending_layers.append(resolved)
            exists = found and exists
        if dependencies and '<UDIM>' not in asset:
            expanded = os.path.join(os.path.dirname(_resolve(layer, dependencies[0], Ar, Sdf)),
                                    os.path.basename(asset)).replace('\\', '/')
        key = (layer_path, raw)
        if refs is not None and key not in seen and layer_path.lower().endswith(('.usd', '.usda', '.usdc')):
            seen.add(key)
            refs.append(UsdRef(layer_path, raw, expanded, not exists, usd_template))
        if pending_layers is not None:
            return UsdUtils.DependencyInfo('')
        if not asset.lower().endswith(('.usd', '.usda', '.usdc')) and Sdf.FileFormat.FindByExtension(asset) is not None:
            return UsdUtils.DependencyInfo('')
        return UsdUtils.DependencyInfo(asset, dependencies) if replacement is not None else info

    return process


def inspect_usd(root_path, replacements=None, validate_file=None, progress=None, _replacement_lookup=None):
    Ar, Sdf, UsdUtils = _pxr()
    from pxr import Tf
    root_path = _path(root_path)
    if not _check_file(root_path, Sdf, validate_file):
        raise UsdDependencyError(f'USD root file is missing: {root_path}')
    if Sdf.Layer.FindOrOpen(root_path) is None:
        raise UsdDependencyError(f'USD layer could not be read: {root_path}')
    refs = []
    replacements = {(_key(layer), raw): os.fspath(value).replace('\\', '/')
                    for (layer, raw), value in (replacements or {}).items()}
    used = set()
    files = {root_path}
    visited = set()
    roots = [root_path]
    processed_roots = set()
    unresolved = []
    resolver = Ar.GetResolver()
    with Ar.ResolverContextBinder(resolver.CreateDefaultContextForAsset(root_path)):
        while roots:
            current = roots.pop()
            if _key(current) in processed_roots:
                continue
            processed_roots.add(_key(current))
            try:
                layer = Sdf.Layer.FindOrOpen(current)
                _clip_templates(layer, Sdf)
                authored = authored_usd_paths(layer)
                process = _processor(Ar, Sdf, UsdUtils, replacements, refs, validate_file,
                                     progress, used, files, visited, roots, _replacement_lookup)
                visited.add(_key(current))
                for raw in dict.fromkeys(authored):
                    process(layer, UsdUtils.DependencyInfo(raw))
            except Tf.ErrorException as exc:
                raise UsdDependencyError(f'USD dependencies could not be read: {current}') from exc
    if set(replacements) != used:
        raise UsdDependencyError('Some USD replacements no longer match the referenced layers.')
    for path in files:
        if not _check_file(path, Sdf, validate_file):
            unresolved.append(path)
    resolved_paths = {path for ref in refs if not ref.missing for path in (ref.raw, ref.expanded)}
    unresolved = [path for path in unresolved if path not in resolved_paths]
    unresolved = sorted(set(unresolved) | {ref.expanded for ref in refs if ref.missing})
    unique_files = {_key(path): path for path in files}
    unique_files[_key(root_path)] = root_path
    return UsdGraph(root_path, refs, sorted(unique_files.values()), unresolved)


def rebind_usd_replacements(root, original_root, replacements, progress=None):
    root, original_root = _path(root), _path(original_root)
    replacements = {(_key(layer), raw): os.fspath(value).replace('\\', '/')
                    for (layer, raw), value in replacements.items()}
    bound = {}
    def lookup(layer, raw):
        key = (_key(layer), raw)
        if key not in replacements:
            try:
                original_layer = original_root if _key(layer) == _key(root) else os.path.join(
                    os.path.dirname(original_root), os.path.relpath(layer, os.path.dirname(root)))
            except ValueError:
                original_layer = layer
            key = (_key(original_layer), raw)
        value = replacements.get(key)
        if value is not None:
            bound[(_path(layer), raw)] = value
        return key, value
    inspect_usd(root, replacements, progress=progress, _replacement_lookup=lookup)
    return bound


def _prepared_root(graph, scratch, replacements, Ar, Sdf, UsdUtils, validate_file, progress):
    replacements = {(_key(layer), raw): os.fspath(value).replace('\\', '/')
                    for (layer, raw), value in (replacements or {}).items()}
    layer_paths = [path for path in graph.files if path.lower().endswith(('.usd', '.usda', '.usdc'))]
    directories = {directory: os.path.join(scratch, 'layers', str(index))
                   for index, directory in enumerate(sorted({os.path.dirname(path) for path in layer_paths}))}
    prefixes = {directory: os.path.basename(target) + '_' for directory, target in directories.items()}
    for directory, prefix in prefixes.items():
        while any(prefix + os.path.basename(path) == os.path.basename(graph.root_path)
                  for path in layer_paths if os.path.dirname(path) == directory and _key(path) != _key(graph.root_path)):
            prefix = '_' + prefix
        prefixes[directory] = prefix
    copies = {_key(path): os.path.join(directories[os.path.dirname(path)],
                                      prefixes[os.path.dirname(path)] + os.path.basename(path))
              for path in layer_paths}
    copies[_key(graph.root_path)] = os.path.join(scratch, os.path.basename(graph.root_path))
    aliases = {}
    opaque_paths = [path for path in graph.files if path not in layer_paths]
    asset_directories = {directory: os.path.join(scratch, 'assets', str(index))
                         for index, directory in enumerate(sorted({os.path.dirname(path) for path in opaque_paths}))}
    opaque_sources = {}
    alias_names = {}
    for path in opaque_paths:
        if path in layer_paths:
            continue
        if progress:
            progress()
        _check_file(path, Sdf, validate_file)
        directory = asset_directories[os.path.dirname(path)]
        alias_name = os.path.basename(directory) + '_' + os.path.basename(path) + '.soulassetlib-asset'
        alias = os.path.join(directory, alias_name)
        # Houdini geometry plugins cannot clone layers, and H20.5's USD copier truncates opaque files.
        os.makedirs(os.path.dirname(alias), exist_ok=True)
        shutil.copy2(path, alias)
        aliases[_key(path)] = alias
        opaque_sources[alias_name] = path
        alias_names[alias_name] = os.path.basename(path)
    for path in layer_paths:
        if progress:
            progress()
        _check_file(path, Sdf, validate_file)
        source = Sdf.Layer.FindOrOpen(path)
        copy = Sdf.Layer.CreateAnonymous(os.path.basename(path))
        copy.TransferContent(source)
        def rewrite(raw):
            asset = replacements.get((_key(path), raw), raw)
            if not asset:
                return raw
            resolved = _resolve(source, asset, Ar, Sdf)
            target = copies.get(_key(resolved)) or aliases.get(_key(resolved))
            if target:
                return target.replace('\\', '/')
            if resolved.lower().endswith(('.usd', '.usda', '.usdc')):
                directory = directories.get(os.path.dirname(resolved))
                if directory:
                    return os.path.join(directory, prefixes[os.path.dirname(resolved)] + os.path.basename(resolved)).replace('\\', '/')
            directory = asset_directories.get(os.path.dirname(resolved))
            if directory:
                alias_name = os.path.basename(directory) + '_' + os.path.basename(resolved) + '.soulassetlib-asset'
                alias_names[alias_name] = os.path.basename(resolved)
                return os.path.join(directory, alias_name).replace('\\', '/')
            return resolved
        UsdUtils.ModifyAssetPaths(copy, rewrite)
        target = copies[_key(path)]
        os.makedirs(os.path.dirname(target), exist_ok=True)
        if not copy.Export(target):
            raise UsdDependencyError(f'USD layer could not be copied: {path}')
    return copies[_key(graph.root_path)], opaque_sources, alias_names


def _restore_aliases(staging, scratch, graph, opaque_sources, alias_names, Sdf, UsdUtils, validate_file, progress):
    def restore_name(raw):
        name = os.path.basename(raw.replace('\\', '/'))
        if name in alias_names:
            return os.path.join(os.path.dirname(raw.replace('\\', '/')), alias_names[name]).replace('\\', '/')
        return raw
    for directory, _, names in os.walk(staging):
        for name in names:
            path = os.path.join(directory, name)
            if name in opaque_sources:
                if progress:
                    progress()
                source = opaque_sources[name]
                _check_file(source, Sdf, validate_file)
                shutil.copy2(source, path)
                if not filecmp.cmp(source, path, shallow=False):
                    raise UsdDependencyError(f'USD files could not be collected: {source}')
                os.rename(path, os.path.join(directory, os.path.basename(source)))
            elif name.lower().endswith(('.usd', '.usda', '.usdc')):
                layer = Sdf.Layer.FindOrOpen(path)
                UsdUtils.ModifyAssetPaths(layer, restore_name)
                layer.Save(force=True)
    targets = {}
    asset_targets = {}
    for directory, _, names in os.walk(staging):
        for name in names:
            targets.setdefault(name, os.path.join(directory, name))
            asset_targets.setdefault(name, []).append(os.path.join(directory, name))
    inspected = inspect_usd(os.path.join(staging, os.path.basename(graph.root_path)))
    resolved_refs = {(_key(ref.layer_path), ref.raw): ref.expanded for ref in inspected.refs}
    source_files = {_key(asset) for asset in graph.files}
    for directory, _, names in os.walk(staging):
        for name in names:
            if name.lower().endswith(('.usd', '.usda', '.usdc')):
                path = os.path.join(directory, name)
                layer = Sdf.Layer.FindOrOpen(path)
                def rewrite(raw):
                    resolved = resolved_refs.get((_key(path), raw), raw)
                    if '#' in raw and not os.path.isabs(raw):
                        resolved = _path(os.path.join(staging, raw))
                    if os.path.isabs(resolved) and _inside(resolved, staging):
                        return os.path.relpath(resolved, directory).replace('\\', '/')
                    if os.path.isabs(resolved) and _inside(resolved, scratch):
                        target = targets.get(os.path.basename(resolved))
                        if target:
                            return os.path.relpath(target, directory).replace('\\', '/')
                    if os.path.isabs(resolved) and _key(resolved) in source_files:
                        for target in asset_targets.get(os.path.basename(resolved), ()):
                            if filecmp.cmp(resolved, target, shallow=False):
                                return os.path.relpath(target, directory).replace('\\', '/')
                    return raw
                UsdUtils.ModifyAssetPaths(layer, rewrite)
                layer.Save(force=True)


def localize_usd(root_path, destination_dir, replacements=None, validate_file=None, progress=None):
    graph = inspect_usd(root_path, replacements, validate_file, progress)
    from pxr import Tf
    if graph.unresolved:
        raise UsdDependencyError('USD dependencies are missing: ' + ', '.join(graph.unresolved))
    destination_dir = _path(destination_dir)
    if os.path.lexists(destination_dir):
        raise UsdDependencyError(f'USD destination already exists: {destination_dir}')
    parent = os.path.dirname(destination_dir)
    os.makedirs(parent, exist_ok=True)
    staging = tempfile.mkdtemp(prefix='.soulassetlib-usd-', dir=parent)
    Ar, Sdf, UsdUtils = _pxr()
    try:
        resolver = Ar.GetResolver()
        with Ar.ResolverContextBinder(resolver.CreateDefaultContextForAsset(graph.root_path)):
            with tempfile.TemporaryDirectory(prefix='.soulassetlib-usd-input-', dir=parent) as scratch:
                prepared, opaque_sources, alias_names = _prepared_root(
                    graph, scratch, replacements, Ar, Sdf, UsdUtils, validate_file, progress)
                localized = UsdUtils.LocalizeAsset(
                    prepared, staging, editLayersInPlace=False,
                    processingFunc=_processor(Ar, Sdf, UsdUtils, {}, None, validate_file, progress, set(), set(), set()))
                if not localized:
                    raise UsdDependencyError(f'USD files could not be collected: {graph.root_path}')
                _restore_aliases(staging, scratch, graph, opaque_sources, alias_names, Sdf, UsdUtils, validate_file, progress)
        root_name = os.path.basename(graph.root_path)
        result = inspect_usd(os.path.join(staging, root_name), progress=progress)
        if result.unresolved:
            raise UsdDependencyError('Collected USD dependencies are missing: ' + ', '.join(result.unresolved))
        for path in result.files:
            if not _inside(path, staging):
                raise UsdDependencyError(f'Collected USD still points outside its folder: {path}')
        if os.path.lexists(destination_dir):
            raise UsdDependencyError(f'USD destination already exists: {destination_dir}')
        os.rename(staging, destination_dir)
        return destination_dir + '/' + root_name
    except Tf.ErrorException as exc:
        raise UsdDependencyError(f'USD files could not be collected: {graph.root_path}') from exc
    finally:
        if os.path.isdir(staging):
            shutil.rmtree(staging)

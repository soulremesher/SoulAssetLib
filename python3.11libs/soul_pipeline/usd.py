"""Inspect file-backed USD dependencies and rewrite ONLY collected layer copies."""
import os
import json
from pathlib import Path
from .files import USD, normalize, scan, check_cancel, destination_for, resolve_files


def resolve_asset(layer, value):
    from pxr import Ar, Sdf
    anchored = Sdf.ComputeAssetPathRelativeToLayer(layer, value)
    resolved = str(Ar.GetResolver().Resolve(anchored))
    if resolved:
        return resolved
    if os.path.isabs(anchored):
        return anchored
    return str(Path(layer.realPath).parent / anchored)


def expand(rows, cancel=None, progress=None):
    result = list(rows)
    queue = [p for r in result for p in r.get('files', []) if Path(p).suffix.lower() in USD]
    if not queue:
        return result
    from pxr import Sdf, UsdUtils
    visited = set()
    while queue:
        check_cancel(cancel)
        source = queue.pop()
        if normalize(source) in visited:
            continue
        visited.add(normalize(source))
        layer = Sdf.Layer.FindOrOpen(source)
        if not layer:
            result.append(dict(raw=source, expanded=source, status='unsupported', files=[],
                               note='USD layer could not be opened.', parm=None))
            continue
        copy = Sdf.Layer.CreateAnonymous()
        copy.TransferContent(layer)
        paths = set()
        def visit(value):
            if value:
                paths.add(value)
            return value
        UsdUtils.ModifyAssetPaths(copy, visit)
        for value in sorted(paths):
            record = dict(raw=value, expanded=resolve_asset(layer, value), parm=None, usd_layer=source)
            if '[' in value or '://' in value or Path(value).suffix.lower() == '.usdz':
                record.update(status='unsupported', note='Packaged/resolver USD assets need manual review.')
            child = scan([record])[0]
            result.append(child)
            queue.extend(p for p in child.get('files', []) if Path(p).suffix.lower() in USD)
        if progress:
            progress(len(visited), 0, source)
    return result


def rewrite(rows, destination, mapping, cancel=None):
    usd_items = [(source, relative) for source, relative in mapping.items()
                 if Path(source).suffix.lower() in USD]
    if not usd_items:
        return
    from pxr import Sdf, UsdUtils
    for source, relative in usd_items:
        check_cancel(cancel)
        if Path(source).suffix.lower() not in USD:
            continue
        original = Sdf.Layer.FindOrOpen(source)
        if not original:
            raise ValueError('Cannot read USD layer: ' + source)
        clone = Sdf.Layer.CreateAnonymous()
        clone.TransferContent(original)
        target = Path(destination) / relative
        def replace(value):
            if not value:
                return value
            resolved = resolve_asset(original, value)
            matches = resolve_files(resolved)
            if not matches or any(normalize(p) not in mapping for p in matches):
                raise ValueError('USD dependency was not collected: ' + value)
            new_path = Path(destination) / destination_for(resolved)
            return os.path.relpath(new_path, target.parent).replace('\\', '/')
        UsdUtils.ModifyAssetPaths(clone, replace)
        if not clone.Export(str(target)):
            raise OSError('Could not export collected USD layer: ' + str(target))


def repair_copies(rows, proposals, destination, cancel=None, progress=None):
    """Repair into a new USD graph, returning root-parameter replacements.

    Existing external assets stay external. This is a repair, not a collection.
    Original layers are never saved, including on failure or cancellation.
    """
    nested = [r for r in proposals if r.get('usd_layer') and r.get('proposal')]
    if not nested:
        return []
    from pxr import Sdf, UsdUtils
    edits = {(normalize(r['usd_layer']), r['raw']): r['proposal'] for r in nested}
    for row in nested:
        if not resolve_files(row['proposal']):
            raise ValueError('Replacement no longer exists: ' + row['proposal'])
    sources = {normalize(p) for row in rows for p in row.get('files', []) if Path(p).suffix.lower() in USD}
    root_rows = [r for r in rows if r.get('parm') and r['status'] == 'found'
                 and any(Path(p).suffix.lower() in USD for p in r.get('files', []))]
    if not root_rows:
        raise ValueError('No scene USD root parameters were found. Scan again.')
    destination = Path(destination).resolve()
    if destination.exists() or not destination.parent.is_dir():
        raise ValueError('USD repair needs a new folder under an existing parent.')
    destination.mkdir()
    marker = destination / 'INCOMPLETE.txt'
    marker.write_text('USD repair is incomplete. Original layers remain unchanged.\n')
    applied = set()
    for i, source in enumerate(sorted(sources)):
        check_cancel(cancel)
        original = Sdf.Layer.FindOrOpen(source)
        if not original:
            raise ValueError('Cannot open layer: ' + source)
        clone = Sdf.Layer.CreateAnonymous()
        clone.TransferContent(original)
        target = destination / destination_for(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        def replace(value):
            key = (normalize(source), value)
            if key in edits:
                applied.add(key)
                return edits[key].replace('\\', '/')
            if not value or '://' in value or '[' in value:
                return value
            resolved = resolve_asset(original, value)
            matches = resolve_files(resolved)
            if matches and all(normalize(p) in sources for p in matches):
                return os.path.relpath(destination / destination_for(resolved), target.parent).replace('\\', '/')
            return resolved.replace('\\', '/')
        UsdUtils.ModifyAssetPaths(clone, replace)
        if not clone.Export(str(target)):
            raise OSError('Could not write repaired layer: ' + str(target))
        if progress:
            progress(i + 1, len(sources), source)
    if applied != set(edits):
        raise ValueError('USD contents changed since scanning. Original scene was not changed; rescan.')
    root_proposals = [dict(row, proposal=(destination / destination_for(row['expanded'])).as_posix()) for row in root_rows]
    (destination / 'repair-manifest.json').write_text(json.dumps({
        'edits': nested, 'root_replacements': root_proposals,
        'note': 'Repaired USD copies; unchanged asset references remain external.'}, indent=2), encoding='utf-8')
    marker.unlink()
    return root_proposals

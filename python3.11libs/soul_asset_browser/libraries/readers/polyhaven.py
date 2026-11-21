"""Recognize completed SoulAssetLib Poly Haven downloads as single asset cards."""
import os
from pathlib import Path
from ...polyhaven_paths import MANIFEST, local_path
from ...scan_session import read_json
from ..base import AssetEntry
from ..user import SUPPRESS_SUBTREE, pick_resolution, _parse_res

NAME = 'polyhaven'


def sniff(dirpath, filenames, dirnames=None):
    return MANIFEST in filenames


def _make_hdri_version(dirpath, data, manifest_path=''):
    info = data['info']
    res = str(data.get('resolution') or '').upper()
    fmt = str(data.get('format') or '').upper()
    label = ' '.join(p for p in (res, fmt) if p) or 'Default'
    files = data.get('files') or []
    all_files = [str(local_path(dirpath, item['path'])) for item in files]
    primary = str(local_path(dirpath, data['primary'])) if data.get('primary') else (all_files[0] if all_files else '')
    preview = str(local_path(dirpath, data['preview'])) if data.get('preview') else None
    return {
        'label': label,
        'resolution': res,
        'format': fmt,
        'file': primary,
        'preview': preview,
        'manifest': manifest_path,
        'polyhaven_files': all_files,
        'info': info,
        'asset_id': data['asset_id'],
    }


def _read_hdri_group(dirpath, base_root, library, records):
    """Collapse one or more downloaded resolutions of the same HDRI into one card."""
    versions = [_make_hdri_version(dirpath, d, m) for d, m in records]
    versions.sort(
        key=lambda v: (_parse_res(v['resolution']), v['format'] == 'EXR', v['label']),
        reverse=True,
    )
    first = versions[0]
    info = first['info']
    asset_id = first['asset_id']
    resolutions = [v['label'] for v in versions]
    all_files = []
    manifests = []
    seen_f = set()
    for v in versions:
        if v['manifest']:
            manifests.append(v['manifest'])
        for p in v['polyhaven_files']:
            if p and p not in seen_f:
                seen_f.add(p)
                all_files.append(p)
        if v['preview'] and v['preview'] not in seen_f:
            seen_f.add(v['preview'])
            all_files.append(v['preview'])

    preview = next((v['preview'] for v in versions if v['preview']), None)
    meta = {
        '_reader': NAME,
        'library': library.name,
        'productCode': os.path.relpath(dirpath, base_root).replace('\\', '/'),
        'tags': ' '.join(['hdri', 'PolyHaven', *info.get('tags', [])]),
        'polyhaven_id': asset_id,
        'resolutions': resolutions,
        'selected_resolution': resolutions[0],
        'hdri_versions': [
            {
                'label': v['label'],
                'resolution': v['resolution'],
                'format': v['format'],
                'file': v['file'],
                'preview': v['preview'],
                'manifest': v['manifest'],
                'polyhaven_files': list(v['polyhaven_files']),
            }
            for v in versions
        ],
        'channels': {},
        'polyhaven_files': all_files,
        'polyhaven_manifests': manifests,
        'members': list(all_files),
        'file': first['file'],
    }
    name = info.get('name') or asset_id
    return [AssetEntry(name=name, asset_type='hdri', folder_path=dirpath,
                       preview_path=preview, metadata=meta, library=library)]


def read(dirpath, filenames, root, library, data=None, manifest_path=''):
    try:
        mpath = manifest_path or os.path.join(dirpath, MANIFEST)
        data = read_json(os.path.join(dirpath, MANIFEST)) if data is None else data
        if data.get('schema') != 1:
            return SUPPRESS_SUBTREE
        info = data['info']
        kind = {0: 'hdri', 1: 'pbr', 2: 'model'}[info['type']]
        if kind == 'hdri':
            return _read_hdri_group(dirpath, root, library, [(data, mpath if os.path.isfile(mpath) else '')])
        resolution = data['resolution']
        files = data['files']
        channels = {item['channel']: {resolution: str(local_path(dirpath, item['path']))}
                    for item in files if item.get('channel')}
        poly_files = [str(local_path(dirpath, item['path'])) for item in files]
        meta = {'_reader': NAME, 'library': library.name,
                'productCode': os.path.relpath(dirpath, root).replace('\\', '/'),
                'tags': ' '.join([kind, 'PolyHaven', *info.get('tags', [])]),
                'polyhaven_id': data['asset_id'], 'resolutions': [resolution],
                'selected_resolution': resolution, 'channels': channels,
                'polyhaven_files': poly_files,
                'polyhaven_manifests': [mpath] if mpath and os.path.isfile(mpath) else [],
                'members': list(poly_files)}
        if data.get('primary'):
            meta['file'] = str(local_path(dirpath, data['primary']))
            if meta['file'].lower().endswith('.blend'):
                meta['source_format'] = 'blend'
        preview = str(local_path(dirpath, data['preview'])) if data.get('preview') else None
        if kind == 'pbr':
            for ch_key in ('basecolor', 'albedo', 'diffuse', 'color'):
                bc_path = (channels.get(ch_key) or {}).get(resolution)
                if bc_path and os.path.isfile(bc_path):
                    preview = bc_path
                    break
        label = '{} [{} {}]'.format(info.get('name') or data['asset_id'], resolution, data['format'])
        return [AssetEntry(name=label, asset_type=kind, folder_path=dirpath,
                           preview_path=preview, metadata=meta, library=library)]
    except (ValueError, KeyError, TypeError, OSError):
        # Never expose a corrupt managed package's individual files as valid assets.
        return SUPPRESS_SUBTREE


def get_files(entry):
    meta = entry.metadata
    versions = meta.get('hdri_versions')
    if versions:
        sel = meta.get('selected_resolution')
        active = next((v for v in versions if v.get('label') == sel), versions[0])
        result = {'dep_' + str(i): p for i, p in enumerate(active.get('polyhaven_files', []))}
        if active.get('file'):
            result['file'] = active['file']
        return result
    result = {'dep_' + str(i): p for i, p in enumerate(meta.get('polyhaven_files', []))}
    if meta.get('file'):
        result['file'] = meta['file']
    for channel, variants in meta.get('channels', {}).items():
        result[channel] = pick_resolution(variants, meta.get('selected_resolution', ''))
    return result


def read_flat(root, library, scan_root=None):
    """Return completed flat cards and their claimed paths without pruning siblings."""
    metadata = Path(root) / '.soulassetlib' / 'polyhaven'
    entries, claimed = [], set()
    if not metadata.is_dir():
        return entries, claimed
    base_root = scan_root or root
    hdri_groups = {}  # asset_id -> [(data, str(path))]
    for path in sorted(metadata.glob('*.json')):
        try:
            data = read_json(str(path))
            paths = [str(local_path(root, item['path'])) for item in data['files']]
            if data.get('state') == 'publishing':
                claimed.update(os.path.normcase(os.path.normpath(p)) for p in paths)
                continue
            if not all(os.path.isfile(p) for p in paths):
                continue
            info = data.get('info') or {}
            if info.get('type') == 0 and data.get('schema') == 1 and isinstance(data.get('asset_id'), str):
                hdri_groups.setdefault(data['asset_id'], []).append((data, str(path)))
                claimed.update(os.path.normcase(os.path.normpath(p)) for p in paths)
                continue
            got = read(root, (), base_root, library, data=data, manifest_path=str(path))
            if got and got != SUPPRESS_SUBTREE:
                entries.extend(got)
                claimed.update(os.path.normcase(os.path.normpath(p)) for p in paths)
        except (OSError, ValueError, KeyError, TypeError):
            continue

    for _aid, records in hdri_groups.items():
        try:
            got = _read_hdri_group(root, base_root, library, records)
            if got and got != SUPPRESS_SUBTREE:
                entries.extend(got)
        except (OSError, ValueError, KeyError, TypeError):
            continue

    return entries, claimed

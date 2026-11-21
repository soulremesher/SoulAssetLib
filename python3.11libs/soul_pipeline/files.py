"""Filesystem-only dependency planning, exact matching and verified collection."""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import zipfile

TOKENS = re.compile(r'\$\{F\d*\}|\$F\d*(?![A-Za-z0-9_])|<UDIM>|%0?\d*d|#+')
USD = {'.usd', '.usda', '.usdc'}


def check_cancel(cancel):
    if cancel and cancel():
        raise RuntimeError('Cancelled. Any incomplete output is marked INCOMPLETE.txt.')


def normalize(path):
    return os.path.normcase(os.path.abspath(path))


def pattern_regex(name):
    pieces, position = [], 0
    for match in TOKENS.finditer(name):
        pieces.append(re.escape(name[position:match.start()]))
        token = match.group()
        if token == '<UDIM>':
            pieces.append(r'1\d{3}')
        else:
            digits = re.search(r'\d+', token)
            width = len(token) if token.startswith('#') else int(digits.group()) if digits else 0
            pieces.append(r'-?\d{' + str(width) + '}' if width else r'-?\d+')
        position = match.end()
    pieces.append(re.escape(name[position:]))
    return re.compile('^' + ''.join(pieces) + '$')


def resolve_files(path):
    path = Path(path)
    if TOKENS.search(str(path.parent)):
        raise ValueError('Sequence tokens in folder names need manual review.')
    if not TOKENS.search(path.name):
        return [os.path.abspath(path)] if path.is_file() else []
    if not path.parent.is_dir():
        return []
    matcher = pattern_regex(path.name)
    return sorted(os.path.abspath(p) for p in path.parent.iterdir()
                  if p.is_file() and matcher.fullmatch(p.name))


def scan(records, cancel=None, progress=None):
    result = []
    for index, source in enumerate(records):
        check_cancel(cancel)
        row = dict(source)
        row.setdefault('files', [])
        if not row.get('status'):
            try:
                row['files'] = resolve_files(row['expanded'])
                row['status'] = 'found' if row['files'] else 'missing'
                row['bytes'] = sum(os.path.getsize(p) for p in row['files'])
            except (OSError, ValueError) as exc:
                row.update(status='unsupported', note=str(exc))
        result.append(row)
        if progress:
            progress(index + 1, len(records), row['raw'])
    return result


def propose(rows, root, old_prefix='', new_prefix='', cancel=None, progress=None):
    """Return candidates, never guess among ambiguous exact-basename matches."""
    root = Path(root)
    if not root.is_dir():
        raise ValueError('Choose an existing search folder.')
    wanted = [r for r in rows if r['status'] == 'missing' and (r.get('parm') or r.get('usd_layer'))]
    matchers = {r['expanded']: pattern_regex(Path(r['expanded']).name) for r in wanted}
    matches = {key: set() for key in matchers}
    def walk_error(exc):
        raise OSError('Search incomplete: ' + str(exc))
    for directory, _, names in os.walk(root, followlinks=False, onerror=walk_error):
        check_cancel(cancel)
        for original, matcher in matchers.items():
            if any(matcher.fullmatch(name) for name in names):
                matches[original].add(str(Path(directory) / Path(original).name))
        if progress:
            progress(0, 0, directory)
    output = []
    for row in wanted:
        candidates = sorted(matches[row['expanded']])
        mapped = None
        if old_prefix and new_prefix:
            try:
                relative = os.path.relpath(row['expanded'], old_prefix)
                if relative != '..' and not relative.startswith('..' + os.sep):
                    candidate = str(Path(new_prefix) / relative)
                    if resolve_files(candidate):
                        mapped = candidate
            except ValueError:
                pass
        candidates = [mapped] if mapped else candidates
        output.append(dict(row, candidates=candidates,
            proposal=candidates[0].replace('\\', '/') if len(candidates) == 1 else '',
            match='root mapping' if mapped else 'unique exact name' if len(candidates) == 1
                  else 'ambiguous' if candidates else 'not found'))
    return output


def destination_for(path):
    path = Path(path)
    key = hashlib.sha256(normalize(path.parent).encode('utf-8')).hexdigest()[:16]
    return 'dependencies/' + key + '/' + path.name


def sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def collect(rows, destination, cancel=None, progress=None, rewrite_usd=None):
    """Create a NEW folder, preserving originals. Fail closed on unresolved inputs."""
    blocked = [r for r in rows if r['status'] not in ('found', 'embedded', 'output')]
    if blocked:
        raise ValueError('Resolve missing/unsupported dependencies first: ' +
                         '; '.join(r['raw'] for r in blocked[:6]))
    destination = Path(destination).resolve()
    if destination.exists():
        raise ValueError('Collection destination must be a new folder; existing files are never overwritten.')
    if not destination.parent.is_dir():
        raise ValueError('The destination parent folder must exist.')
    sources = sorted({normalize(p) for r in rows for p in r.get('files', [])})
    total_bytes = sum(os.path.getsize(p) for p in sources)
    if shutil.disk_usage(destination.parent).free < total_bytes + 16 * 1024 * 1024:
        raise ValueError('Not enough free disk space for the collected dependencies.')
    mapping = {p: destination_for(p) for p in sources}
    destination.mkdir()
    marker = destination / 'INCOMPLETE.txt'
    marker.write_text('Collection did not finish. Do not use this as a complete package.\n')
    manifest = {'format': 'SoulAssetLib dependency bundle', 'version': 1,
                'status': 'incomplete', 'references': rows, 'files': [], 'scene': None}
    for i, source in enumerate(sources):
        check_cancel(cancel)
        target = destination / mapping[source]
        target.parent.mkdir(parents=True, exist_ok=True)
        before = os.stat(source)
        shutil.copy2(source, target)
        checksum = sha256(target)
        after = os.stat(source)
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or sha256(source) != checksum:
            raise OSError('Source changed during collection: ' + source)
        manifest['files'].append({'source': source, 'relative': mapping[source],
                                  'bytes': after.st_size, 'sha256': checksum})
        if progress:
            progress(i + 1, len(sources), source)
    if rewrite_usd:
        rewrite_usd(rows, destination, mapping, cancel)
        for item in manifest['files']:
            if Path(item['source']).suffix.lower() in USD | {'.obj', '.mtl', '.gltf'}:
                item['sha256'] = sha256(destination / item['relative'])
                item['bytes'] = (destination / item['relative']).stat().st_size
    manifest['remaps'] = [{'parm': row['parm'], 'old': row['raw'],
        'new': '$HIP/' + destination_for(row['expanded'])}
        for row in rows if row.get('parm') and row['status'] == 'found']
    manifest['status'] = 'dependencies_collected'
    (destination / 'manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    marker.unlink()
    return manifest


def archive_folder(directory, cancel=None):
    directory = Path(directory)
    target = directory.with_suffix('.zip')
    if target.exists():
        raise ValueError('ZIP already exists: ' + str(target))
    temporary = Path(str(target) + '.partial')
    with zipfile.ZipFile(temporary, 'x', zipfile.ZIP_DEFLATED) as archive:
        for path in directory.rglob('*'):
            check_cancel(cancel)
            if path.is_file():
                archive.write(path, (Path(directory.name) / path.relative_to(directory)).as_posix())
    temporary.rename(target)
    return str(target)

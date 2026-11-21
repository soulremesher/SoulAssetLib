"""Original OBJ/MTL and glTF sidecar discovery and copied-path rewriting."""
import json
import os
from pathlib import Path
import shlex
from urllib.parse import unquote, quote
from .files import scan, normalize, check_cancel, destination_for, resolve_files

TEXT_FORMATS = {'.obj', '.mtl', '.gltf'}
MAP_COMMANDS = {'map_ka', 'map_kd', 'map_ks', 'map_ns', 'map_d', 'bump', 'map_bump',
                'disp', 'decal', 'refl', 'norm', 'map_pr', 'map_pm', 'map_ps', 'map_ke'}
OPTION_COUNTS = {'-blendu': 1, '-blendv': 1, '-boost': 1, '-mm': 2, '-texres': 1,
                 '-clamp': 1, '-bm': 1, '-imfchan': 1, '-type': 1, '-cc': 1,
                 '-colorspace': 1}


def dependencies(path):
    path = Path(path)
    suffix = path.suffix.lower()
    text = path.read_text(encoding='utf-8-sig')
    if suffix == '.gltf':
        data = json.loads(text)
        for group in ('buffers', 'images'):
            for index, item in enumerate(data.get(group, [])):
                uri = item.get('uri', '')
                if uri and not uri.startswith('data:'):
                    yield (group, index), unquote(uri), ''
        return
    for index, line in enumerate(text.splitlines()):
        pieces = line.strip().split(None, 1)
        if len(pieces) != 2 or pieces[0].startswith('#'):
            continue
        command, rest = pieces
        rest = rest.replace('\\', '/')
        if suffix == '.obj' and command.lower() == 'mtllib':
            # An existing unquoted filename with spaces wins over the multi-file interpretation.
            values = [rest] if (path.parent / rest).is_file() else shlex.split(rest, comments=True)
            for item in values:
                yield (index, item), item, command
        elif suffix == '.mtl' and command.lower() in MAP_COMMANDS:
            tokens = shlex.split(rest, comments=True)
            pos = 0
            while pos < len(tokens) and tokens[pos].startswith('-'):
                option = tokens[pos].lower()
                pos += 1
                if option in ('-o', '-s', '-t'):
                    start = pos
                    while pos < len(tokens) and pos - start < 3:
                        try:
                            float(tokens[pos])
                        except ValueError:
                            break
                        pos += 1
                    if pos == start:
                        raise ValueError('Invalid MTL vector option: ' + line)
                elif option in OPTION_COUNTS:
                    pos += OPTION_COUNTS[option]
                else:
                    raise ValueError('Unsupported MTL option: ' + option)
            value = ' '.join(tokens[pos:])
            if not value:
                raise ValueError('Missing MTL texture filename: ' + line)
            yield (index, value), value, command + (' ' + ' '.join(tokens[:pos]) if pos else '')


def anchored(owner, value):
    return os.path.abspath(Path(owner).parent / value)


def expand(rows, cancel=None, progress=None):
    result = list(rows)
    queue = [p for r in rows for p in r.get('files', []) if Path(p).suffix.lower() in TEXT_FORMATS]
    seen = set()
    while queue:
        check_cancel(cancel)
        owner = queue.pop()
        if normalize(owner) in seen:
            continue
        seen.add(normalize(owner))
        try:
            refs = list(dependencies(owner))
        except (OSError, UnicodeError, ValueError) as exc:
            result.append(dict(raw=owner, expanded=owner, status='unsupported', files=[],
                               parm=None, note='Cannot inspect companion dependencies: ' + str(exc)))
            continue
        for locator, value, prefix in refs:
            row = dict(raw=value, expanded=anchored(owner, value), parm=None,
                       companion_owner=owner, companion_locator=list(locator), companion_prefix=prefix)
            if '://' in value:
                row.update(status='unsupported', note='Remote companion dependency.')
            row = scan([row])[0]
            result.append(row)
            queue.extend(p for p in row.get('files', []) if Path(p).suffix.lower() in TEXT_FORMATS)
        if progress:
            progress(len(seen), 0, owner)
    return result


def rewrite(rows, destination, mapping, cancel=None):
    for source, relative in mapping.items():
        check_cancel(cancel)
        if Path(source).suffix.lower() not in TEXT_FORMATS:
            continue
        target = Path(destination) / relative
        text = Path(source).read_text(encoding='utf-8-sig')
        refs = list(dependencies(source))
        if Path(source).suffix.lower() == '.gltf':
            document = json.loads(text)
        else:
            lines = text.splitlines()
            rewritten_lines = {}
        for locator, value, prefix in refs:
            resolved = anchored(source, value)
            matches = resolve_files(resolved)
            if not matches or any(normalize(p) not in mapping for p in matches):
                raise ValueError('Companion dependency was not collected: ' + value)
            new_value = os.path.relpath(Path(destination) / destination_for(resolved), target.parent).replace('\\', '/')
            if Path(source).suffix.lower() == '.gltf':
                document[locator[0]][locator[1]]['uri'] = quote(new_value, safe='/.-_')
            else:
                rewritten_lines.setdefault(locator[0], []).append(prefix + ' ' + new_value)
        if Path(source).suffix.lower() == '.gltf':
            target.write_text(json.dumps(document, indent=2), encoding='utf-8')
        else:
            for index, values in rewritten_lines.items():
                lines[index] = '\n'.join(values)
            target.write_text('\n'.join(lines) + '\n', encoding='utf-8')

"""Houdini adapters. Scene reads/edits run on Houdini's main thread."""
import json
import os
from pathlib import Path
import time
from .files import TOKENS, resolve_files


def references():
    import hou
    rows = []
    for parm, reported in hou.fileReferences():
        raw = parm.unexpandedString() if parm is not None and not parm.keyframes() else reported
        if not raw:
            continue
        row = dict(parm=parm.path() if parm else None, raw=raw)
        if raw.startswith(('op:', 'opdef:', 'oplib:')):
            row.update(status='embedded', expanded=raw)
        elif parm and parm.parmTemplate().tags().get('filechooser_mode', '').lower() in ('write', 'writefile'):
            row.update(status='output', expanded=raw, note='Output destination; not an input dependency.')
        elif '`' in raw or (parm and parm.keyframes()):
            row.update(status='unsupported', expanded=raw, note='Expression/keyframed path; bake or review manually.')
        elif not parm:
            expanded = hou.expandString(raw)
            if expanded == 'Embedded':
                row.update(status='embedded', expanded=expanded)
            elif Path(expanded).suffix.lower() in ('.hda', '.hdalc', '.hdanc', '.otl', '.otllc', '.otlnc'):
                row.update(expanded=os.path.abspath(expanded), kind='hda',
                           note='External HDA library; included and embedded in collected scene copies.')
            else:
                row.update(status='unsupported', expanded=expanded, note='Unrecognized non-parameter dependency.')
        else:
            protected = []
            def stash(match):
                protected.append(match.group())
                return '__SOUL_TOKEN_{}__'.format(len(protected) - 1)
            expanded = hou.expandString(TOKENS.sub(stash, raw))
            for i, token in enumerate(protected):
                expanded = expanded.replace('__SOUL_TOKEN_{}__'.format(i), token)
            if '://' in expanded or '[' in expanded or Path(expanded).suffix.lower() == '.usdz':
                row.update(status='unsupported', note='Non-local path or packaged USD; manual review required.')
            row['expanded'] = os.path.abspath(expanded)
        rows.append(row)
    return rows


def apply_relinks(proposals):
    import hou
    planned = []
    for row in proposals:
        if not row.get('proposal'):
            continue
        parm = hou.parm(row['parm'])
        if parm is None or parm.keyframes() or parm.isLocked() or parm.unexpandedString() != row['raw']:
            raise ValueError('Scene changed or parameter is not editable. Rescan: ' + row['parm'])
        if not resolve_files(row['proposal']):
            raise ValueError('Replacement no longer exists: ' + row['proposal'])
        planned.append((parm, row['raw'], row['proposal']))
    if not planned:
        raise ValueError('No unambiguous selected replacements to apply.')
    report = Path(hou.homeHoudiniDirectory()) / 'soulassetlib' / 'relink-history'
    report.mkdir(parents=True, exist_ok=True)
    path = report / ('relink-' + str(time.time_ns()) + '.json')
    path.write_text(json.dumps([{'parm': p.path(), 'old': old, 'new': new}
                               for p, old, new in planned], indent=2), encoding='utf-8')
    changed = []
    with hou.undos.group('SoulAssetLib Relink Files'):
        try:
            for parm, old, new in planned:
                parm.set(new)
                changed.append((parm, old))
        except Exception:
            for parm, old in reversed(changed):
                parm.set(old)
            raise
    return len(changed), str(path)

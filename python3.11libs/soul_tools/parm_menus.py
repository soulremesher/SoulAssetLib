from __future__ import annotations

import os
import re


def _roots():
    from soul_path_utils import get_env_roots
    return get_env_roots()


def _to_absolute(raw: str, roots) -> str | None:
    """rel->abs: substitute the path-root env vars, word-boundary matched so
    $JOBINDEX isn't mangled by $JOB, leaving $F/<UDIM> tokens intact. None when
    no root var is referenced."""
    out = raw
    hit = False
    for var_expr, root in roots:
        name = re.escape(var_expr[1:])
        root = root.replace('\\', '/')
        brace = re.compile(r'\$\{' + name + r'\}')
        bare = re.compile(r'\$' + name + r'(?![A-Za-z0-9_])')
        if brace.search(out) or bare.search(out):
            hit = True
            out = bare.sub(root, brace.sub(root, out))
    return out.replace('\\', '/') if hit else None


def _flip(raw: str, roots) -> str | None:
    """Toggle a path parm between $ROOT-relative and absolute through the shared
    soul_path_utils roots. None if no root matches in either direction."""
    from soul_path_utils import to_env_relative
    fwd = raw.replace('\\', '/')
    abs_path = _to_absolute(fwd, roots)
    if abs_path is not None:
        return abs_path
    return to_env_relative(fwd, roots)


def _string_parms(kwargs):
    try:
        import hou
        out = []
        for p in kwargs.get('parms') or []:
            try:
                if p.parmTemplate().type() == hou.parmTemplateType.String:
                    out.append(p)
            except Exception:
                pass
        return out
    except Exception:
        return []


def has_string_parm(kwargs) -> bool:
    return bool(_string_parms(kwargs))


def open_folder(kwargs):
    import hou
    parms = _string_parms(kwargs)
    if not parms:
        return
    expanded = hou.text.expandString(parms[0].unexpandedString())
    if not expanded:
        return
    if os.path.isdir(expanded):
        target = expanded.rstrip('/\\') + '/'
    elif os.path.isfile(expanded):
        target = expanded
    else:
        target = os.path.dirname(expanded) + '/'
    hou.ui.showInFileBrowser(target)


def toggle_path_format(kwargs):
    import hou
    roots = _roots()
    changed = 0
    for parm in _string_parms(kwargs):
        raw = parm.unexpandedString()
        if not raw:
            continue
        new = _flip(raw, roots)
        if new and new != raw:
            parm.set(new)
            changed += 1
    if changed == 0:
        hou.ui.setStatusMessage(
            'SoulAssetLib: no $JOB/$ASSETS/$HIP/$STUDIO root matched this path.',
            severity=hou.severityType.Warning,
        )


if __name__ == '__main__':
    roots = [('$ASSETS', 'D:/assets'), ('$JOB', 'D:/job')]
    assert _to_absolute('$ASSETS/render/$F4.exr', roots) == 'D:/assets/render/$F4.exr'  # keep $F
    assert _to_absolute('${JOB}/a.bgeo', roots) == 'D:/job/a.bgeo'
    assert _to_absolute('$JOBINDEX/a.exr', roots) is None    # word boundary: $JOB not in $JOBINDEX
    assert _to_absolute('C:/abs/foo.exr', roots) is None
    assert _flip('$ASSETS/render/$F4.exr', roots) == 'D:/assets/render/$F4.exr'
    assert _flip('D:/assets/render/$F4.exr', roots) == '$ASSETS/render/$F4.exr'   # abs->rel via to_env_relative
    print('parm_menus self-check OK')

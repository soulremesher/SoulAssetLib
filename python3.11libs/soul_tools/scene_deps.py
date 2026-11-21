from __future__ import annotations

import fnmatch
import glob
import os
import re
from dataclasses import dataclass


def _looks_like_expression(raw: str) -> bool:
    s = raw.strip()
    return s.startswith(('op:', 'ch(', 'chs(', '`'))


_CATEGORY_BY_EXT = {
    '.exr': 'tex', '.hdr': 'tex', '.hdri': 'tex', '.rat': 'tex', '.tx': 'tex',
    '.tex': 'tex', '.ptx': 'tex', '.png': 'tex', '.jpg': 'tex', '.jpeg': 'tex',
    '.tif': 'tex', '.tiff': 'tex', '.bmp': 'tex', '.tga': 'tex', '.psd': 'tex',
    '.dpx': 'tex', '.cin': 'tex',
    '.bgeo': 'geo', '.bgeo.sc': 'geo', '.obj': 'geo', '.fbx': 'geo',
    '.ply': 'geo', '.geo': 'geo',
    '.abc': 'abc',
    '.vdb': 'vdb',
    '.usd': 'usd', '.usda': 'usd', '.usdc': 'usd', '.usdz': 'usd',
}
# Scan candidates derive from the category map so the two can't drift (a mapped-but-
# never-scanned ext was a real bug); the extras scan but collect under misc/.
_FILE_EXTS: frozenset[str] = frozenset(_CATEGORY_BY_EXT) | {'.rs', '.orbx', '.hip', '.hipnc', '.ies'}


@dataclass
class FileRef:
    node_path: str
    parm_name: str
    raw: str
    expanded: str
    missing: bool
    proposed_raw: str | None = None
    proposed_note: str | None = None
    usd_layer: str = ''
    usd_root: str = ''
    usd_error: str = ''
    usd_template: bool = False
    parm_raw: str | None = None


_UDIM_RE = re.compile(r'<UDIM>|<UVTILE>|%\(UDIM\)d', re.IGNORECASE)
# $F / $F4 / $FF (float frame); the lookahead rejects $FAB_LIBRARY_ROOT etc.
_FRAME_DETECT_RE = re.compile(r'\$FF?\d*(?![A-Za-z_])')
_SEQ_SPLIT_RE = re.compile(r'\$FF?\d*(?![A-Za-z_])|<UDIM>|<UVTILE>|%\(UDIM\)d', re.IGNORECASE)
_BACKTICK_RE = re.compile(r'`[^`]*`')
# _SEQ_SPLIT_RE plus backtick expressions (backtick first, group-free so re.split drops the delimiter)
_MATCH_SPLIT_RE = re.compile(r'`[^`]*`|\$FF?\d*(?![A-Za-z_])|<UDIM>|<UVTILE>|%\(UDIM\)d', re.IGNORECASE)
_USD_CLIP_TOKEN_RE = re.compile(r'(?<=\.)#+(?=\.)')
_MATCH_USD_CLIP_SPLIT_RE = re.compile(_MATCH_SPLIT_RE.pattern + '|' + _USD_CLIP_TOKEN_RE.pattern, re.IGNORECASE)


def _path_exists(expanded: str) -> bool:
    if not _UDIM_RE.search(expanded):
        return os.path.exists(expanded)
    pattern = _UDIM_RE.sub('*', expanded.replace('\\', '/'))
    return bool(glob.glob(pattern))


def has_token(p: str, usd_template: bool = False) -> bool:
    return bool(_FRAME_DETECT_RE.search(p) or _UDIM_RE.search(p)
                or (usd_template and _USD_CLIP_TOKEN_RE.search(p)))


def seq_glob(path_with_tokens: str) -> str:
    """Frame/UDIM tokens -> '*', literal segments glob-escaped. Pure; the input
    must already have its env vars resolved."""
    parts = _SEQ_SPLIT_RE.split(path_with_tokens.replace('\\', '/'))
    return '*'.join(glob.escape(s) for s in parts)


def member_pattern(raw: str) -> str:
    """Glob pattern for a ref's on-disk members: env vars expanded per segment
    so $F/<UDIM> tokens survive, then tokens -> '*'. Uses hou — main thread only."""
    import hou
    parts = _SEQ_SPLIT_RE.split(raw.replace('\\', '/'))
    return '*'.join(glob.escape(hou.text.expandString(s)) for s in parts)


def raw_basename(raw: str) -> str:
    """basename that survives an embedded backtick expression containing '/', e.g.
    Var10_LOD`chs("../set_LOD/lod")`.fbx — os.path.basename splits inside the expr.
    Masks backtick spans (length-preserving) then rfinds the real separator; the
    returned slice is byte-identical to raw so a written-back expression is exact."""
    fwd = raw.replace('\\', '/')
    masked = _BACKTICK_RE.sub(lambda m: '\0' * len(m.group()), fwd)
    i = masked.rfind('/')
    return raw[i + 1:] if i >= 0 else raw


def match_glob(name: str, usd_template: bool = False) -> str:
    """Filename glob with frame/UDIM tokens AND backtick expressions turned into
    '*', literal segments glob-escaped. A plain name yields itself (no wildcard),
    so glob-matching stays equivalent to an exact-name test. Pure."""
    splitter = _MATCH_USD_CLIP_SPLIT_RE if usd_template else _MATCH_SPLIT_RE
    return '*'.join(glob.escape(s) for s in splitter.split(name))


def _best_dir_match(original_expanded: str, dirs: list[str]) -> str:
    orig_parts = set(original_expanded.replace('\\', '/').lower().split('/'))
    def score(d: str) -> int:
        return len(orig_parts & set(d.lower().split('/')))
    return max(dirs, key=score)


def _probe_dir(ref: FileRef, new_root: str, fname_pat: str) -> str | None:
    """Structure-preserving probe: try new_root + shrinking directory tails of the
    ref's expanded dir, glob-matching fname_pat in each. Returns the matched
    directory (forward-slashed) or None. cand_dir is glob-escaped so a folder
    containing []*? is matched literally (fname_pat is already token-escaped)."""
    exp = ref.expanded.replace('\\', '/')
    dir_parts = [p for p in os.path.dirname(exp).split('/') if p and ':' not in p]
    for i in range(len(dir_parts) + 1):
        cand_dir = os.path.join(new_root, *dir_parts[i:])
        if any(os.path.isfile(p) for p in glob.glob(os.path.join(glob.escape(cand_dir), fname_pat))):
            return cand_dir.replace('\\', '/')
    return None


def _walk_index(new_root, exact_names, wild_pats):
    """Single os.walk of new_root. exact_names: set of lowered filenames ->
    {name: [dirs]}. wild_pats: list of (id(ref), glob) -> {id: [dirs]} via fnmatch.
    ponytail: fallback is O(files x wild_pats); only unresolved refs reach it, and
    it's a manual op — bucket to keep the exact-name common case O(1)."""
    exact_hits: dict[str, list[str]] = {}
    wild_hits: dict[int, list[str]] = {rid: [] for rid, _ in wild_pats}
    if not os.path.isdir(new_root):
        return exact_hits, wild_hits
    wild_l = [(rid, pat.lower()) for rid, pat in wild_pats]     # case-fold both sides (fnmatch is case-sensitive on POSIX)
    for dirpath, _, files in os.walk(new_root, onerror=lambda e: None):
        d = dirpath.replace('\\', '/')
        for f in files:
            fl = f.lower()
            if fl in exact_names:
                exact_hits.setdefault(fl, []).append(d)
            for rid, pat in wild_l:
                if fnmatch.fnmatch(fl, pat):
                    wild_hits[rid].append(d)
    return exact_hits, wild_hits


_RES_TOKEN_RE = re.compile(r'(?<![0-9A-Za-z])(\d{1,2}[Kk]|512|1024|2048|4096|8192|16384)(?![0-9A-Za-z])')


def _last_res_token(name: str) -> re.Match | None:
    m = None
    for m in _RES_TOKEN_RE.finditer(name):
        pass
    return m


def res_pixels(token: str) -> int:
    """'8K' -> 8192, '4096' -> 4096. For sorting resolution tokens."""
    return int(token[:-1]) * 1024 if token[-1] in 'Kk' else int(token)


def find_res_alternatives(refs: list[FileRef], new_root: str) -> dict[int, dict[str, tuple[str, str]]]:
    """Resolution fallback for refs _compute_proposals left unresolved: the same
    filename with its resolution token (8K/4096/...) wildcarded, searched with the
    same probe-then-walk strategy. Returns {id(ref): {'4K': (dir, filename), ...}}.
    Pure I/O; no hou — safe off-thread.
    ponytail: $F/UDIM/backtick refs skipped — res-swap on top of token stitching is
    a cross-product with no known real case."""

    def _variants_in(dir_path: str, prefix: str, suffix: str, gl: str) -> dict[str, tuple[str, str]]:
        out: dict[str, tuple[str, str]] = {}
        for p in glob.glob(os.path.join(glob.escape(dir_path), gl)):
            if not os.path.isfile(p):
                continue
            f = os.path.basename(p)
            token = f[len(prefix):len(f) - len(suffix)]
            if _RES_TOKEN_RE.fullmatch(token):
                out[token.upper()] = (dir_path.replace('\\', '/'), f)
        return out

    alternatives: dict[int, dict[str, tuple[str, str]]] = {}
    pend: list[tuple[FileRef, str, str, str]] = []
    for ref in refs:
        pat_base = os.path.basename(ref.expanded.replace('\\', '/'))
        if '`' in ref.raw or has_token(pat_base, usd_template=ref.usd_template):
            continue
        m = _last_res_token(pat_base)
        if m is None:
            continue
        prefix, suffix = pat_base[:m.start()], pat_base[m.end():]
        gl = glob.escape(prefix) + '*' + glob.escape(suffix)
        found_dir = _probe_dir(ref, new_root, gl)
        if found_dir is not None:
            hits = _variants_in(found_dir, prefix, suffix, gl)
            if hits:
                alternatives[id(ref)] = hits
                continue
        pend.append((ref, prefix, suffix, gl))
    if pend:
        _, wild_hits = _walk_index(new_root, set(), [(id(r), gl) for r, _, _, gl in pend])
        for ref, prefix, suffix, gl in pend:
            by_res: dict[str, list[tuple[str, str]]] = {}
            for d in dict.fromkeys(wild_hits.get(id(ref), ())):
                for res, hit in _variants_in(d, prefix, suffix, gl).items():
                    by_res.setdefault(res, []).append(hit)
            if by_res:
                sel: dict[str, tuple[str, str]] = {}
                for res, hits in by_res.items():
                    dirs = [h[0] for h in hits]
                    sel[res] = hits[dirs.index(_best_dir_match(ref.expanded, dirs))]
                alternatives[id(ref)] = sel
    return alternatives


_NON_ALNUM_RE = re.compile(r'[^0-9a-z]+')


def _lcs_len(a: str, b: str) -> int:
    if not a or not b:
        return 0
    prev = [0] * (len(b) + 1)
    best = 0
    for ca in a:
        cur = [0] * (len(b) + 1)
        for j, cb in enumerate(b, 1):
            if ca == cb:
                cur[j] = prev[j - 1] + 1
                if cur[j] > best:
                    best = cur[j]
        prev = cur
    return best


def _fuzzy_key(fname: str) -> tuple[str, str, str] | None:
    """(channel, normalized stem, res token) for a texture filename, or None.
    channel = the last underscore token of the stem; the stem is lowercased,
    res-token-stripped, and squeezed to alphanumerics."""
    stem, ext = os.path.splitext(fname)
    if ext.lower() not in _CATEGORY_BY_EXT or _CATEGORY_BY_EXT[ext.lower()] != 'tex':
        return None
    stem = stem.lower()
    if '_' not in stem:
        return None
    m = _last_res_token(stem)
    res = m.group() if m else ''
    if m:
        stem = stem[:m.start()] + stem[m.end():]
    body, channel = stem.rsplit('_', 1)
    if not channel or not body:
        return None
    return channel, _NON_ALNUM_RE.sub('', body), res


def find_fuzzy_matches(refs: list[FileRef], new_root: str,
                       prefix: str = 'gsg', min_score: float = 0.6) -> dict[int, tuple[str, float]]:
    """Last-resort matcher for vendors that renamed their whole catalog (GSG's
    historical naming switches): same channel suffix, normalized-stem longest-
    common-substring scored against the OLD stem. Only nominates when the best
    candidate stem is strictly better than every other stem (ambiguity stays
    missing); res-variant families of one stem collapse to the largest res.
    Returns {id(ref): (path, score)}. Pure I/O; no hou — safe off-thread.
    ponytail: gated to `prefix`-named files on BOTH sides by design — widen only
    if another vendor demonstrably re-keys its catalog."""
    wanted: list[tuple[FileRef, str, str]] = []
    for ref in refs:
        pat_base = os.path.basename(ref.expanded.replace('\\', '/'))
        if '`' in ref.raw or has_token(pat_base, usd_template=ref.usd_template) or not pat_base.lower().startswith(prefix):
            continue
        key = _fuzzy_key(pat_base)
        if key:
            wanted.append((ref, key[0], key[1]))
    if not wanted or not os.path.isdir(new_root):
        return {}

    channels = {ch for _, ch, _ in wanted}
    candidates: dict[str, list[tuple[str, str, str]]] = {}   # channel -> [(norm, res, path)]
    for dirpath, _, files in os.walk(new_root, onerror=lambda e: None):
        d = dirpath.replace('\\', '/')
        for f in files:
            if not f.lower().startswith(prefix):
                continue
            key = _fuzzy_key(f)
            if key and key[0] in channels:
                candidates.setdefault(key[0], []).append((key[1], key[2], f'{d}/{f}'))

    out: dict[int, tuple[str, float]] = {}
    for ref, channel, norm_old in wanted:
        by_stem: dict[str, list[tuple[str, str]]] = {}
        for norm, res, path in candidates.get(channel, ()):
            by_stem.setdefault(norm, []).append((res, path))
        scored = sorted(((_lcs_len(norm_old, norm) / len(norm_old), norm)
                         for norm in by_stem), reverse=True)
        if not scored or scored[0][0] < min_score:
            continue
        if len(scored) > 1 and scored[1][0] == scored[0][0]:
            continue
        family = by_stem[scored[0][1]]
        family.sort(key=lambda rp: res_pixels(rp[0]) if rp[0] else 0, reverse=True)
        out[id(ref)] = (family[0][1], scored[0][0])
    return out


def _compute_proposals(refs: list[FileRef], new_root: str) -> dict[int, str]:
    """Pure I/O scan -> {id(ref): new path}. Handles plain, UDIM/UVTILE, $F frame
    and embedded-backtick-expression refs uniformly: locate by globbing the token/
    expression to '*', apply by keeping only the found directory and stitching the
    original token/expression basename back on. No hou calls; safe off-thread."""
    proposals: dict[int, str] = {}
    unresolved: list[tuple[FileRef, str, str, str]] = []
    for ref in refs:
        out_base = raw_basename(ref.raw)                              # written value: tokens/exprs kept
        pat_base = os.path.basename(ref.expanded.replace('\\', '/'))  # on-disk name: vars/backtick resolved
        fname_pat = match_glob(pat_base, usd_template=ref.usd_template)
        found_dir = _probe_dir(ref, new_root, fname_pat)
        if found_dir is None:
            unresolved.append((ref, out_base, pat_base, fname_pat))
        else:
            proposals[id(ref)] = f'{found_dir}/{out_base}'
    if not unresolved:
        return proposals

    exact_names: set[str] = set()
    wild_pats: list[tuple[int, str]] = []
    for ref, out_base, pat_base, fname_pat in unresolved:
        if has_token(pat_base, usd_template=ref.usd_template):
            wild_pats.append((id(ref), fname_pat))
        else:
            exact_names.add(pat_base.lower())
    exact_hits, wild_hits = _walk_index(new_root, exact_names, wild_pats)
    for ref, out_base, pat_base, fname_pat in unresolved:
        dirs = (wild_hits.get(id(ref)) if has_token(pat_base, usd_template=ref.usd_template)
                else exact_hits.get(pat_base.lower())) or []
        if dirs:
            best = _best_dir_match(ref.expanded, list(dict.fromkeys(dirs)))
            proposals[id(ref)] = f'{best}/{out_base}'
    return proposals


def is_absolute_path(value: str) -> bool:
    return os.path.isabs(value) or value.startswith(('/', '\\'))


def _expanded_for(parm, raw: str) -> str:
    """Node-context path for a file ref. hou.text.expandString has no node context, so an
    embedded `chs("../..")` collapses to '' and the ref reads as falsely missing;
    parm.eval() resolves it. A relative eval is anchored to $HIP unconditionally
    (Houdini's own file-parm resolution rule) — gating on existence would make a
    MISSING file fall back to the collapsed raw and vanish from the missing list.
    Only backtick refs need it; falls back to expandString on eval error."""
    import hou
    if '`' in raw:
        try:
            evaluated = parm.eval()
        except Exception:
            evaluated = ''
        if evaluated:
            if is_absolute_path(evaluated):
                return evaluated
            return hou.text.expandString('$HIP') + '/' + evaluated.replace('\\', '/')
    try:
        expanded = hou.text.expandString(raw)
        if (not is_absolute_path(expanded)
                and os.path.splitext(expanded)[1].lower() in ('.usd', '.usda', '.usdc', '.usdz')):
            expanded = os.path.join(hou.text.expandString('$HIP'), expanded)
        return expanded
    except Exception:
        return raw


def _set_string_parm(node_path: str, parm_name: str, value: str) -> bool:
    import hou
    try:
        node = hou.node(node_path)
        if node is None:
            return False
        parm = node.parm(parm_name)
        if parm is None:
            return False
        if parm.parmTemplate().type() != hou.parmTemplateType.String:
            return False
        parm.set(value)
        return True
    except (hou.OperationFailed, hou.PermissionError, TypeError, ValueError):
        return False


class ScanCancelled(Exception):
    """Raised by a scan_scene(progress=…) callback to abort the scan early."""


def usd_refs_for(ref: FileRef, replacements=None, validate_file=None, progress=None) -> list[FileRef]:
    if os.path.splitext(ref.expanded)[1].lower() not in ('.usd', '.usda', '.usdc', '.usdz'):
        return []
    from soul_tools.usd_deps import inspect_usd
    graph = inspect_usd(ref.expanded, replacements=replacements,
                        validate_file=validate_file, progress=progress)
    return [FileRef(node_path=ref.node_path, parm_name=ref.parm_name,
                    raw=asset.raw, expanded=asset.expanded, missing=asset.missing,
                    usd_layer=asset.layer_path, usd_root=graph.root_path,
                    usd_template=asset.usd_template)
            for asset in graph.refs]


def scan_scene(progress=None, include_usd=False) -> list[FileRef]:
    import hou
    seen: set[tuple[str, str]] = set()
    parms = []

    for _fi, (parm, _) in enumerate(hou.fileReferences()):
        if progress and _fi % 200 == 0:
            progress(len(parms))
        try:
            node = parm.node()
            if node is None:
                continue
            key = (node.path(), parm.name())
        except Exception:
            continue
        if key not in seen:
            seen.add(key)
            parms.append(parm)

    for _n, node in enumerate(hou.node('/').allSubChildren()):
        if progress and _n % 100 == 0:
            progress(len(parms))
        for parm in node.parms():
            key = (node.path(), parm.name())
            if key in seen:
                continue
            try:
                if parm.parmTemplate().type() != hou.parmTemplateType.String:
                    continue
                raw = parm.unexpandedString()
            except Exception:
                continue
            if not raw or _looks_like_expression(raw):
                continue
            if not any(raw.lower().endswith(ext) for ext in _FILE_EXTS):
                continue
            seen.add(key)
            parms.append(parm)

    _houdini_temp = os.path.normcase(hou.text.expandString('$HOUDINI_TEMP_DIR'))

    refs: list[FileRef] = []
    for _i, parm in enumerate(parms):
        if progress and _i % 200 == 0:
            progress(len(parms))          # total candidates — monotonic with the collection phase
        try:
            raw = parm.unexpandedString()
        except Exception:
            continue
        if not raw or _looks_like_expression(raw):
            continue
        expanded = _expanded_for(parm, raw)
        if not expanded or not is_absolute_path(expanded):
            continue
        if expanded.lower().endswith('.db'):
            continue
        if '$HOUDINI_TEMP_DIR' in raw:
            continue
        _temp_prefix = _houdini_temp if _houdini_temp.endswith(os.sep) else _houdini_temp + os.sep
        if _houdini_temp and os.path.normcase(expanded).startswith(_temp_prefix):
            continue
        try:
            node = parm.node()
            if node is None:
                continue
            if node.type().category().name() in ('Driver', 'Top'):
                continue
            node_path = node.path()
        except Exception:
            continue
        refs.append(FileRef(
            node_path=node_path,
            parm_name=parm.name(),
            raw=raw,
            expanded=expanded,
            missing=not _path_exists(expanded),
        ))

    if include_usd:
        from soul_tools.usd_deps import UsdDependencyError
        for ref in list(refs):
            if not ref.missing and os.path.splitext(ref.expanded)[1].lower() in ('.usd', '.usda', '.usdc', '.usdz'):
                try:
                    refs.extend(usd_refs_for(ref, progress=(lambda: progress(len(parms))) if progress else None))
                except UsdDependencyError as exc:
                    ref.usd_error = str(exc)
                    ref.missing = True
    refs.sort(key=lambda r: (not r.missing, r.node_path))
    return refs


if __name__ == '__main__':
    import tempfile

    assert _looks_like_expression('`chs("../foo")`')
    assert _looks_like_expression('op:/obj/geo')
    assert not _looks_like_expression('$JOB/tex/wood.exr')

    assert has_token('$JOB/render.$F4.exr')
    assert has_token('$JOB/render.$FF.exr')                  # float-frame variable
    assert has_token('$JOB/tex/wood.<UDIM>.exr')
    assert not has_token('$FAB_LIBRARY_ROOT/tex/wood.exr')   # $FAB is not a frame token
    assert not has_token('$JOB/tex/wood.exr')

    assert seq_glob('D:/p/render.$F4.exr') == 'D:/p/render.*.exr'
    assert seq_glob('D:/p/render.$FF.exr') == 'D:/p/render.*.exr'
    assert seq_glob('D:/p/wood.<UDIM>.exr') == 'D:/p/wood.*.exr'

    d = tempfile.mkdtemp()
    for f in ('render.0001.exr', 'render.0002.exr', 'render.0003.exr', 'tile.1001.exr', 'tile.1002.exr'):
        open(os.path.join(d, f), 'w').close()
    assert len(glob.glob(seq_glob(d.replace('\\', '/') + '/render.$F4.exr'))) == 3
    assert _path_exists(d.replace('\\', '/') + '/tile.<UDIM>.exr')
    assert not _path_exists(d.replace('\\', '/') + '/missing.<UDIM>.exr')

    _bt = 'Var10_LOD`chs("../set_LOD/lod")`.fbx'
    assert raw_basename('$ASSETS/lib/Var10/' + _bt) == _bt       # backtick with internal '/'
    assert raw_basename('$ASSETS/tex/wood.<UDIM>.png') == 'wood.<UDIM>.png'
    assert raw_basename('$ASSETS/tex/wood.exr') == 'wood.exr'
    assert match_glob('wood.<UDIM>.png') == 'wood.*.png'
    assert match_glob('render.$F4.exr') == 'render.*.exr'
    assert match_glob(_bt) == 'Var10_LOD*.fbx'
    assert match_glob('wood.exr') == 'wood.exr'                  # plain -> no wildcard

    def _ref(raw, expanded):
        return FileRef('/n', 'p', raw, expanded, True)
    root = tempfile.mkdtemp().replace('\\', '/')
    for sub, fn in (('tex', 'wood.1001.png'), ('tex', 'wood.1002.png'), ('tex', 'wood.png'),
                    ('seq', 'render.0007.exr'),
                    ('Var10', 'Var10_LOD0.fbx'), ('Var10', 'Var10_LOD2.fbx'),
                    ('flat', 'plain.exr'), ('br[x]', 'card.exr'),
                    ('assets/charA', 'skin.png'), ('assets/charB', 'skin.png')):
        os.makedirs(os.path.join(root, sub), exist_ok=True)
        open(os.path.join(root, sub, fn), 'w').close()

    udim = _ref('$A/old/tex/wood.<UDIM>.png', 'Z:/old/tex/wood.<UDIM>.png')
    frame = _ref('$A/old/seq/render.$F4.exr', 'Z:/old/seq/render.0007.exr')
    lod = _ref('$A/old/Var10/' + _bt, 'Z:/old/Var10/Var10_LOD0.fbx')       # eval'd concrete
    plain = _ref('$A/old/flat/plain.exr', 'Z:/old/flat/plain.exr')
    var = _ref('$A/old/tex/$OS.png', 'Z:/old/tex/wood.png')                # var in filename
    brackets = _ref('$A/old/br[x]/card.exr', 'Z:/old/br[x]/card.exr')      # glob-special dir
    ambig = _ref('$A/proj/charA/tex/skin.png', 'Z:/proj/charA/tex/skin.png')  # forces walk
    props = _compute_proposals([udim, frame, lod, plain, var, brackets, ambig], root)
    assert props[id(udim)] == f'{root}/tex/wood.<UDIM>.png', props.get(id(udim))
    assert props[id(frame)] == f'{root}/seq/render.$F4.exr', props.get(id(frame))
    assert props[id(lod)] == f'{root}/Var10/' + _bt, props.get(id(lod))     # expr preserved
    assert props[id(plain)] == f'{root}/flat/plain.exr', props.get(id(plain))
    assert props[id(var)] == f'{root}/tex/$OS.png', props.get(id(var))      # matched via expanded, $OS kept
    assert props[id(brackets)] == f'{root}/br[x]/card.exr', props.get(id(brackets))  # []-dir escaped
    assert props[id(ambig)] == f'{root}/assets/charA/skin.png', props.get(id(ambig))  # nearest

    assert _last_res_token('tjenbgsfw_8K_Albedo.jpg').group() == '8K'
    assert _last_res_token('Rock_4096_Normal.exr').group() == '4096'
    assert _last_res_token('wood_v001.png') is None                     # version, not a resolution
    assert res_pixels('8K') == 8192 and res_pixels('2k') == 2048 and res_pixels('4096') == 4096

    os.makedirs(os.path.join(root, 'surf'), exist_ok=True)
    for fn in ('tj_4K_Albedo.jpg', 'tj_2K_Albedo.jpg', 'tj_extra_Albedo.jpg', 'tj_Preview.png'):
        open(os.path.join(root, 'surf', fn), 'w').close()
    res8 = _ref('$A/old/surf/tj_8K_Albedo.jpg', 'Z:/old/surf/tj_8K_Albedo.jpg')
    nores = _ref('$A/old/surf/tj_Roughness.jpg', 'Z:/old/surf/tj_Roughness.jpg')
    seq = _ref('$A/old/surf/tj_8K_Albedo.<UDIM>.jpg', 'Z:/old/surf/tj_8K_Albedo.<UDIM>.jpg')
    open(os.path.join(root, 'surf', 'plate_2K'), 'w').close()
    bare = _ref('$A/old/surf/plate_8K', 'Z:/old/surf/plate_8K')          # token at end, no extension
    alts = find_res_alternatives([res8, nores, seq, bare], root)
    assert set(alts) == {id(res8), id(bare)}, alts                       # no-token + UDIM refs skipped
    assert alts[id(bare)] == {'2K': (f'{root}/surf', 'plate_2K')}, alts[id(bare)]
    assert alts[id(res8)] == {'4K': (f'{root}/surf', 'tj_4K_Albedo.jpg'),
                              '2K': (f'{root}/surf', 'tj_2K_Albedo.jpg')}, alts[id(res8)]

    assert _fuzzy_key('GSG_Terrazzo_34A_basecolor.jpg') == ('basecolor', 'gsgterrazzo34a', '')
    assert _fuzzy_key('GSG_MC010_A067_Terrazzo34A_4k_basecolor.jpg') == ('basecolor', 'gsgmc010a067terrazzo34a', '4k')
    assert _fuzzy_key('GSG_Terrazzo_34A.fbx') is None                   # not a texture ext
    assert _lcs_len('gsgterrazzo34a', 'gsgmc010a067terrazzo34a') == len('terrazzo34a')

    gdir = os.path.join(root, 'gsg', 'GSG_MC010_A067_Terrazzo34A')
    os.makedirs(gdir, exist_ok=True)
    for fn in ('GSG_MC010_A067_Terrazzo34A_4k_basecolor.jpg', 'GSG_MC010_A067_Terrazzo34A_1k_basecolor.jpg',
               'GSG_MC010_A067_Terrazzo34A_4k_roughness.jpg', 'GSG_MC010_A068_Terrazzo34B_4k_basecolor.jpg'):
        open(os.path.join(gdir, fn), 'w').close()
    g_bc = _ref('$A/old/GSG_Terrazzo_34A/GSG_Terrazzo_34A_basecolor.jpg',
                'Z:/old/GSG_Terrazzo_34A/GSG_Terrazzo_34A_basecolor.jpg')
    g_rg = _ref('$A/old/GSG_Terrazzo_34A/GSG_Terrazzo_34A_roughness.jpg',
                'Z:/old/GSG_Terrazzo_34A/GSG_Terrazzo_34A_roughness.jpg')
    non_gsg = _ref('$A/old/flat/other_basecolor.jpg', 'Z:/old/flat/other_basecolor.jpg')
    fz = find_fuzzy_matches([g_bc, g_rg, non_gsg], root)
    assert set(fz) == {id(g_bc), id(g_rg)}, fz                          # non-GSG names never matched
    gdirf = gdir.replace('\\', '/')
    path, score = fz[id(g_bc)]
    assert path == f'{gdirf}/GSG_MC010_A067_Terrazzo34A_4k_basecolor.jpg', path   # 34A beats 34B; 4k beats 1k
    assert score > 0.6
    assert fz[id(g_rg)][0] == f'{gdirf}/GSG_MC010_A067_Terrazzo34A_4k_roughness.jpg'

    open(os.path.join(gdir, 'GSG_MC010_A067_Terrazzo34A_4k_normal.jpg'), 'w').close()
    open(os.path.join(gdir, 'GSG_MC011_B067_Terrazzo34A_4k_normal.jpg'), 'w').close()
    g_tie = _ref('$A/old/GSG_Terrazzo_34A/GSG_Terrazzo_34A_normal.jpg',
                 'Z:/old/GSG_Terrazzo_34A/GSG_Terrazzo_34A_normal.jpg')
    assert id(g_tie) not in find_fuzzy_matches([g_tie], root)           # two stems tie -> ambiguous, stays missing

    print('scene_deps self-check OK')

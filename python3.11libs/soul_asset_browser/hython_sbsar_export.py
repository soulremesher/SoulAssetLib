"""Standalone hython helper to bake ``.sbsar`` files into PBR texture maps.

Uses Houdini's native ``Cop2/labs::sbs_archive`` + ``rop_comp`` nodes.
Respects ``preferred_res`` (1K/2K/4K/8K) and ``preferred_maps`` filter settings.

CLI usage:
    hython.exe -B hython_sbsar_export.py <manifest.json>
"""

from __future__ import annotations

import json
import os
import re
import sys


RES_TO_PIXELS = {
    '1K': (1024, 10),
    '2K': (2048, 11),
    '4K': (4096, 12),
    '8K': (8192, 13),
}

_USAGE_EXACT = {
    'basecolor': 'basecolor',
    'albedo': 'basecolor',
    'diffuse': 'basecolor',
    'diff': 'basecolor',
    'color': 'basecolor',
    'col': 'basecolor',
    'normal': 'normal',
    'nrm': 'normal',
    'nor': 'normal',
    'roughness': 'roughness',
    'rough': 'roughness',
    'glossiness': 'roughness',
    'gloss': 'roughness',
    'metalness': 'metalness',
    'metallic': 'metalness',
    'metal': 'metalness',
    'displacement': 'displacement',
    'height': 'displacement',
    'disp': 'displacement',
    'bump': 'displacement',
    'ambientocclusion': 'ao',
    'ao': 'ao',
    'occlusion': 'ao',
    'arm': 'arm',
    'orm': 'arm',
    'occlusionroughnessmetallic': 'arm',
    'opacity': 'opacity',
    'alpha': 'opacity',
    'transparency': 'opacity',
    'mask': 'opacity',
    'emissive': 'emissive',
    'emission': 'emissive',
}

_USAGE_CONTAINS = (
    ('basecolor', 'basecolor'),
    ('albedo', 'basecolor'),
    ('diffuse', 'basecolor'),
    ('normal', 'normal'),
    ('roughness', 'roughness'),
    ('glossiness', 'roughness'),
    ('metallic', 'metalness'),
    ('metalness', 'metalness'),
    ('displacement', 'displacement'),
    ('height', 'displacement'),
    ('ambientocclusion', 'ao'),
    ('occlusion', 'ao'),
    ('opacity', 'opacity'),
    ('emissive', 'emissive'),
    ('emission', 'emissive'),
)

_CHANNEL_ALIASES = {
    'albedo': 'basecolor',
    'diffuse': 'basecolor',
    'color': 'basecolor',
    'col': 'basecolor',
    'glossiness': 'roughness',
    'bump': 'displacement',
    'height': 'displacement',
}


_USAGE_RANK = {
    'basecolor': 0,
    'albedo': 1,
    'diffuse': 2,
    'color': 3,
    'col': 4,
    'normal': 0,
    'nrm': 1,
    'nor': 2,
    'roughness': 0,
    'rough': 1,
    'glossiness': 2,
    'gloss': 3,
    'metalness': 0,
    'metallic': 1,
    'metal': 2,
    'displacement': 0,
    'height': 1,
    'disp': 2,
    'bump': 3,
    'ambientocclusion': 0,
    'ao': 1,
    'occlusion': 2,
    'arm': 0,
    'orm': 1,
    'occlusionroughnessmetallic': 2,
    'opacity': 0,
    'alpha': 1,
    'transparency': 2,
    'mask': 3,
    'emissive': 0,
    'emission': 1,
}


def _channel_folder_toggle_names(sbs_node) -> set[str]:
    """Return parm names of ``Toggle`` controls inside the ``Channels`` folder."""
    import hou

    names: set[str] = set()
    try:
        ptg = sbs_node.parmTemplateGroup()
        root_folder = ptg.find('substance_parms2')
        if root_folder is None:
            return names
        for pt in root_folder.parmTemplates():
            if pt.type() in (hou.parmTemplateType.Folder, hou.parmTemplateType.FolderSet):
                lbl = (pt.label() or '').strip().lower()
                pnm = (pt.name() or '').strip().lower()
                if lbl == 'channels' or pnm == 'sbs_channels':
                    for child in pt.parmTemplates():
                        if child.type() == hou.parmTemplateType.Toggle:
                            names.add(child.name())
    except Exception:
        pass
    return names


def _configure_sbs_channel_toggles(sbs_node, wanted_channels: set[str]) -> None:
    """Enable dynamic ``sbs_<channel>`` toggle parms inside Channels matching *wanted_channels*."""
    if not wanted_channels:
        return
    import hou

    channel_toggles = _channel_folder_toggle_names(sbs_node)
    toggle_map = {
        'basecolor': ('sbs_basecolor', 'sbs_albedo', 'sbs_diffuse'),
        'normal': ('sbs_normal',),
        'roughness': ('sbs_roughness', 'sbs_glossiness'),
        'metalness': ('sbs_metallic', 'sbs_metalness'),
        'displacement': ('sbs_height', 'sbs_displacement'),
        'ao': ('sbs_ambientocclusion', 'sbs_ao'),
        'opacity': ('sbs_opacity',),
        'emissive': ('sbs_emissive',),
    }
    for ch in wanted_channels:
        for pname in toggle_map.get(ch, ()):
            if channel_toggles and pname not in channel_toggles:
                continue
            p = sbs_node.parm(pname)
            if p is not None:
                try:
                    if not channel_toggles and p.parmTemplate().type() != hou.parmTemplateType.Toggle:
                        continue
                    p.set(1)
                    break
                except Exception:
                    pass


def map_plane_to_channel(plane_name: str, *, allow_c_fallback: bool = False) -> str:
    """Map a Houdini COP plane / Substance usage name to a SoulAssetLib PBR channel key."""
    norm = re.sub(r'[^a-z0-9]', '', str(plane_name or '').lower())
    if not norm:
        return ''
    if norm in _USAGE_EXACT:
        return _USAGE_EXACT[norm]
    if allow_c_fallback and norm == 'c':
        return 'basecolor'
    if norm in ('a', 'c'):
        return ''
    for token, ch in _USAGE_CONTAINS:
        if token in norm:
            return ch
    return ''


def _normalize_preferred_maps(preferred_maps) -> set[str]:
    if not preferred_maps:
        return set()
    out = set()
    for ch in preferred_maps:
        k = str(ch or '').strip().lower()
        if k:
            out.add(_CHANNEL_ALIASES.get(k, k))
    return out


def _safe_stem(path: str) -> str:
    stem = os.path.splitext(os.path.basename(path))[0]
    cleaned = re.sub(r'[^A-Za-z0-9_\-]+', '_', stem).strip('_-')
    return cleaned or 'substance_material'


def _extract_parm_specs(sbs_node) -> list[dict]:
    """Read exposed Substance parameters from ``substance_parms2`` without cooking."""
    import hou

    ptg = sbs_node.parmTemplateGroup()
    root_folder = ptg.find('substance_parms2')
    if root_folder is None:
        return []

    specs: list[dict] = []
    skip_names = {'name_image_plane_from_usage', 'outputsize', 'outputsize1', 'outputsize2'}

    def _walk(templates, group_label: str = ''):
        for pt in templates:
            name = pt.name()
            if name in skip_names:
                continue
            ptype = pt.type()
            if ptype in (hou.parmTemplateType.Folder, hou.parmTemplateType.FolderSet):
                sub_label = pt.label() or name
                if sub_label.lower() in ('channels',):
                    # Channels are handled cleanly by the Maps to Export checklist
                    continue
                specs.append({'kind': 'folder', 'name': name, 'label': sub_label})
                if hasattr(pt, 'parmTemplates'):
                    _walk(pt.parmTemplates(), sub_label)
                continue

            label = pt.label() or name
            if name.startswith('sbs_') and group_label.lower() == 'channels':
                continue
            ptup = sbs_node.parmTuple(name)
            if ptup is None:
                continue
            try:
                val = ptup.eval()
            except Exception:
                continue
            num_comp = len(val) if isinstance(val, (tuple, list)) else 1

            if ptype == hou.parmTemplateType.Float:
                if num_comp in (3, 4):
                    specs.append({
                        'kind': 'color',
                        'name': name,
                        'label': label,
                        'default': [float(x) for x in val],
                        'components': num_comp,
                    })
                elif num_comp == 1:
                    mn = float(pt.minValue()) if hasattr(pt, 'minValue') else 0.0
                    mx = float(pt.maxValue()) if hasattr(pt, 'maxValue') else 1.0
                    if mx <= mn:
                        mn, mx = 0.0, 1.0
                    specs.append({
                        'kind': 'float',
                        'name': name,
                        'label': label,
                        'default': float(val[0]),
                        'min': mn,
                        'max': mx,
                    })
            elif ptype == hou.parmTemplateType.Int and num_comp == 1:
                mn = int(pt.minValue()) if hasattr(pt, 'minValue') else 0
                mx = int(pt.maxValue()) if hasattr(pt, 'maxValue') else 100
                if name == 'sbs__randomseed' or 'randomseed' in name.lower():
                    label = 'Random Seed'
                    mn, mx = 0, 99999
                elif mx <= mn:
                    mn, mx = 0, 10000
                specs.append({
                    'kind': 'int',
                    'name': name,
                    'label': label,
                    'default': int(val[0]),
                    'min': mn,
                    'max': mx,
                })
            elif ptype == hou.parmTemplateType.Toggle and num_comp == 1:
                specs.append({
                    'kind': 'toggle',
                    'name': name,
                    'label': label,
                    'default': bool(val[0]),
                })
            elif ptype == hou.parmTemplateType.Menu and num_comp == 1:
                items = list(pt.menuItems()) if hasattr(pt, 'menuItems') else []
                labels = list(pt.menuLabels()) if hasattr(pt, 'menuLabels') else list(items)
                cur = str(val[0])
                # Map int menu index -> menu item token if needed
                if items and isinstance(val[0], int) and 0 <= val[0] < len(items):
                    cur = str(items[val[0]])
                specs.append({
                    'kind': 'menu',
                    'name': name,
                    'label': label,
                    'default': cur,
                    'menu_items': [str(x) for x in items],
                    'menu_labels': [str(x) for x in labels],
                })

    if hasattr(root_folder, 'parmTemplates'):
        _walk(root_folder.parmTemplates())
    return specs


def inspect_sbsar_parms(sbsar_path: str) -> dict:
    """Return ``{'parms': [...], 'planes': [...], 'error': ''}`` for *sbsar_path*."""
    import hou

    if not os.path.isfile(sbsar_path):
        raise FileNotFoundError(f'SBSAR file not found: {sbsar_path}')

    img_parent = hou.node('/img')
    if img_parent is None:
        img_parent = hou.node('/').createNode('img', 'img')

    temp_net = img_parent.createNode('img', f'sal_sbsar_insp_{os.getpid()}')
    try:
        sbs_node = temp_net.createNode('labs::sbs_archive', 'sbs_archive')
        if sbs_node.parm('name_image_plane_from_usage') is not None:
            sbs_node.parm('name_image_plane_from_usage').set(1)
        if sbs_node.parm('file') is not None:
            sbs_node.parm('file').set(os.path.abspath(sbsar_path).replace('\\', '/'))
        if sbs_node.parm('reload') is not None:
            sbs_node.parm('reload').pressButton()
        parms = _extract_parm_specs(sbs_node)
        return {'parms': parms, 'planes': [str(p) for p in (sbs_node.planes() or ())], 'error': ''}
    finally:
        try:
            temp_net.destroy()
        except Exception:
            pass


def _apply_parm_overrides(sbs_node, parm_overrides: dict | None) -> None:
    if not parm_overrides:
        return
    for name, value in parm_overrides.items():
        if isinstance(value, (list, tuple)):
            ptup = sbs_node.parmTuple(name)
            if ptup is not None:
                try:
                    ptup.set(tuple(float(v) for v in value))
                except Exception:
                    pass
        else:
            p = sbs_node.parm(name)
            if p is not None:
                try:
                    if isinstance(value, bool):
                        p.set(1 if value else 0)
                    else:
                        p.set(value)
                except Exception:
                    try:
                        p.set(int(value))
                    except Exception:
                        pass


def _configure_sbs_resolution(sbs_node, px: int, log2_val: int) -> None:
    if sbs_node.parm('size1') is not None:
        sbs_node.parm('size1').set(px)
    if sbs_node.parm('size2') is not None:
        sbs_node.parm('size2').set(px)
    for p_name in ('outputsize1', 'outputsize2', 'output_size1', 'output_size2'):
        p = sbs_node.parm(p_name)
        if p is not None:
            try:
                p.set(log2_val)
            except Exception:
                pass
    pt = sbs_node.parmTuple('outputsize')
    if pt is not None:
        try:
            if len(pt) == 2:
                pt.set((log2_val, log2_val))
            elif len(pt) == 1:
                pt[0].set(log2_val)
        except Exception:
            pass


def _select_planes_for_channels(planes: list[str], wanted_channels: set[str], *, fallback_all: bool = True) -> list[tuple[str, str]]:
    """Map COP planes -> ``(plane_name, channel_key)`` respecting *wanted_channels*."""
    exact_candidates: list[tuple[int, str, str]] = []
    for pl in planes:
        norm = re.sub(r'[^a-z0-9]', '', pl.lower())
        ch = _USAGE_EXACT.get(norm, '')
        if not ch:
            continue
        if wanted_channels and ch not in wanted_channels:
            continue
        exact_candidates.append((_USAGE_RANK.get(norm, 50), pl, ch))
    exact_candidates.sort(key=lambda t: t[0])

    selected_planes: list[tuple[str, str]] = []
    used_channels: set[str] = set()
    used_planes: set[str] = set()
    for _rank, pl, ch in exact_candidates:
        if ch in used_channels:
            continue
        used_channels.add(ch)
        used_planes.add(pl)
        selected_planes.append((pl, ch))

    for pl in planes:
        if pl in used_planes:
            continue
        ch = map_plane_to_channel(pl, allow_c_fallback=False)
        if not ch or ch in used_channels:
            continue
        if wanted_channels and ch not in wanted_channels:
            continue
        used_channels.add(ch)
        used_planes.add(pl)
        selected_planes.append((pl, ch))

    if not selected_planes and 'C' in planes:
        if not wanted_channels or 'basecolor' in wanted_channels:
            selected_planes.append(('C', 'basecolor'))

    if fallback_all and not selected_planes:
        for pl in planes:
            if pl in ('A', 'M', 'Pz'):
                continue
            san = re.sub(r'[^a-z0-9]+', '', pl.lower()) or 'map'
            selected_planes.append((pl, san))
    return selected_planes


def _render_cop_plane(temp_net, sbs_node, rop, pl: str, out_path: str) -> bool:
    rop.parm('coppath').set(sbs_node.path())
    rop.parm('scopeplanes').set(pl)
    rop.parm('color').set(pl)
    if rop.parm('alpha') is not None:
        rop.parm('alpha').set('')
    rop.parm('copoutput').set(out_path.replace('\\', '/'))
    rop.parm('execute').pressButton()
    if (not os.path.isfile(out_path) or os.path.getsize(out_path) == 0) and pl != 'C':
        ren = temp_net.createNode('rename', 'ren_plane')
        try:
            ren.setInput(0, sbs_node)
            if ren.parm('from') is not None:
                ren.parm('from').set(pl)
            if ren.parm('to') is not None:
                ren.parm('to').set('C')
            rop.parm('coppath').set(ren.path())
            rop.parm('scopeplanes').set('C')
            rop.parm('color').set('C')
            rop.parm('execute').pressButton()
        finally:
            try:
                ren.destroy()
            except Exception:
                pass
    return os.path.isfile(out_path) and os.path.getsize(out_path) > 0


def export_sbsar_to_textures(
    sbsar_path: str,
    staging_dir: str,
    preferred_res: str = '2K',
    preferred_maps=None,
    parm_overrides: dict | None = None,
    variant_suffix: str = '',
) -> list[str]:
    """Load *sbsar_path* via ``Cop2/labs::sbs_archive`` and render selected PBR planes."""
    import hou

    if not os.path.isfile(sbsar_path):
        raise FileNotFoundError(f'SBSAR file not found: {sbsar_path}')
    os.makedirs(staging_dir, exist_ok=True)

    res_key = str(preferred_res or '2K').strip().upper()
    px, log2_val = RES_TO_PIXELS.get(res_key, (2048, 11))
    wanted_channels = _normalize_preferred_maps(preferred_maps)

    img_parent = hou.node('/img')
    if img_parent is None:
        img_parent = hou.node('/').createNode('img', 'img')

    temp_net = img_parent.createNode('img', f'sal_sbsar_bake_{os.getpid()}')
    exported: list[str] = []
    try:
        sbs_node = temp_net.createNode('labs::sbs_archive', 'sbs_archive')
        if sbs_node.parm('name_image_plane_from_usage') is not None:
            sbs_node.parm('name_image_plane_from_usage').set(1)
        if sbs_node.parm('file') is not None:
            sbs_node.parm('file').set(os.path.abspath(sbsar_path).replace('\\', '/'))
        if sbs_node.parm('name_image_plane_from_usage') is not None:
            sbs_node.parm('name_image_plane_from_usage').set(1)
        if sbs_node.parm('reload') is not None:
            sbs_node.parm('reload').pressButton()

        _configure_sbs_resolution(sbs_node, px, log2_val)
        _configure_sbs_channel_toggles(sbs_node, wanted_channels)
        _apply_parm_overrides(sbs_node, parm_overrides)
        try:
            hou.hscript('copcache -c')
        except Exception:
            pass
        sbs_node.cook(force=True)
        planes = [str(p) for p in (sbs_node.planes() or ())]
        selected_planes = _select_planes_for_channels(planes, wanted_channels, fallback_all=True)

        if not selected_planes:
            node_errs = '; '.join(sbs_node.errors() or ())
            extra = f' | node errors: {node_errs}' if node_errs else ''
            raise RuntimeError(
                f'No planes matched selected Maps in {os.path.basename(sbsar_path)} '
                f'(available planes: {", ".join(planes) or "none"}{extra})'
            )

        rop = temp_net.createNode('rop_comp', 'export_maps')
        rop.parm('trange').set(0)
        rop.parm('coppath').set(sbs_node.path())
        if rop.parm('tres') is not None:
            try:
                rop.parm('tres').set('specify')
            except Exception:
                pass
        if rop.parm('res1') is not None:
            rop.parm('res1').set(px)
        if rop.parm('res2') is not None:
            rop.parm('res2').set(px)
        if rop.parm('mkpath') is not None:
            rop.parm('mkpath').set(1)

        base_stem = _safe_stem(sbsar_path)
        var_clean = re.sub(r'[^A-Za-z0-9]+', '-', str(variant_suffix or '').strip()).strip('-')
        var_tag = f'__var_{var_clean}' if var_clean else ''
        for pl, ch in selected_planes:
            out_name = f'{base_stem}_{ch}_{res_key.lower()}{var_tag}.png'
            out_path = os.path.join(staging_dir, out_name)
            if _render_cop_plane(temp_net, sbs_node, rop, pl, out_path):
                exported.append(out_path)
    finally:
        try:
            temp_net.destroy()
        except Exception:
            pass

    return exported


_PREVIEW_SERVER_PREFIX = 'SAL_SBSAR_RESP:'


def run_preview_server() -> int:
    """Persistent stdin/stdout JSON-line server keeping a single COP node warm for fast SBSAR previews."""
    import math
    import time
    import hou

    img_parent = hou.node('/img')
    if img_parent is None:
        img_parent = hou.node('/').createNode('img', 'img')
    temp_net = img_parent.createNode('img', f'sal_sbsar_prev_{os.getpid()}')
    sbs_node = None
    rop = temp_net.createNode('rop_comp', 'preview_rop')
    rop.parm('trange').set(0)
    if rop.parm('tres') is not None:
        try:
            rop.parm('tres').set('specify')
        except Exception:
            pass
    if rop.parm('mkpath') is not None:
        rop.parm('mkpath').set(1)

    loaded_path = ''
    base_defaults: dict = {}
    cached_specs: list[dict] = []

    def _reply(obj: dict):
        sys.stdout.write(_PREVIEW_SERVER_PREFIX + json.dumps(obj) + '\n')
        sys.stdout.flush()

    def _ensure_loaded(sbsar_path: str):
        nonlocal sbs_node, loaded_path, base_defaults, cached_specs
        norm = os.path.normcase(os.path.abspath(sbsar_path))
        if sbs_node is not None and norm == loaded_path:
            return
        if sbs_node is not None:
            try:
                sbs_node.destroy()
            except Exception:
                pass
            sbs_node = None
        sbs_node = temp_net.createNode('labs::sbs_archive', 'sbs_archive')
        if sbs_node.parm('name_image_plane_from_usage') is not None:
            sbs_node.parm('name_image_plane_from_usage').set(1)
        if sbs_node.parm('file') is not None:
            sbs_node.parm('file').set(os.path.abspath(sbsar_path).replace('\\', '/'))
        if sbs_node.parm('reload') is not None:
            sbs_node.parm('reload').pressButton()
        cached_specs = _extract_parm_specs(sbs_node)
        base_defaults = {
            s['name']: s['default']
            for s in cached_specs
            if s.get('kind') != 'folder' and 'name' in s and 'default' in s
        }
        loaded_path = norm

    try:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except Exception as exc:
                _reply({'ok': False, 'error': f'Invalid JSON: {exc}'})
                continue

            req_id = req.get('id')
            cmd = req.get('cmd', '')
            if cmd == 'quit':
                _reply({'id': req_id, 'ok': True})
                break

            try:
                sbsar_path = str(req.get('sbsar_path') or '').strip()
                if not sbsar_path or not os.path.isfile(sbsar_path):
                    raise FileNotFoundError(f'SBSAR file not found: {sbsar_path}')
                _ensure_loaded(sbsar_path)

                if cmd == 'load':
                    planes = [str(p) for p in (sbs_node.planes() or ())]
                    toggle_hints = [
                        t[4:] for t in sorted(_channel_folder_toggle_names(sbs_node))
                        if t.startswith('sbs_') and len(t) > 4
                    ]
                    selected = _select_planes_for_channels(planes + toggle_hints, set(), fallback_all=True)
                    _reply({
                        'id': req_id,
                        'ok': True,
                        'parms': cached_specs,
                        'channels': [ch for _pl, ch in selected],
                        'planes': planes,
                    })
                elif cmd == 'preview':
                    t0 = time.perf_counter()
                    px = int(req.get('res_px') or 512)
                    px = max(128, min(1024, px))
                    log2_val = max(7, min(10, int(round(math.log2(px)))))
                    out_dir = str(req.get('out_dir') or '').strip()
                    os.makedirs(out_dir, exist_ok=True)
                    wanted = _normalize_preferred_maps(req.get('channels'))
                    overrides = dict(base_defaults)
                    overrides.update(req.get('parm_overrides') or {})
                    _configure_sbs_resolution(sbs_node, px, log2_val)
                    _configure_sbs_channel_toggles(sbs_node, wanted)
                    _apply_parm_overrides(sbs_node, overrides)
                    try:
                        hou.hscript('copcache -c')
                    except Exception:
                        pass
                    sbs_node.cook(force=True)
                    planes = [str(p) for p in (sbs_node.planes() or ())]
                    selected = _select_planes_for_channels(planes, wanted, fallback_all=True)
                    if rop.parm('res1') is not None:
                        rop.parm('res1').set(px)
                    if rop.parm('res2') is not None:
                        rop.parm('res2').set(px)
                    files = {}
                    for pl, ch in selected:
                        out_path = os.path.join(out_dir, f'{ch}.png')
                        if _render_cop_plane(temp_net, sbs_node, rop, pl, out_path):
                            files[ch] = out_path
                    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                    _reply({'id': req_id, 'ok': True, 'files': files, 'elapsed_ms': elapsed_ms})
                else:
                    _reply({'id': req_id, 'ok': False, 'error': f'Unknown cmd: {cmd}'})
            except Exception as exc:
                _reply({'id': req_id, 'ok': False, 'error': str(exc)})
    finally:
        try:
            temp_net.destroy()
        except Exception:
            pass
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args == ['--preview-server']:
        return run_preview_server()
    if not args:
        print('Usage: hython_sbsar_export.py <manifest.json>', file=sys.stderr)
        return 2
    manifest_path = args[0]
    with open(manifest_path, 'r', encoding='utf-8') as f:
        job = json.load(f)

    result_path = job['result_path']
    try:
        if job.get('action') == 'inspect':
            info = inspect_sbsar_parms(job['sbsar_path'])
            payload = {'ok': True, 'parms': info.get('parms', []), 'planes': info.get('planes', []), 'error': ''}
        else:
            files = export_sbsar_to_textures(
                sbsar_path=job['sbsar_path'],
                staging_dir=job['staging_dir'],
                preferred_res=job.get('preferred_res', '2K'),
                preferred_maps=job.get('preferred_maps'),
                parm_overrides=job.get('parm_overrides'),
                variant_suffix=job.get('variant_suffix', ''),
            )
            payload = {'ok': True, 'files': files, 'error': ''}
    except Exception as exc:
        payload = {'ok': False, 'files': [], 'parms': [], 'error': str(exc)}

    with open(result_path, 'w', encoding='utf-8') as f:
        json.dump(payload, f)
    return 0 if payload['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())

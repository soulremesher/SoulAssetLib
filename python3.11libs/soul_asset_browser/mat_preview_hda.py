"""
mat_preview_hda.py — render material previews in the current Houdini session.
"""
import os
import stat

import hou

from .mat_preview import _cache_path, _write_meta


def _is_valid_texture_file(path: str, min_bytes: int = 128) -> bool:
    if not path:
        return False
    try:
        st = os.stat(path)
        return stat.S_ISREG(st.st_mode) and st.st_size > min_bytes
    except OSError:
        return False


def render_material_preview(
    renderer,
    cache_root,
    cache_key,
    textures=None,
    params=None,
    node_tree_file=None,
    use_hdri=False,
    hdri_path='',
    simple_sphere=False,
    material_name='',
):
    """Render a single material preview via texture_preview without creating any HDAs in /obj."""
    renderer = renderer.lower()
    jpg = _cache_path(renderer, cache_key, cache_root)

    # Clean up any leftover preview nodes in /obj
    with hou.undos.disabler():
        try:
            obj = hou.node('/obj')
            if obj:
                for child in list(obj.children()):
                    c_name = child.name().lower()
                    c_type = child.type().name().lower()
                    if any(p in c_type or p in c_name for p in ('karma_preview', 'mat_preview')):
                        if 'soul_' in c_type or 'soul_' in c_name:
                            child.destroy()
        except Exception:
            pass

    # Method 1: Check for real textures (not 1x1 dummy files)
    textures = dict(textures or {})
    if not textures and node_tree_file and os.path.isfile(node_tree_file) and node_tree_file.lower().endswith('.json'):
        try:
            import json
            with open(node_tree_file, 'r', encoding='utf-8') as f:
                nt_data = json.load(f)
            def _expand_cand(p):
                cand = os.path.expandvars(p)
                if '$' in cand:
                    try:
                        cand = hou.text.expandString(cand)
                    except Exception:
                        pass
                return cand

            def _scan_tex(obj):
                if isinstance(obj, str):
                    low = obj.lower()
                    if any(low.endswith(ext) for ext in ('.png', '.jpg', '.jpeg', '.exr', '.tif', '.tiff', '.tx', '.hdr')):
                        cand = _expand_cand(obj)
                        if _is_valid_texture_file(cand):
                            return cand
                elif isinstance(obj, dict):
                    for k, v in obj.items():
                        hit = _scan_tex(v)
                        if hit:
                            return hit
                elif isinstance(obj, list):
                    for v in obj:
                        hit = _scan_tex(v)
                        if hit:
                            return hit
                return ''
            found_tex = _scan_tex(nt_data)
            if found_tex:
                textures['basecolor'] = found_tex
        except Exception:
            pass

    src = None
    if textures:
        for key in ('basecolor', 'albedo', 'diffuse', 'preview', 'color', 'BaseColor', 'Albedo', 'Diffuse'):
            cand = textures.get(key)
            if _is_valid_texture_file(cand):
                src = cand
                break
        if not src:
            for f in textures.values():
                if f and os.path.splitext(f)[1].lower() in ('.png', '.jpg', '.jpeg', '.exr', '.tif'):
                    if _is_valid_texture_file(f):
                        src = f
                        break

    from . import mat_preview
    from .hdri_preview import _tmp_path, _remove_quiet
    tmp = _tmp_path(jpg)

    if src:
        try:
            if mat_preview.render_textured_shaderball(tmp, name=material_name or cache_key, texture_path=src, size=512):
                os.makedirs(os.path.dirname(jpg), exist_ok=True)
                os.replace(tmp, jpg)
                _write_meta(jpg, textures or {})
                return jpg
        except Exception:
            _remove_quiet(tmp)
        from . import texture_preview
        try:
            if texture_preview._render_one(src, jpg):
                _write_meta(jpg, textures or {})
                return jpg
        except Exception:
            pass

    # Method 2: Generate procedural shaded 512x512 material shaderball thumbnail atomically
    mat_preview.create_shaderball_preview(material_name or cache_key, category='material', out_path=tmp, size=512)
    if os.path.isfile(tmp):
        try:
            os.makedirs(os.path.dirname(jpg), exist_ok=True)
            os.replace(tmp, jpg)
        except OSError:
            _remove_quiet(tmp)
    if os.path.isfile(jpg):
        _write_meta(jpg, textures or {})
        return jpg

    return None

"""
mat_preview.py — cache path/meta helpers for material preview JPEGs.

Cache layout:
    <cache_root>/mat_previews/vN/<renderer>/<cache_key>.jpg
    <cache_root>/mat_previews/vN/<renderer>/<cache_key>.jpg.meta
"""
import hashlib
import json
import os
import re

from .hdri_preview import (
    _CACHE_KEY_VERSION,
    _identity_digest,
    _portable_path,
    _relative_source_path,
    cache_path_for as _shared_cache_path_for,
)


def cache_path_for(source_path: str, cache_root: str,
                   library_name: str = '', library_root: str = '',
                   source_id: str = '') -> str:
    return _shared_cache_path_for(source_path, cache_root, library_name,
                                  library_root, subdir='mat_previews',
                                  source_id=source_id)


def _sanitize(s: str) -> str:
    return re.sub(r'[^A-Za-z0-9_.\-]', '_', s)


def _cache_path(renderer: str, cache_key: str, cache_root: str) -> str:
    return os.path.join(
        cache_root, 'mat_previews', 'v{}'.format(_CACHE_KEY_VERSION),
        _sanitize(renderer), _sanitize(cache_key) + '.jpg'
    )


def _identity_value(value, library_root):
    if isinstance(value, dict):
        return {str(key): _identity_value(item, library_root)
                for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_identity_value(item, library_root) for item in value]
    if isinstance(value, str):
        rel = (_relative_source_path(value, library_root)
               if library_root and os.path.isabs(value) else '')
        return 'library\0{}'.format(rel) if rel else _portable_path(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return repr(value)


def cache_key_for_entry(entry) -> str:
    library = getattr(entry, 'library', None)
    library_name = getattr(library, 'name', '') or ''
    library_root = getattr(library, 'root', '') or ''
    folder_path = getattr(entry, 'folder_path', '') or ''
    rel_folder = _relative_source_path(folder_path, library_root)
    if library_name and rel_folder:
        location = 'library\0{}\0{}'.format(library_name, rel_folder)
    else:
        folder = os.path.normpath(os.path.abspath(folder_path)) if folder_path else ''
        location = 'loose\0{}'.format(_portable_path(folder))
    exact_name = getattr(entry, 'name', '') or ''
    name = exact_name or 'material'
    asset_type = getattr(entry, 'asset_type', '') or ''
    fallback = ''
    if not exact_name:
        fallback = json.dumps(
            _identity_value(getattr(entry, 'metadata', {}) or {}, library_root),
            sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    identity = '{}\0{}\0{}\0{}'.format(
        location, exact_name, asset_type, fallback)
    return '{}--{}'.format(_sanitize(name) or 'material', _identity_digest(identity))


def _meta_path(jpg: str) -> str:
    return jpg + '.meta'


def _fail_path(jpg: str) -> str:
    return jpg + '.fail'


def _texture_hash(textures: dict) -> str:
    """Deterministic hash of all texture file mtimes."""
    h = hashlib.md5()
    for key in sorted(textures.keys()):
        path = textures[key]
        try:
            mtime = int(os.path.getmtime(path))
        except Exception:
            mtime = 0
        h.update(('%s:%s:%d' % (key, path, mtime)).encode())
    return h.hexdigest()


def _write_meta(jpg: str, textures: dict):
    try:
        with open(_meta_path(jpg), 'w', encoding='utf-8') as f:
            json.dump({'tex_hash': _texture_hash(textures)}, f)
    except Exception:
        pass


import math
import struct
import zlib


def _color_for_name(name: str, category: str = '') -> tuple:
    n = (name + ' ' + category).lower()
    if any(k in n for k in ('gold', 'brass', 'bronze')): return (215, 175, 65)
    if any(k in n for k in ('copper', 'rust')): return (195, 110, 75)
    if any(k in n for k in ('wood', 'bark', 'pine', 'oak', 'timber', 'plank')): return (155, 115, 75)
    if any(k in n for k in ('moss', 'grass', 'plant', 'leaf', 'foliage', 'green')): return (95, 145, 75)
    if any(k in n for k in ('water', 'ice', 'glass', 'cyan', 'crystal')): return (110, 185, 215)
    if any(k in n for k in ('stone', 'rock', 'cliff', 'boulder', 'pebble')): return (135, 140, 148)
    if any(k in n for k in ('concrete', 'pavement', 'asphalt', 'cement')): return (145, 145, 145)
    if any(k in n for k in ('brick', 'clay', 'terracotta', 'red')): return (175, 85, 65)
    if any(k in n for k in ('metal', 'steel', 'iron', 'chrome', 'silver')): return (175, 180, 190)
    if any(k in n for k in ('fabric', 'cloth', 'leather', 'denim')): return (120, 95, 80)
    return (138, 142, 150)


def _load_texture_linear_rgb(texture_path: str, max_dim: int = 512):
    """Load an image or EXR as a float32 (H, W, 3) numpy array in linear [0..1] space."""
    if not texture_path or not os.path.isfile(texture_path):
        return None
    try:
        import numpy as np
    except ImportError:
        return None

    ext = os.path.splitext(texture_path)[1].lower()
    if ext not in ('.exr', '.hdr', '.hdri', '.tx'):
        try:
            try:
                from PySide6.QtCore import Qt, QSize
                from PySide6.QtGui import QImage, QImageReader, QPainter, QColor
                _KEEP_AR = Qt.AspectRatioMode.KeepAspectRatio
                _SMOOTH = Qt.TransformationMode.SmoothTransformation
                _FMT_RGB = QImage.Format.Format_RGB888
            except ImportError:
                from PySide2.QtCore import Qt, QSize
                from PySide2.QtGui import QImage, QImageReader, QPainter, QColor
                _KEEP_AR = Qt.KeepAspectRatio
                _SMOOTH = Qt.SmoothTransformation
                _FMT_RGB = QImage.Format.Format_RGB888

            reader = QImageReader(texture_path)
            orig = reader.size()
            if orig.isValid() and (orig.width() > max_dim or orig.height() > max_dim):
                reader.setScaledSize(orig.scaled(max_dim, max_dim, _KEEP_AR))
            img = reader.read()
            if not img.isNull() and img.width() > 2 and img.height() > 2:
                if img.width() > max_dim or img.height() > max_dim:
                    img = img.scaled(max_dim, max_dim, _KEEP_AR, _SMOOTH)
                if img.hasAlphaChannel():
                    comp = QImage(img.size(), _FMT_RGB)
                    comp.fill(QColor(30, 30, 30))
                    p = QPainter(comp)
                    p.drawImage(0, 0, img)
                    p.end()
                    img = comp
                else:
                    img = img.convertToFormat(_FMT_RGB)
                w, h = img.width(), img.height()
                bpl = img.bytesPerLine()
                buf = bytes(img.constBits()) if hasattr(img, 'constBits') else bytes(img.bits())
                arr = np.frombuffer(buf, dtype=np.uint8).reshape((h, bpl))[:, : w * 3].reshape((h, w, 3))
                return (arr.astype(np.float32) / 255.0) ** 2.2
        except Exception:
            pass

    try:
        import OpenImageIO as oiio
        buf = oiio.ImageBuf(texture_path)
        spec = buf.spec()
        if not buf.has_error and spec.width >= 1 and spec.height >= 1 and spec.nchannels >= 1:
            tw = min(max_dim, spec.full_width or spec.width)
            th = max(1, round(tw * (spec.full_height or spec.height) / (spec.full_width or spec.width)))
            n_ch = 4 if spec.nchannels >= 4 else min(3, spec.nchannels)
            if (spec.width > tw * 2 or spec.height > th * 2) and hasattr(oiio.ImageBufAlgo, 'resample'):
                buf = oiio.ImageBufAlgo.resample(buf, interpolate=True, roi=oiio.ROI(0, tw * 2, 0, th * 2, 0, 1, 0, n_ch), nthreads=0)
            if buf.spec().width != tw or buf.spec().height != th:
                buf = oiio.ImageBufAlgo.resize(buf, roi=oiio.ROI(0, tw, 0, th, 0, 1, 0, n_ch), nthreads=0)
            if n_ch == 4 and buf.spec().nchannels >= 4:
                fg = oiio.ImageBufAlgo.premult(buf, nthreads=0)
                bg = oiio.ImageBuf(oiio.ImageSpec(buf.spec().width, buf.spec().height, 4, oiio.FLOAT))
                oiio.ImageBufAlgo.fill(bg, (0.015, 0.015, 0.015, 1.0))
                comp = oiio.ImageBufAlgo.over(fg, bg, nthreads=0)
                if not comp.has_error:
                    buf = oiio.ImageBufAlgo.channels(comp, (0, 1, 2), nthreads=0)
                else:
                    comp.geterror()
                    buf = oiio.ImageBufAlgo.channels(buf, (0, 1, 2), nthreads=0)
            elif buf.spec().nchannels == 1:
                buf = oiio.ImageBufAlgo.channels(buf, (0, 0, 0), nthreads=0)
            elif buf.spec().nchannels == 2:
                buf = oiio.ImageBufAlgo.channels(buf, (0, 1, 1), nthreads=0)
            pix = buf.get_pixels(oiio.FLOAT)
            arr = np.clip(np.asarray(pix, dtype=np.float32)[..., :3], 0.0, 1.0)
            if ext not in ('.exr', '.hdr', '.hdri', '.tx'):
                arr = arr ** 2.2
            return arr
        else:
            buf.geterror()
    except Exception:
        pass
    return None


def _render_sphere_rgb(name: str, category: str = 'material', texture_path: str = '', size: int = 512):
    """Vectorized 3-point studio-lit 3D material sphere returning uint8 (H, W, 3) sRGB array."""
    import numpy as np

    H = W = size
    cx, cy = W * 0.5, H * 0.47
    R = size * 0.35
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)

    # Smooth vertical-radial studio background + soft ground shadow
    vignette = np.clip(1.0 - (((xx - cx) / (W * 0.72)) ** 2 + ((yy - H * 0.42) / (H * 0.72)) ** 2) * 0.45, 0.0, 1.0)
    bg_v = (0.045 + 0.095 * (1.0 - yy / max(1.0, H - 1)) * 0.6 + 0.045 * vignette)[..., None]
    sdx = (xx - cx) / (R * 1.12)
    sdy = (yy - (cy + R * 0.96)) / (R * 0.28)
    sd2 = sdx * sdx + sdy * sdy
    shadow = np.where((sd2 < 1.0) & (yy >= cy), np.maximum(0.0, 1.0 - sd2) ** 1.6 * 0.78, 0.0)[..., None]
    bg_rgb = bg_v * np.array([[[0.92, 0.96, 1.04]]], dtype=np.float32) * (1.0 - shadow)

    dx = (xx - cx) / R
    dy = -(yy - cy) / R  # +Y is up
    d2 = dx * dx + dy * dy
    outer_r2 = (1.0 + 1.5 / R) ** 2
    inside = d2 <= outer_r2
    if not inside.any():
        return (np.clip(bg_rgb ** (1.0 / 2.2), 0.0, 1.0) * 255.0).astype(np.uint8)

    d2_clamped = np.minimum(d2, 0.9999)
    nx = dx[inside]
    ny = dy[inside]
    nz = np.sqrt(1.0 - d2_clamped[inside])
    alpha = np.clip((1.0 - np.sqrt(d2[inside])) * (R * 0.75) + 0.5, 0.0, 1.0)[..., None]

    # Sample texture or derive procedural PBR-ish base color
    tex_arr = _load_texture_linear_rgb(texture_path, max_dim=size) if texture_path else None
    if tex_arr is not None:
        th, tw = tex_arr.shape[:2]
        u = (0.5 + np.arctan2(nx, nz) / (1.35 * np.pi)) % 1.0
        v = np.clip(0.5 - np.arcsin(np.clip(ny, -1.0, 1.0)) / (1.05 * np.pi), 0.0, 1.0)
        fx = u * max(1, tw - 1)
        fy = v * max(1, th - 1)
        ix0 = np.floor(fx).astype(np.int32)
        iy0 = np.floor(fy).astype(np.int32)
        ix1 = np.minimum(ix0 + 1, tw - 1)
        iy1 = np.minimum(iy0 + 1, th - 1)
        wx = (fx - ix0)[..., None]
        wy = (fy - iy0)[..., None]
        albedo = (
            tex_arr[iy0, ix0] * ((1.0 - wx) * (1.0 - wy))
            + tex_arr[iy0, ix1] * (wx * (1.0 - wy))
            + tex_arr[iy1, ix0] * ((1.0 - wx) * wy)
            + tex_arr[iy1, ix1] * (wx * wy)
        )
    else:
        base_srgb = np.array(_color_for_name(name, category), dtype=np.float32) / 255.0
        base_lin = base_srgb ** 2.2
        var = 1.0 + 0.03 * np.sin(nx * 14.0) * np.cos(ny * 14.0)
        albedo = base_lin[None, :] * var[..., None]

    # 3-point VFX lookdev studio lighting
    def _norm3(v):
        v = np.array(v, dtype=np.float32)
        return v / np.linalg.norm(v)

    key_d = _norm3((-0.48, 0.58, 0.66))
    fill_d = _norm3((0.64, 0.30, 0.70))
    view_d = _norm3((0.0, 0.0, 1.0))
    half_k = _norm3(key_d + view_d)

    ndotl_k = np.maximum(0.0, nx * key_d[0] + ny * key_d[1] + nz * key_d[2])[..., None]
    ndotl_f = np.maximum(0.0, nx * fill_d[0] + ny * fill_d[1] + nz * fill_d[2])[..., None]
    ndoth_k = np.maximum(0.0, nx * half_k[0] + ny * half_k[1] + nz * half_k[2])[..., None]

    hemi = (0.06 + 0.07 * (ny * 0.5 + 0.5))[..., None]
    spec = (0.36 * (ndoth_k ** 36.0) + 0.32 * (ndoth_k ** 180.0))
    rim = (((1.0 - np.clip(nz, 0.0, 1.0)) ** 3.2) * (0.35 + 0.65 * np.maximum(0.0, 0.4 + ny)))[..., None]

    lit_lin = (
        albedo * (hemi + ndotl_k * np.array([[1.22, 1.15, 1.06]], dtype=np.float32)
                  + ndotl_f * np.array([[0.22, 0.28, 0.38]], dtype=np.float32))
        + spec * np.array([[1.05, 1.02, 0.98]], dtype=np.float32)
        + rim * np.array([[0.28, 0.34, 0.44]], dtype=np.float32)
    )

    out_lin = bg_rgb.copy()
    out_lin[inside] = out_lin[inside] * (1.0 - alpha) + lit_lin * alpha
    # Gentle filmic highlight rolloff before sRGB encode
    out_lin = out_lin / (1.0 + out_lin * 0.14) * 1.12
    out_srgb = np.clip(out_lin, 0.0, 1.0) ** (1.0 / 2.2)
    return (out_srgb * 255.0).astype(np.uint8)


def _numpy_rgb_to_png_bytes(arr) -> bytes:
    H, W = arr.shape[:2]
    row_bytes = arr.tobytes()
    stride = W * 3
    raw = bytearray()
    for y in range(H):
        raw.append(0)
        start = y * stride
        raw.extend(row_bytes[start:start + stride])

    def _chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)

    return (b'\x89PNG\r\n\x1a\n'
            + _chunk(b'IHDR', struct.pack('>IIBBBBB', W, H, 8, 2, 0, 0, 0))
            + _chunk(b'IDAT', zlib.compress(bytes(raw), 6))
            + _chunk(b'IEND', b''))


def _numpy_rgb_to_qimage_save(arr, out_path: str) -> bool:
    try:
        try:
            from PySide6.QtGui import QImage
            _FMT = QImage.Format.Format_RGB888
        except ImportError:
            from PySide2.QtGui import QImage
            _FMT = QImage.Format.Format_RGB888
        H, W = arr.shape[:2]
        img = QImage(arr.data, W, H, W * 3, _FMT).copy()
        return _save_qimage_atomic(img, out_path)
    except Exception:
        return False


def create_shaderball_png(name: str, category: str = 'material', size: int = 256) -> bytes:
    """Generate a studio-lit 3D material sphere thumbnail PNG."""
    try:
        arr = _render_sphere_rgb(name, category=category, size=size)
        return _numpy_rgb_to_png_bytes(arr)
    except Exception:
        W = H = size
        cx, cy = W / 2, H * 0.46
        R = size * 0.33
        base_rgb = _color_for_name(name, category)
        raw = bytearray()
        for y in range(H):
            raw.append(0)
            for x in range(W):
                dx, dy = x - cx, y - cy
                d2 = dx*dx + dy*dy
                if d2 <= R*R:
                    dz = math.sqrt(R*R - d2)
                    nx, ny, nz = dx/R, dy/R, dz/R
                    diff = max(0.0, nx*-0.5 + ny*-0.6 + nz*0.625)
                    spec = max(0.0, nz) ** 24
                    r = int(min(255, max(0, base_rgb[0] * (0.2 + diff * 0.75) + 255 * spec)))
                    g = int(min(255, max(0, base_rgb[1] * (0.2 + diff * 0.75) + 255 * spec)))
                    b = int(min(255, max(0, base_rgb[2] * (0.2 + diff * 0.75) + 255 * spec)))
                    raw.extend((r, g, b))
                else:
                    bg = max(16, 38 - int(y * 12 / H))
                    raw.extend((bg, bg + 2, bg + 5))

        def _chunk(tag, data):
            return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)

        return (b'\x89PNG\r\n\x1a\n'
                + _chunk(b'IHDR', struct.pack('>IIBBBBB', W, H, 8, 2, 0, 0, 0))
                + _chunk(b'IDAT', zlib.compress(bytes(raw), 6))
                + _chunk(b'IEND', b''))


def render_textured_shaderball(out_path: str, name: str = '', texture_path: str = '',
                               size: int = 512, category: str = 'material') -> bool:
    """Render a 512x512 3D material preview sphere mapped with *texture_path*."""
    if not out_path:
        return False
    try:
        arr = _render_sphere_rgb(name, category=category, texture_path=texture_path, size=size)
        return _numpy_rgb_to_qimage_save(arr, out_path)
    except Exception:
        return False


def create_shaderball_preview(name: str, category: str = 'material', out_path: str = None, size: int = 512) -> bytes:
    """Create a shaded material sphere preview. Saves atomically as JPEG/PNG if out_path is provided."""
    if out_path:
        try:
            arr = _render_sphere_rgb(name, category=category, size=size)
            if _numpy_rgb_to_qimage_save(arr, out_path):
                return _numpy_rgb_to_png_bytes(arr) if size <= 256 else b''
        except Exception:
            pass
    png_bytes = create_shaderball_png(name, category, size=size)
    if out_path:
        import threading
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        converted = False
        tmp = '%s.%d-%d.tmp%s' % (out_path, os.getpid(), threading.get_ident(), os.path.splitext(out_path)[1] or '.jpg')
        if out_path.lower().endswith(('.jpg', '.jpeg')):
            try:
                try:
                    from PySide6.QtGui import QImage
                except ImportError:
                    from PySide2.QtGui import QImage
                img = QImage()
                if img.loadFromData(png_bytes):
                    converted = img.save(tmp, 'JPEG', 92)
            except Exception:
                pass
        if not converted:
            with open(tmp, 'wb') as f:
                f.write(png_bytes)
        os.replace(tmp, out_path)
    return png_bytes


def create_texture_png(tex_type: str, name: str = '', category: str = '', size: int = 64) -> bytes:
    """Generate valid texture PNG bytes for Albedo, Normal, Roughness, AO, Displacement, etc."""
    W = H = size
    t = tex_type.lower()
    if any(k in t for k in ('albedo', 'diffuse', 'basecolor', 'color')):
        rgb = _color_for_name(name, category)
    elif 'normal' in t:
        rgb = (128, 128, 255)
    elif 'rough' in t:
        rgb = (120, 120, 120)
    elif 'ao' in t or 'occlusion' in t:
        rgb = (235, 235, 235)
    elif 'disp' in t or 'height' in t:
        rgb = (128, 128, 128)
    elif 'metal' in t:
        rgb = (220, 220, 220) if any(k in (name + ' ' + category).lower() for k in ('metal', 'gold', 'copper', 'steel', 'silver', 'brass')) else (0, 0, 0)
    elif 'opacity' in t or 'alpha' in t:
        rgb = (255, 255, 255)
    else:
        rgb = (128, 128, 128)

    row = b'\x00' + bytes(rgb) * W
    raw = row * H

    def _chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)

    return (b'\x89PNG\r\n\x1a\n'
            + _chunk(b'IHDR', struct.pack('>IIBBBBB', W, H, 8, 2, 0, 0, 0))
            + _chunk(b'IDAT', zlib.compress(bytes(raw), 6))
            + _chunk(b'IEND', b''))


def _drop_fail(jpg: str):
    try:
        os.makedirs(os.path.dirname(jpg), exist_ok=True)
        with open(_fail_path(jpg), 'w') as f:
            f.write('')
    except Exception:
        pass


def _save_qimage_atomic(img, out_path: str) -> bool:
    import threading
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    tmp = '%s.%d-%d.tmp%s' % (
        out_path, os.getpid(), threading.get_ident(),
        '.jpg' if out_path.lower().endswith(('.jpg', '.jpeg')) else '.png',
    )
    fmt = 'JPEG' if out_path.lower().endswith(('.jpg', '.jpeg')) else 'PNG'
    if not img.save(tmp, fmt, 92):
        try:
            if os.path.isfile(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return False
    os.replace(tmp, out_path)
    return os.path.isfile(out_path)


def create_procedural_asset_preview(
    name: str,
    asset_kind: str = 'model',
    subtitle: str = '',
    out_path: str = None,
    size: int = 512,
) -> bytes:
    """Create a refined dark-studio icon card for non-geometric presets / HDAs."""
    badge = (subtitle or asset_kind or 'ASSET').upper()[:12]
    accent_map = {
        'VDB': (115, 180, 230),
        'BLEND': (232, 130, 56),
        'USD': (115, 195, 145),
        'USDA': (115, 195, 145),
        'USDC': (115, 195, 145),
        'USDZ': (115, 195, 145),
        'FBX': (130, 165, 220),
        'OBJ': (165, 155, 215),
        'ABC': (205, 155, 110),
        'HDA': (234, 156, 56),
        'NODE': (145, 185, 205),
        'NODE_TREE': (145, 185, 205),
        'PRESET': (180, 150, 215),
    }
    accent = accent_map.get(badge, _color_for_name(name, asset_kind))

    try:
        try:
            from PySide6.QtCore import Qt, QRectF, QPointF
            from PySide6.QtGui import (
                QImage, QPainter, QColor, QBrush, QPen, QLinearGradient,
                QRadialGradient, QPolygonF, QFont,
            )
            _PYSIDE6 = True
        except ImportError:
            from PySide2.QtCore import Qt, QRectF, QPointF
            from PySide2.QtGui import (
                QImage, QPainter, QColor, QBrush, QPen, QLinearGradient,
                QRadialGradient, QPolygonF, QFont,
            )
            _PYSIDE6 = False

        _FMT = QImage.Format.Format_RGB32 if _PYSIDE6 else QImage.Format.Format_RGB32
        _AA = QPainter.RenderHint.Antialiasing if _PYSIDE6 else QPainter.Antialiasing
        _NO_PEN = Qt.PenStyle.NoPen if _PYSIDE6 else Qt.NoPen
        _ALIGN_C = Qt.AlignmentFlag.AlignCenter if _PYSIDE6 else Qt.AlignCenter

        img = QImage(size, size, _FMT)
        p = QPainter(img)
        p.setRenderHint(_AA, True)

        bg_grad = QRadialGradient(size * 0.5, size * 0.44, size * 0.72)
        bg_grad.setColorAt(0.0, QColor(42, 46, 54))
        bg_grad.setColorAt(1.0, QColor(20, 22, 26))
        p.fillRect(0, 0, size, size, bg_grad)

        p.setPen(QPen(QColor(255, 255, 255, 10), 1))
        step = max(24, size // 8)
        for g in range(step, size, step):
            p.drawLine(g, 0, g, size)
            p.drawLine(0, g, size, g)

        cx, cy = size * 0.5, size * 0.48
        r = size * 0.25
        glow = QRadialGradient(cx, cy, r * 1.7)
        glow.setColorAt(0.0, QColor(accent[0], accent[1], accent[2], 62))
        glow.setColorAt(1.0, QColor(accent[0], accent[1], accent[2], 0))
        p.setPen(_NO_PEN)
        p.setBrush(QBrush(glow))
        p.drawEllipse(QPointF(cx, cy), r * 1.7, r * 1.7)

        if badge == 'VDB':
            p.setBrush(QBrush(QColor(accent[0], accent[1], accent[2], 185)))
            p.setPen(QPen(QColor(235, 246, 255, 150), max(1.2, size * 0.005)))
            for dx, dy, cr in ((-0.44, 0.14, 0.52), (0.38, 0.16, 0.48), (0.0, -0.18, 0.65), (-0.14, 0.22, 0.55)):
                p.drawEllipse(QPointF(cx + dx * r, cy + dy * r), r * cr, r * cr)
        elif asset_kind in ('node_tree', 'hda', 'preset') or badge in ('NODE', 'NODE_TREE', 'HDA', 'PRESET'):
            nw, nh = r * 0.92, r * 0.44
            n1 = QRectF(cx - nw * 1.06, cy - nh * 1.45, nw, nh)
            n2 = QRectF(cx + nw * 0.16, cy - nh * 1.45, nw, nh)
            n3 = QRectF(cx - nw * 0.45, cy + nh * 0.55, nw, nh)
            p.setPen(QPen(QColor(accent[0], accent[1], accent[2], 210), max(2.0, size * 0.008)))
            p.drawLine(QPointF(n1.center().x(), n1.bottom()), QPointF(n3.center().x() - nw * 0.18, n3.top()))
            p.drawLine(QPointF(n2.center().x(), n2.bottom()), QPointF(n3.center().x() + nw * 0.18, n3.top()))
            for nr, alpha in ((n1, 175), (n2, 175), (n3, 225)):
                p.setBrush(QBrush(QColor(accent[0], accent[1], accent[2], alpha)))
                p.setPen(QPen(QColor(240, 245, 255, 170), max(1.2, size * 0.005)))
                p.drawRoundedRect(nr, max(4, size * 0.022), max(4, size * 0.022))
        else:
            top_poly = QPolygonF([
                QPointF(cx, cy - r * 0.92),
                QPointF(cx + r * 0.85, cy - r * 0.44),
                QPointF(cx, cy + r * 0.04),
                QPointF(cx - r * 0.85, cy - r * 0.44),
            ])
            left_poly = QPolygonF([
                QPointF(cx - r * 0.85, cy - r * 0.44),
                QPointF(cx, cy + r * 0.04),
                QPointF(cx, cy + r * 0.96),
                QPointF(cx - r * 0.85, cy + r * 0.48),
            ])
            right_poly = QPolygonF([
                QPointF(cx + r * 0.85, cy - r * 0.44),
                QPointF(cx + r * 0.85, cy + r * 0.48),
                QPointF(cx, cy + r * 0.96),
                QPointF(cx, cy + r * 0.04),
            ])
            c_top = QColor(min(255, accent[0] + 45), min(255, accent[1] + 45), min(255, accent[2] + 45))
            c_left = QColor(accent[0], accent[1], accent[2])
            c_right = QColor(max(0, accent[0] - 42), max(0, accent[1] - 42), max(0, accent[2] - 42))
            p.setPen(QPen(QColor(255, 255, 255, 95), max(1.0, size * 0.004)))
            for poly, col in ((top_poly, c_top), (left_poly, c_left), (right_poly, c_right)):
                p.setBrush(QBrush(col))
                p.drawPolygon(poly)

        # Compact subtle corner badge so icon art remains unobstructed
        if badge:
            f = QFont()
            f.setBold(True)
            f.setPixelSize(max(10, int(size * 0.045)))
            p.setFont(f)
            fm = p.fontMetrics()
            tw = fm.horizontalAdvance(badge) if hasattr(fm, 'horizontalAdvance') else fm.width(badge)
            pill_w = tw + max(14, int(size * 0.055))
            pill_h = max(18, int(size * 0.082))
            margin = max(10, int(size * 0.045))
            pill = QRectF(size - pill_w - margin, size - pill_h - margin, pill_w, pill_h)
            p.setPen(QPen(QColor(accent[0], accent[1], accent[2], 145), 1.0))
            p.setBrush(QBrush(QColor(18, 20, 24, 200)))
            p.drawRoundedRect(pill, pill_h * 0.35, pill_h * 0.35)
            p.setPen(QColor(225, 232, 242))
            p.drawText(pill, _ALIGN_C, badge)
        p.end()

        if out_path:
            _save_qimage_atomic(img, out_path)
        return create_shaderball_png(name, asset_kind, size=min(64, size))
    except Exception:
        return create_shaderball_preview(name, category=asset_kind, out_path=out_path, size=size)


def render_mesh_preview(vertices: list = None, faces: list = None, out_path: str = '',
                        name: str = '', size: int = 512,
                        vert_normals=None, tri_pts=None, tri_normals=None) -> bool:
    """Fast 3-point VFX studio-lit smooth z-buffer mesh preview (numpy vectorized)."""
    if not out_path:
        return False
    try:
        import numpy as np
        if tri_pts is None:
            if not vertices or not faces:
                return False
            verts_arr = np.asarray(vertices, dtype=np.float32)
            tri_idx = np.asarray([f[:3] for f in faces if len(f) >= 3], dtype=np.int32)
            if len(tri_idx) == 0:
                return False
            valid = (tri_idx.min(axis=1) >= 0) & (tri_idx.max(axis=1) < len(verts_arr))
            tri_idx = tri_idx[valid]
            if len(tri_idx) == 0:
                return False
            tri_pts = verts_arr[tri_idx]  # (T, 3, 3)
            if vert_normals is not None:
                vn_arr = np.asarray(vert_normals, dtype=np.float32)
                tri_normals = vn_arr[tri_idx]
        else:
            tri_pts = np.asarray(tri_pts, dtype=np.float32)
        if len(tri_pts) == 0:
            return False

        flat = tri_pts.reshape(-1, 3)
        mn = flat.min(axis=0)
        mx = flat.max(axis=0)
        ctr = (mn + mx) * 0.5
        span = max(float((mx - mn).max()), 1e-5)
        pts = (tri_pts - ctr) / span

        yaw, pitch = math.radians(35.0), math.radians(22.0)
        cy_a, sy_a = math.cos(yaw), math.sin(yaw)
        cp_a, sp_a = math.cos(pitch), math.sin(pitch)
        Ry = np.array([[cy_a, 0.0, sy_a], [0.0, 1.0, 0.0], [-sy_a, 0.0, cy_a]], dtype=np.float32)
        Rx = np.array([[1.0, 0.0, 0.0], [0.0, cp_a, -sp_a], [0.0, sp_a, cp_a]], dtype=np.float32)
        R = (Rx @ Ry).T

        pts_r = pts @ R
        if tri_normals is not None and len(tri_normals) == len(tri_pts):
            nrms_r = np.asarray(tri_normals, dtype=np.float32) @ R
        else:
            e1 = pts_r[:, 1] - pts_r[:, 0]
            e2 = pts_r[:, 2] - pts_r[:, 0]
            fn = np.cross(e1, e2)
            flen = np.linalg.norm(fn, axis=-1, keepdims=True) + 1e-8
            fn = fn / flen
            nrms_r = np.broadcast_to(fn[:, None, :], pts_r.shape).copy()

        # Rasterize at internal resolution <= 384 then smooth upscale to 512 for speed & clean AA
        rsize = min(size, 384)
        fov_d = 2.8
        scale = (rsize * 0.78) * (fov_d / (fov_d - pts_r[..., 2]))
        sx = rsize * 0.5 + pts_r[..., 0] * scale
        sy = rsize * 0.47 - pts_r[..., 1] * scale
        sz = pts_r[..., 2]

        ax, ay = sx[:, 0], sy[:, 0]
        bx, by = sx[:, 1], sy[:, 1]
        cx_, cy_ = sx[:, 2], sy[:, 2]
        area = (bx - ax) * (cy_ - ay) - (by - ay) * (cx_ - ax)
        keep = np.abs(area) > 0.15
        if not keep.any():
            keep = np.abs(area) > 1e-5
        if not keep.any():
            return False

        inv_areas = 1.0 / np.where(keep, area, 1.0)
        x0s = np.clip(np.floor(np.minimum(np.minimum(ax, bx), cx_)).astype(np.int32), 0, rsize - 1)
        x1s = np.clip(np.ceil(np.maximum(np.maximum(ax, bx), cx_)).astype(np.int32), 0, rsize - 1)
        y0s = np.clip(np.floor(np.minimum(np.minimum(ay, by), cy_)).astype(np.int32), 0, rsize - 1)
        y1s = np.clip(np.ceil(np.maximum(np.maximum(ay, by), cy_)).astype(np.int32), 0, rsize - 1)

        zbuf = np.full((rsize, rsize), -1e9, dtype=np.float32)
        nbuf = np.zeros((rsize, rsize, 3), dtype=np.float32)
        row_coords = np.arange(rsize, dtype=np.float32)

        for i in np.flatnonzero(keep).tolist():
            x0, x1 = x0s[i], x1s[i]
            y0, y1 = y0s[i], y1s[i]
            if x1 < x0 or y1 < y0:
                continue
            a_x, b_x, c_x = float(ax[i]), float(bx[i]), float(cx_[i])
            a_y, b_y, c_y = float(ay[i]), float(by[i]), float(cy_[i])
            inv_a = float(inv_areas[i])
            xs = row_coords[x0:x1 + 1][None, :]
            ys = row_coords[y0:y1 + 1][:, None]
            w0 = ((b_x - xs) * (c_y - ys) - (b_y - ys) * (c_x - xs)) * inv_a
            w1 = ((c_x - xs) * (a_y - ys) - (c_y - ys) * (a_x - xs)) * inv_a
            w2 = 1.0 - w0 - w1
            mask = (w0 >= -1e-4) & (w1 >= -1e-4) & (w2 >= -1e-4)
            if not mask.any():
                continue
            pz = w0 * float(sz[i, 0]) + w1 * float(sz[i, 1]) + w2 * float(sz[i, 2])
            z_sub = zbuf[y0:y1 + 1, x0:x1 + 1]
            hit = mask & (pz > z_sub)
            if not hit.any():
                continue
            z_sub[hit] = pz[hit]
            n0, n1, n2 = nrms_r[i, 0], nrms_r[i, 1], nrms_r[i, 2]
            pn = w0[..., None] * n0 + w1[..., None] * n1 + w2[..., None] * n2
            nbuf[y0:y1 + 1, x0:x1 + 1][hit] = pn[hit]

        hit_mask = zbuf > -1e8
        if not hit_mask.any():
            return False

        # Studio background + subtle floor shadow beneath mesh bounds
        yy, xx = np.mgrid[0:rsize, 0:rsize].astype(np.float32)
        vig = np.clip(1.0 - (((xx - rsize * 0.5) / (rsize * 0.72)) ** 2 + ((yy - rsize * 0.42) / (rsize * 0.72)) ** 2) * 0.42, 0.0, 1.0)
        bg_luma = (0.040 + 0.085 * (1.0 - yy / max(1.0, rsize - 1)) * 0.55 + 0.045 * vig)[..., None]

        # Elliptical contact shadow centered at mesh lowest Y
        ys_hit = np.flatnonzero(hit_mask.any(axis=1))
        bot_y = float(ys_hit[-1]) if len(ys_hit) else rsize * 0.82
        xs_hit = np.flatnonzero(hit_mask.any(axis=0))
        mid_x = float(xs_hit[0] + xs_hit[-1]) * 0.5 if len(xs_hit) else rsize * 0.5
        half_w = max(rsize * 0.18, float(xs_hit[-1] - xs_hit[0]) * 0.52) if len(xs_hit) else rsize * 0.3
        sdx = (xx - mid_x) / half_w
        sdy = (yy - min(rsize - 8.0, bot_y + rsize * 0.02)) / max(8.0, rsize * 0.075)
        sd2 = sdx * sdx + sdy * sdy
        shadow = np.where(sd2 < 1.0, np.maximum(0.0, 1.0 - sd2) ** 1.5 * 0.72, 0.0)[..., None]
        bg_lin = bg_luma * np.array([[[0.92, 0.96, 1.04]]], dtype=np.float32) * (1.0 - shadow)

        # Normalize interpolated normals and ensure two-sided front visibility
        nh = nbuf[hit_mask]
        nh_len = np.linalg.norm(nh, axis=-1, keepdims=True)
        nh = np.where(nh_len > 1e-6, nh / np.maximum(nh_len, 1e-6), np.array([[0.0, 0.0, 1.0]], dtype=np.float32))
        nh = np.where(nh[:, 2:3] < 0.0, -nh, nh)
        nx, ny, nz = nh[:, 0], nh[:, 1], nh[:, 2]

        def _n3(v):
            v = np.array(v, dtype=np.float32)
            return v / np.linalg.norm(v)

        key_d = _n3((-0.48, 0.58, 0.66))
        fill_d = _n3((0.64, 0.30, 0.70))
        half_k = _n3(key_d + np.array([0.0, 0.0, 1.0], dtype=np.float32))

        ndotl_k = np.maximum(0.0, nx * key_d[0] + ny * key_d[1] + nz * key_d[2])[..., None]
        ndotl_f = np.maximum(0.0, nx * fill_d[0] + ny * fill_d[1] + nz * fill_d[2])[..., None]
        ndoth_k = np.maximum(0.0, nx * half_k[0] + ny * half_k[1] + nz * half_k[2])[..., None]
        hemi = (0.075 + 0.065 * (ny * 0.5 + 0.5))[..., None]
        spec = (0.22 * (ndoth_k ** 28.0) + 0.14 * (ndoth_k ** 120.0))
        rim = (((1.0 - np.clip(nz, 0.0, 1.0)) ** 2.6) * 0.24)[..., None]

        clay_albedo = np.array([[0.46, 0.45, 0.43]], dtype=np.float32)
        lit = (
            clay_albedo * (hemi + ndotl_k * np.array([[1.20, 1.13, 1.04]], dtype=np.float32)
                           + ndotl_f * np.array([[0.24, 0.29, 0.38]], dtype=np.float32))
            + spec * np.array([[1.0, 0.98, 0.95]], dtype=np.float32)
            + rim * np.array([[0.45, 0.52, 0.64]], dtype=np.float32)
        )

        out_lin = bg_lin.copy()
        out_lin[hit_mask] = lit
        out_lin = out_lin / (1.0 + out_lin * 0.12) * 1.10
        out_srgb = (np.clip(out_lin, 0.0, 1.0) ** (1.0 / 2.2) * 255.0).astype(np.uint8)

        try:
            from PySide6.QtCore import Qt
            from PySide6.QtGui import QImage
            _FMT_RGB = QImage.Format.Format_RGB888
            _IGNORE_AR = Qt.AspectRatioMode.IgnoreAspectRatio
            _SMOOTH = Qt.TransformationMode.SmoothTransformation
        except ImportError:
            from PySide2.QtCore import Qt
            from PySide2.QtGui import QImage
            _FMT_RGB = QImage.Format.Format_RGB888
            _IGNORE_AR = Qt.IgnoreAspectRatio
            _SMOOTH = Qt.SmoothTransformation

        img = QImage(out_srgb.data, rsize, rsize, rsize * 3, _FMT_RGB).copy()
        if rsize != size:
            img = img.scaled(size, size, _IGNORE_AR, _SMOOTH)
        return _save_qimage_atomic(img, out_path)
    except Exception:
        return False


def render_vdb_volume_preview(density_grid, bbox_size, out_path: str,
                              temp_grid=None, size: int = 512) -> bool:
    """Vectorized volumetric VDB cloud/smoke raymarcher with sun self-shadowing."""
    if density_grid is None or not out_path:
        return False
    try:
        import numpy as np
        grid = np.asarray(density_grid, dtype=np.float32)
        if grid.ndim != 3 or min(grid.shape) < 2:
            return False
        nz, ny, nx = grid.shape
        pos_vals = grid[grid > 1e-4]
        if len(pos_vals) == 0:
            return False

        p98 = float(np.percentile(pos_vals, 98.5))
        if p98 <= 1e-6:
            return False
        density = np.clip(grid / p98, 0.0, 2.2)

        temp_norm = None
        if temp_grid is not None:
            tg = np.asarray(temp_grid, dtype=np.float32)
            if tg.shape == grid.shape and float(tg.max()) > 1e-4:
                t98 = float(np.percentile(tg[tg > 1e-4], 99.0)) if (tg > 1e-4).any() else 1.0
                temp_norm = np.clip(tg / max(t98, 1e-4), 0.0, 2.0)

        # Preserve world aspect ratio in normalized box [-hx, hx] x [-hy, hy] x [-hz, hz]
        bx, by, bz = [max(float(v), 1e-4) for v in bbox_size]
        bmax = max(bx, by, bz)
        hx, hy, hz = 0.5 * bx / bmax, 0.5 * by / bmax, 0.5 * bz / bmax
        half = np.array([hx, hy, hz], dtype=np.float32)

        # Camera at 35 deg yaw, 22 deg pitch looking at origin
        yaw, pitch = math.radians(35.0), math.radians(22.0)
        cam_dist = 2.05
        cam_pos = np.array([
            cam_dist * math.sin(yaw) * math.cos(pitch),
            cam_dist * math.sin(pitch),
            cam_dist * math.cos(yaw) * math.cos(pitch),
        ], dtype=np.float32)
        fwd = -cam_pos / np.linalg.norm(cam_pos)
        world_up = np.array([0.0, 1.0, 0.0], dtype=np.float32)
        right = np.cross(fwd, world_up)
        right = right / np.linalg.norm(right)
        up = np.cross(right, fwd)

        # Precompute 3D sun self-shadow transmittance grid (22 steps toward sun light)
        sun_dir = np.array([-0.52, 0.68, 0.52], dtype=np.float32)
        sun_dir /= np.linalg.norm(sun_dir)
        lz_grid, ly_grid, lx_grid = np.mgrid[0:nz, 0:ny, 0:nx].astype(np.float32)
        light_accum = np.zeros_like(density)
        step_vox_x = sun_dir[0] * (nx * 0.045)
        step_vox_y = sun_dir[1] * (ny * 0.045)
        step_vox_z = sun_dir[2] * (nz * 0.045)
        for ls in range(1, 18):
            sx_l = np.rint(lx_grid + step_vox_x * ls).astype(np.int32)
            sy_l = np.rint(ly_grid + step_vox_y * ls).astype(np.int32)
            sz_l = np.rint(lz_grid + step_vox_z * ls).astype(np.int32)
            in_b = (sx_l >= 0) & (sx_l < nx) & (sy_l >= 0) & (sy_l < ny) & (sz_l >= 0) & (sz_l < nz)
            if not in_b.any():
                break
            light_accum[in_b] += density[sz_l[in_b], sy_l[in_b], sx_l[in_b]]
        light_trans = np.exp(-light_accum * 0.16)

        # Raymarch at 288x288 for ultra-fast smooth volume rendering, then upscale cleanly to 512x512
        rsize = min(size, 288)
        fov_scale = 0.68
        uv = (np.linspace(-1.0, 1.0, rsize, dtype=np.float32)) * fov_scale
        uu, vv = np.meshgrid(uv, -uv)  # (rsize, rsize)
        rd = (
            fwd[None, None, :]
            + uu[..., None] * right[None, None, :]
            + vv[..., None] * up[None, None, :]
        )
        rd = rd / np.linalg.norm(rd, axis=-1, keepdims=True)

        # Ray-AABB intersection
        inv_rd = np.where(np.abs(rd) > 1e-6, 1.0 / rd, 1e6)
        t1 = (-half[None, None, :] - cam_pos[None, None, :]) * inv_rd
        t2 = (half[None, None, :] - cam_pos[None, None, :]) * inv_rd
        tmin = np.maximum(np.minimum(t1, t2).max(axis=-1), 0.0)
        tmax = np.minimum(t1, t2).min(axis=-1)
        hit = tmax > tmin

        # Dark studio radial backdrop
        yy, xx = np.mgrid[0:rsize, 0:rsize].astype(np.float32)
        vig = np.clip(1.0 - (((xx - rsize * 0.5) / (rsize * 0.72)) ** 2 + ((yy - rsize * 0.44) / (rsize * 0.72)) ** 2) * 0.45, 0.0, 1.0)
        bg_luma = (0.036 + 0.075 * (1.0 - yy / max(1.0, rsize - 1)) * 0.55 + 0.040 * vig)[..., None]
        bg_lin = bg_luma * np.array([[[0.92, 0.96, 1.05]]], dtype=np.float32)

        if not hit.any():
            return False

        rd_h = rd[hit]           # (M, 3)
        t0_h = tmin[hit]         # (M,)
        t1_h = tmax[hit]         # (M,)
        n_steps = 48
        step_len = (t1_h - t0_h) / n_steps
        sigma_scale = 3.4

        # Forward-scattering / silver-lining phase modulation
        cos_theta = (rd_h * sun_dir[None, :]).sum(axis=-1)
        phase = 0.78 + 0.45 * np.maximum(0.0, cos_theta) ** 3

        accum_rgb = np.zeros((len(t0_h), 3), dtype=np.float32)
        trans = np.ones((len(t0_h),), dtype=np.float32)

        sun_col = np.array([[1.28, 1.22, 1.12]], dtype=np.float32)
        sky_col = np.array([[0.22, 0.27, 0.36]], dtype=np.float32)

        grid_scale = np.array([(nx - 1) / max(2.0 * hx, 1e-4),
                               (ny - 1) / max(2.0 * hy, 1e-4),
                               (nz - 1) / max(2.0 * hz, 1e-4)], dtype=np.float32)

        for s in range(n_steps):
            t = t0_h + (s + 0.5) * step_len
            pos = cam_pos[None, :] + rd_h * t[:, None]
            g_coord = (pos + half[None, :]) * grid_scale[None, :]
            ix = np.clip(np.rint(g_coord[:, 0]).astype(np.int32), 0, nx - 1)
            iy = np.clip(np.rint(g_coord[:, 1]).astype(np.int32), 0, ny - 1)
            iz = np.clip(np.rint(g_coord[:, 2]).astype(np.int32), 0, nz - 1)
            d_val = density[iz, iy, ix]
            nonzero = d_val > 1e-3
            if not nonzero.any():
                continue
            lt = light_trans[iz, iy, ix]
            alpha_s = 1.0 - np.exp(-d_val * step_len * sigma_scale)
            scatter_rgb = (lt * phase)[:, None] * sun_col + (0.45 + 0.55 * (g_coord[:, 1:2] / max(1, ny - 1))) * sky_col
            if temp_norm is not None:
                tv = temp_norm[iz, iy, ix]
                fire = np.clip(tv - 0.12, 0.0, 1.5)[:, None] * np.array([[2.6, 0.95, 0.22]], dtype=np.float32)
                scatter_rgb = scatter_rgb + fire
            w = trans * alpha_s
            accum_rgb += w[:, None] * scatter_rgb
            trans *= (1.0 - alpha_s)

        out_lin = bg_lin.copy()
        out_lin[hit] = accum_rgb + bg_lin[hit] * trans[:, None]
        out_lin = out_lin / (1.0 + out_lin * 0.22) * 1.15
        out_srgb = (np.clip(out_lin, 0.0, 1.0) ** (1.0 / 2.2) * 255.0).astype(np.uint8)

        try:
            from PySide6.QtCore import Qt
            from PySide6.QtGui import QImage
            _FMT_RGB = QImage.Format.Format_RGB888
            _IGNORE_AR = Qt.AspectRatioMode.IgnoreAspectRatio
            _SMOOTH = Qt.TransformationMode.SmoothTransformation
        except ImportError:
            from PySide2.QtCore import Qt
            from PySide2.QtGui import QImage
            _FMT_RGB = QImage.Format.Format_RGB888
            _IGNORE_AR = Qt.IgnoreAspectRatio
            _SMOOTH = Qt.SmoothTransformation

        img = QImage(out_srgb.data, rsize, rsize, rsize * 3, _FMT_RGB).copy()
        if rsize != size:
            img = img.scaled(size, size, _IGNORE_AR, _SMOOTH)
        return _save_qimage_atomic(img, out_path)
    except Exception:
        return False

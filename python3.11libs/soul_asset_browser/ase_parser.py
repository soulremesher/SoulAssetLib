"""Palette file parsers and OCIO-aware color conversion.

Parsers: read_ase, read_gpl, read_txt, read_aco, read_swatches; writer: write_ase
Conversion: hex_to_linear_srgb, hex_to_acescg (OCIO-aware with linear-sRGB fallback)
            and their inverses linear_srgb_to_hex, acescg_to_hex
Thumbnail: generate_palette_thumb (stdlib only, no Qt)
"""

import os
import re
import struct
from typing import List, Tuple


# ---------------------------------------------------------------------------
# OCIO conversion (mirrors hextoacescg.py logic)
# ---------------------------------------------------------------------------

_OCIO_CACHE = {}
_OCIO_CONFIG_PATH = None

_LINEAR_SRGB_NAMES = [
    "Utility - Linear - sRGB",
    "Linear Rec.709 (sRGB)",
    "scene-linear Rec.709-sRGB",
    "lin_srgb",
    "Linear sRGB",
]
_ACESCG_NAMES = [
    "ACES - ACEScg",
    "ACEScg",
    "lin_ap1",
]


def _check_ocio_cache():
    global _OCIO_CACHE, _OCIO_CONFIG_PATH
    current = os.environ.get('OCIO', '')
    if current != _OCIO_CONFIG_PATH:
        _OCIO_CACHE.clear()
        _OCIO_CONFIG_PATH = current


def _find_colorspace(config, candidates):
    for name in candidates:
        if config.getColorSpace(name) is not None:
            return name
    try:
        all_spaces = config.getColorSpaceNames()
        for candidate in candidates:
            key = candidate.lower()
            for space in all_spaces:
                if key in space.lower():
                    return space
    except Exception:
        pass
    return None


def _get_processor_safe(src_candidates, dst_candidates):
    _check_ocio_cache()
    try:
        import PyOpenColorIO as ocio
        config = ocio.GetCurrentConfig()
    except Exception:
        return None
    src = _find_colorspace(config, src_candidates)
    dst = _find_colorspace(config, dst_candidates)
    if not src or not dst:
        return None
    key = (src, dst)
    if key not in _OCIO_CACHE:
        try:
            _OCIO_CACHE[key] = config.getProcessor(src, dst).getDefaultCPUProcessor()
        except Exception:
            return None
    return _OCIO_CACHE[key]


def _srgb_to_linear(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _normalize_hex(hexcode: str) -> str:
    hexcode = hexcode.strip().lstrip('#').upper()
    if len(hexcode) == 3:
        hexcode = ''.join(c * 2 for c in hexcode)
    if len(hexcode) != 6:
        raise ValueError(f'Invalid hex: {hexcode!r}')
    return hexcode


def hex_to_srgb_float(hex_str: str) -> Tuple[float, float, float]:
    """Return (r, g, b) in 0-1 sRGB for display/thumbnail use."""
    h = _normalize_hex(hex_str)
    return (int(h[0:2], 16) / 255.0,
            int(h[2:4], 16) / 255.0,
            int(h[4:6], 16) / 255.0)


def hex_to_linear_srgb(hexcode: str) -> List[float]:
    """Convert sRGB hex to linear sRGB [0-1]. Suitable for Octane."""
    r, g, b = hex_to_srgb_float(hexcode)
    return [_srgb_to_linear(r), _srgb_to_linear(g), _srgb_to_linear(b)]


def hex_to_acescg(hexcode: str) -> List[float]:
    """Convert sRGB hex to ACEScg via OCIO; falls back to linear sRGB."""
    lin = hex_to_linear_srgb(hexcode)
    cpu = _get_processor_safe(_LINEAR_SRGB_NAMES, _ACESCG_NAMES)
    if cpu:
        return list(cpu.applyRGB(lin))
    return lin


def _linear_to_srgb(c: float) -> float:
    return c * 12.92 if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055


def _float_to_hex(r: float, g: float, b: float) -> str:
    return '#{:02X}{:02X}{:02X}'.format(*(int(round(max(0.0, min(1.0, c)) * 255)) for c in (r, g, b)))


def linear_srgb_to_hex(rgb) -> str:
    """Inverse of hex_to_linear_srgb: linear sRGB [0-1] → '#RRGGBB' (clamped)."""
    return _float_to_hex(*(_linear_to_srgb(float(c)) for c in rgb[:3]))


def acescg_to_hex(rgb) -> str:
    """Inverse of hex_to_acescg: ACEScg → linear sRGB via OCIO (same fallback) → '#RRGGBB'."""
    lin = [float(c) for c in rgb[:3]]
    cpu = _get_processor_safe(_ACESCG_NAMES, _LINEAR_SRGB_NAMES)
    if cpu:
        lin = list(cpu.applyRGB(lin))
    return linear_srgb_to_hex(lin)


# ---------------------------------------------------------------------------
# Palette file parsers
# ---------------------------------------------------------------------------

def encode_ase(colors: List[Tuple[str, str]]) -> bytes:
    blocks = []
    for name, hexval in colors:
        r, g, b = hex_to_srgb_float(hexval)
        name_utf16 = (name or '').encode('utf-16-be') + b'\x00\x00'
        body = (struct.pack('>H', len(name_utf16) // 2) + name_utf16
                + b'RGB ' + struct.pack('>fff', r, g, b)
                + struct.pack('>H', 2))   # 2 = normal (non-global, non-spot) swatch
        blocks.append(struct.pack('>HI', 0x0001, len(body)) + body)
    return struct.pack('>4sHHI', b'ASEF', 1, 0, len(blocks)) + b''.join(blocks)


def write_ase(filepath: str, colors: List[Tuple[str, str]]) -> None:
    """Write [(name, '#RRGGBB'), ...] as Adobe Swatch Exchange (inverse of read_ase)."""
    payload = encode_ase(colors)
    with open(filepath, 'wb') as f:
        f.write(payload)


def read_ase(filepath: str) -> List[Tuple[str, str]]:
    """Parse Adobe Swatch Exchange (.ase). Returns [(name, '#RRGGBB'), ...]."""
    colors: List[Tuple[str, str]] = []
    with open(filepath, 'rb') as f:
        header = f.read(12)
        sig, _maj, _min, nblocks = struct.unpack('>4sHHI', header)
        if sig != b'ASEF':
            raise ValueError('Not a valid ASE file')
        for _ in range(nblocks):
            block_type, length = struct.unpack('>HI', f.read(6))
            data = f.read(length)
            if block_type != 0x0001:
                continue
            name_len = struct.unpack('>H', data[:2])[0]
            name = data[2:2 + name_len * 2].decode('utf-16-be').rstrip('\x00').strip()
            pos = 2 + name_len * 2
            model = data[pos:pos + 4].decode('ascii').strip()
            pos += 4
            if model == 'RGB':
                hexval = _float_to_hex(*struct.unpack('>fff', data[pos:pos + 12]))   # round, not truncate: float32 128/255 reads back as 127 otherwise
                colors.append((name or f'Color_{len(colors) + 1}', hexval))
    return colors


def read_gpl(filepath: str) -> List[Tuple[str, str]]:
    """Parse GIMP Palette (.gpl). Returns [(name, '#RRGGBB'), ...]."""
    colors: List[Tuple[str, str]] = []
    with open(filepath, 'r', encoding='utf-8', errors='ignore') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#') or line.lower().startswith('gimp palette'):
                continue
            parts = line.split()
            if len(parts) < 3:
                continue
            try:
                r, g, b = int(parts[0]), int(parts[1]), int(parts[2])
                name = ' '.join(parts[3:]).strip() if len(parts) > 3 else ''
                hexval = '#{:02X}{:02X}{:02X}'.format(
                    max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b)))
                if not name or name.lower() == hexval.lower().lstrip('#'):
                    name = f'Color_{len(colors) + 1}'
                colors.append((name, hexval))
            except (ValueError, IndexError):
                continue
    return colors


def read_txt(filepath: str) -> List[Tuple[str, str]]:
    """Extract hex color codes from a plain-text palette file."""
    colors: List[Tuple[str, str]] = []
    hex_pat = re.compile(r'[#]?([A-Fa-f0-9]{6}|[A-Fa-f0-9]{3})')
    with open(filepath, 'r', encoding='utf-8', errors='ignore') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith(';') or line.lower().startswith('palette'):
                continue
            m = hex_pat.search(line)
            if not m:
                continue
            raw = m.group(1)
            if len(raw) == 3:
                raw = ''.join(c * 2 for c in raw)
            if len(raw) != 6:
                continue
            try:
                int(raw, 16)
            except ValueError:
                continue
            colors.append((f'Color_{len(colors) + 1}', '#' + raw.upper()))
    return colors


def read_aco(filepath: str) -> List[Tuple[str, str]]:
    """Parse Photoshop Color Swatch (.aco v1/v2). Returns [(name, '#RRGGBB'), ...]."""
    with open(filepath, 'rb') as f:
        data = f.read()

    def _rgb_from_block(d: bytes, off: int):
        space = struct.unpack_from('>H', d, off)[0]
        vals = struct.unpack_from('>4H', d, off + 2)
        if space == 0:  # RGB
            return (vals[0] >> 8, vals[1] >> 8, vals[2] >> 8)
        return None

    pos = 0
    if len(data) < 4:
        return []

    # V1 section
    _ver, count = struct.unpack_from('>HH', data, pos)
    pos += 4
    v1: List[Tuple[str, str]] = []
    for _ in range(count):
        if pos + 10 > len(data):
            break
        rgb = _rgb_from_block(data, pos)
        pos += 10
        if rgb:
            v1.append((f'Color_{len(v1) + 1}',
                        '#{:02X}{:02X}{:02X}'.format(*rgb)))

    # V2 section (has names)
    if pos + 4 > len(data):
        return v1
    v2_ver, count2 = struct.unpack_from('>HH', data, pos)
    pos += 4
    if v2_ver != 2:
        return v1

    v2: List[Tuple[str, str]] = []
    for _ in range(count2):
        if pos + 10 > len(data):
            break
        rgb = _rgb_from_block(data, pos)
        pos += 10
        if pos + 4 > len(data):
            break
        name_len = struct.unpack_from('>I', data, pos)[0]
        pos += 4
        raw_name = data[pos:pos + name_len * 2]
        pos += name_len * 2
        try:
            name = raw_name.decode('utf-16-be').rstrip('\x00').strip()
        except Exception:
            name = ''
        if rgb:
            v2.append((name or f'Color_{len(v2) + 1}',
                        '#{:02X}{:02X}{:02X}'.format(*rgb)))
    return v2 if v2 else v1


def read_swatches(filepath: str) -> List[Tuple[str, str]]:
    """Parse Procreate Swatches (.swatches = ZIP+JSON). Returns [(name, '#RRGGBB'), ...]."""
    import colorsys
    import json
    import zipfile

    try:
        with zipfile.ZipFile(filepath, 'r') as z:
            names = z.namelist()
            member = next((n for n in names if n.lower() == 'swatches.json'), None)
            if member is None:
                return []
            with z.open(member) as f:
                data = json.load(f)
    except Exception:
        return []

    colors: List[Tuple[str, str]] = []
    for i, sw in enumerate(data.get('swatches', [])):
        if not sw:
            continue
        h = (sw.get('hue') or 0.0) * 360.0
        s = sw.get('saturation') or 0.0
        bri = sw.get('brightness') or 0.0
        name = (sw.get('name') or '').strip() or f'Color_{i + 1}'
        try:
            rf, gf, bf = colorsys.hsv_to_rgb(h / 360.0, s, bri)
            hexval = '#{:02X}{:02X}{:02X}'.format(
                int(rf * 255), int(gf * 255), int(bf * 255))
            colors.append((name, hexval))
        except Exception:
            continue
    return colors


def load_palette_file(path: str) -> List[Tuple[str, str]]:
    """Dispatch to the correct parser by file extension. Returns [] on any failure."""
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext == '.ase':       return read_ase(path)
        if ext == '.gpl':       return read_gpl(path)
        if ext == '.txt':       return read_txt(path)
        if ext == '.aco':       return read_aco(path)
        if ext == '.swatches':  return read_swatches(path)
    except Exception:
        pass
    return []


# ---------------------------------------------------------------------------
# Swatch thumbnail (stdlib only — no Qt, works in background threads)
# ---------------------------------------------------------------------------

def generate_palette_thumb(colors_hex: List[str], out_path: str) -> None:
    """Write a 256×256 square color-grid PNG to *out_path*.

    Colors are spread across ``round(sqrt(N))`` rows (counts differing by at
    most one, larger rows first) and each row is stretched to the full width,
    so the square fills with no gaps and no lone oversized swatch.

    Uses only stdlib (struct + zlib). Safe to call from any thread.
    """
    import zlib

    W = H = 256
    N = len(colors_hex)
    if N == 0 or not out_path:
        return

    rows = max(1, int(N ** 0.5 + 0.5))
    base, extra = divmod(N, rows)
    row_counts = [base + 1] * extra + [base] * (rows - extra)
    row_start = []
    acc = 0
    for rc in row_counts:
        row_start.append(acc)
        acc += rc

    def _row_pixels(r: int) -> bytes:
        cnt, start = row_counts[r], row_start[r]
        out = bytearray()
        for x in range(W):
            idx = start + min(x * cnt // W, cnt - 1)
            try:
                cr, cg, cb = hex_to_srgb_float(colors_hex[idx])
            except Exception:
                cr, cg, cb = 0.5, 0.5, 0.5
            out += bytes([int(cr * 255), int(cg * 255), int(cb * 255)])
        return bytes(out)

    row_cache = [None] * rows
    raw = bytearray()
    for y in range(H):
        r = min(y * rows // H, rows - 1)
        if row_cache[r] is None:
            row_cache[r] = _row_pixels(r)
        raw += b'\x00' + row_cache[r]

    def _chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack('>I', len(payload)) + tag + payload + struct.pack('>I', crc)

    png = (
        b'\x89PNG\r\n\x1a\n'
        + _chunk(b'IHDR', struct.pack('>IIBBBBB', W, H, 8, 2, 0, 0, 0))
        + _chunk(b'IDAT', zlib.compress(bytes(raw), 6))
        + _chunk(b'IEND', b'')
    )
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, 'wb') as fh:
        fh.write(png)

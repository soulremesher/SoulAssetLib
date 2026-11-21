"""Runtime renderer icon generation — loads SVGs directly via QSvgRenderer
to bypass Houdini's OCIO/ACES desaturation, with hou.qt.createIcon and
text-label fallbacks."""
import functools
import os
import zipfile

try:
    from PySide6.QtGui import QPixmap, QPainter, QFont, QColor
    from PySide6.QtCore import Qt, QRect, QRectF, QByteArray
except ImportError:
    from PySide2.QtGui import QPixmap, QPainter, QFont, QColor
    from PySide2.QtCore import Qt, QRect, QRectF, QByteArray

try:
    from PySide6.QtSvg import QSvgRenderer
except ImportError:
    try:
        from PySide2.QtSvg import QSvgRenderer
    except ImportError:
        QSvgRenderer = None

from .theme import theme

VIRTUAL_PREFIX = 'renderer:'

_SVG_SEARCH = {
    'karma':          ['MISC/karma.svg', 'ROP_karma.svg'],
    'usd':            ['COMMON/usd.svg'],
    'karma_light':    ['OBJ/hlight.svg'],
    'vdb':            ['COMMON/openvdb.svg', 'DATATYPES/volume_vdb.svg'],
}

_ICON_CANDIDATES = {
    'karma':          ['ROP_karma', 'LOP_karmarendersettings', 'LOP_karma'],
    'usd':            ['COMMON_usd', 'LOP_usd'],
    'karma_light':    ['OBJ_hlight'],
    'vdb':            ['COMMON_openvdb', 'DATATYPES_volume_vdb', 'SOP_vdb'],
}

_DISPLAY_NAMES = {
    'karma':          'Karma',
    'usd':            'USD',
    'karma_light':    'Light',
    'vdb':            'VDB',
}

# Composite icons: renderer logo + secondary logo side by side
_COMPOSITE_ICONS = {}

def virtual_path(renderer: str) -> str:
    return VIRTUAL_PREFIX + renderer


def is_virtual(path: str) -> bool:
    return path.startswith(VIRTUAL_PREFIX) if path else False


@functools.lru_cache(maxsize=128)
def renderer_pixmap(renderer: str, width: int, height: int) -> QPixmap:
    composite = _COMPOSITE_ICONS.get(renderer)
    if composite:
        return _render_composite(composite[0], composite[1], width, height)
    return (_try_svg_render(renderer, width, height)
            or _try_hou_icon(renderer, width, height)
            or _text_fallback(renderer, width, height))


def renderer_pixmap_square(renderer: str, size: int) -> QPixmap:
    return renderer_pixmap(renderer, size, size)


def _refresh_theme():
    """renderer_pixmap's text-fallback branch bakes theme.icon_fallback_fg into
    cached QPixmaps; a theme switch must drop them or stale-colored pixmaps
    outlive the switch for the rest of the session (see theme.py convention)."""
    renderer_pixmap.cache_clear()


def pixmap_from_virtual_path(path: str, size: int) -> QPixmap:
    """Render for use as the main thumbnail — 80% of cell, centered."""
    renderer = path[len(VIRTUAL_PREFIX):]
    inner = int(size * 0.8)
    inner_px = renderer_pixmap(renderer, inner, inner)
    px = QPixmap(size, size)
    px.fill(Qt.transparent)
    painter = QPainter(px)
    offset = (size - inner) // 2
    painter.drawPixmap(offset, offset, inner_px)
    painter.end()
    return px


# ── SVG discovery ─────────────────────────────────────────────────

@functools.cache
def _get_houdini_path():
    try:
        import hou
        raw = hou.text.expandString('$HOUDINI_PATH')
        sep = ';' if os.name == 'nt' else ':'
        paths = [
            p.strip() for p in raw.split(sep)
            if p.strip() and p.strip() != '&'
        ]
        hfs_houdini = os.path.join(hou.text.expandString('$HFS'), 'houdini')
        if hfs_houdini not in paths:
            paths.append(hfs_houdini)
        return paths
    except Exception:
        return []


@functools.cache
def _find_svg_bytes(renderer):
    filenames = _SVG_SEARCH.get(renderer)
    if not filenames:
        return None

    for hpath_entry in _get_houdini_path():
        icons_dir = os.path.join(hpath_entry, 'config', 'Icons')
        if not os.path.isdir(icons_dir):
            continue

        for fn in filenames:
            loose = os.path.join(icons_dir, fn)
            if os.path.isfile(loose):
                with open(loose, 'rb') as f:
                    return f.read()

        zip_path = os.path.join(icons_dir, 'icons.zip')
        if os.path.isfile(zip_path):
            try:
                with zipfile.ZipFile(zip_path, 'r') as z:
                    names = z.namelist()
                    for fn in filenames:
                        if fn in names:
                            return z.read(fn)
            except Exception:
                pass

    return None


# ── Render strategies (fallback chain) ────────────────────────────

_SVG_SCALE = {
    'karma': 0.9,
    'vdb':   0.65,
}


def _try_svg_render(renderer, width, height):
    if QSvgRenderer is None:
        return None
    svg_data = _find_svg_bytes(renderer)
    if not svg_data:
        return None
    svg = QSvgRenderer(QByteArray(svg_data))
    if not svg.isValid():
        return None
    px = QPixmap(width, height)
    px.fill(Qt.transparent)
    painter = QPainter(px)
    scale = _SVG_SCALE.get(renderer, 1.0)
    if scale < 1.0:
        sw, sh = width * scale, height * scale
        ox, oy = (width - sw) / 2, (height - sh) / 2
        svg.render(painter, QRectF(ox, oy, sw, sh))
    else:
        svg.render(painter)
    painter.end()
    return px


def _try_hou_icon(renderer, width, height):
    candidates = _ICON_CANDIDATES.get(renderer)
    if not candidates:
        return None
    try:
        import hou
        for icon_name in candidates:
            icon = hou.qt.createIcon(icon_name, width, height)
            if icon and not icon.isNull():
                px = icon.pixmap(width, height)
                if px and not px.isNull():
                    return px
    except Exception:
        pass
    return None


def _text_fallback(renderer, width, height):
    """Name on the card itself — no filled slab. The card is already the
    container, so a second box inside it just reads as a grey block (agreed
    2026-08-02). Only reached when the renderer ships no logo, i.e. it isn't
    installed on this machine, so it is the common look on a workstation
    without that renderer and unseen on one with it."""
    px = QPixmap(width, height)
    px.fill(Qt.transparent)
    painter = QPainter(px)
    painter.setPen(QColor(theme.icon_fallback_fg))
    font_size = max(8, min(width, height) // 6)
    font = QFont()
    font.setPixelSize(font_size)
    font.setBold(True)
    painter.setFont(font)
    painter.drawText(QRect(0, 0, width, height), Qt.AlignCenter,
                     _DISPLAY_NAMES.get(renderer, renderer.capitalize()))
    painter.end()
    return px


def _render_composite(left_key, right_key, width, height):
    """Render two icons side by side (e.g. Redshift + USD)."""
    gap = max(2, width // 20)
    half_w = max(1, (width - gap) // 2)
    slot_size = max(1, min(half_w, height))
    slot_y = max(0, (height - slot_size) // 2)
    left_x = max(0, (half_w - slot_size) // 2)
    right_x = half_w + gap + max(0, (half_w - slot_size) // 2)
    left_px = (_try_svg_render(left_key, slot_size, slot_size)
               or _try_hou_icon(left_key, slot_size, slot_size)
               or _text_fallback(left_key, slot_size, slot_size))
    right_px = (_try_svg_render(right_key, slot_size, slot_size)
                or _try_hou_icon(right_key, slot_size, slot_size)
                or _text_fallback(right_key, slot_size, slot_size))
    px = QPixmap(width, height)
    px.fill(Qt.transparent)
    painter = QPainter(px)
    painter.drawPixmap(left_x, slot_y, left_px)
    painter.drawPixmap(right_x, slot_y, right_px)
    painter.end()
    return px

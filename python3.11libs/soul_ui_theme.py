from __future__ import annotations


def apply_placeholder_color(widget, theme) -> None:
    """Stamp theme.text_placeholder onto a text input's PlaceholderText
    palette role. QSS 'color' rules never reach this role, so the default
    varies with the platform palette (near-invisible on macOS Houdini).
    Every setPlaceholderText call should be paired with this."""
    try:
        from PySide6.QtGui import QColor, QPalette
        role = QPalette.ColorRole.PlaceholderText
    except ImportError:
        from PySide2.QtGui import QColor, QPalette
        role = QPalette.PlaceholderText
    pal = widget.palette()
    pal.setColor(role, QColor(theme.text_placeholder))
    widget.setPalette(pal)


def table_header_style(theme) -> str:
    return (
        f'QHeaderView::section {{'
        f' border: none;'
        f' border-right: 1px solid {theme.table_column_divider};'
        f' padding: {theme.gap_sm}px {theme.gap_md}px;'
        f'}}'
        f'QHeaderView::section:last {{ border-right: none; }}'
    )


def _emit_frame_style(theme) -> str:
    sel_text = getattr(theme, 'text_primary', theme.text_on_dark)
    from soul_asset_browser.theme import active_theme_qss
    surface = getattr(theme, 'surface_canvas', theme.bg_sunken) if active_theme_qss() else getattr(theme, 'surface_canvas', theme.card_bg)
    border = getattr(theme, 'section_border', theme.border_field)
    radius = getattr(theme, 'radius_lg', theme.border_radius)
    return (
        f'QTableWidget {{'
        f' background: {surface};'
        f' alternate-background-color: transparent;'
        f' border: 1px solid {border};'
        f' border-radius: {radius};'
        f'}}'
        f'QTableWidget::viewport {{'
        f' background: {surface};'
        f' border-radius: {radius};'
        f'}}'
        + (
        f'QTableWidget::item {{'
        f' background: transparent;'
        f' border: none;'
        f' padding: 0 {theme.gap_md}px;'
        f'}}'
        f'QTableWidget::item:alternate {{ background: transparent; }}'
        f'QTableWidget::item:hover {{ background: transparent; }}'
        f'QTableWidget::item:selected {{ background: transparent; color: {sel_text}; }}'
        f'QTableWidget::item:selected:!active {{ background: transparent; color: {sel_text}; }}'
        )
    )


from functools import lru_cache as _lru_cache
import re as _re
_RGB_RE = _re.compile(r'rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+))?\)')

try:
    from PySide6.QtCore import QRect as _QRect
    from PySide6.QtGui import QColor as _QColor
    from PySide6.QtWidgets import QStyle as _QStyle
    _SEL_FLAG = _QStyle.StateFlag.State_Selected
except ImportError:
    from PySide2.QtCore import QRect as _QRect
    from PySide2.QtGui import QColor as _QColor
    from PySide2.QtWidgets import QStyle as _QStyle
    _SEL_FLAG = _QStyle.State_Selected


@_lru_cache(maxsize=256)
def _parse_color_rgba(value: str):
    value = value.strip()
    m = _RGB_RE.fullmatch(value)
    if m:
        r, g, b, a = m.groups()
        alpha = 255
        if a is not None:
            try:
                a_val = float(a)
                alpha = int(a_val * 255) if a_val <= 1.0 else int(a_val)
            except ValueError:
                pass
        return (int(r), int(g), int(b), alpha)
    c = _QColor(value)
    return (c.red(), c.green(), c.blue(), c.alpha()) if c.isValid() else None


def theme_qcolor(value):
    """Parse a theme token into a QColor. Handles `rgb()` and `rgba()` forms
    with int or float alphas, which QColor's own string ctor sometimes rejects;
    returns whatever QColor makes of any other string."""
    if not isinstance(value, str):
        return _QColor(value)
    rgba = _parse_color_rgba(value)
    return _QColor(*rgba) if rgba is not None else _QColor()


def paint_row_background(theme, painter, option, index):
    """Row background for `install_row_hover` tables — base/alternate tint,
    and UNIFORM dimmed(drag)/hover/selection composites (fixed base + wash)
    regardless of row parity. The delegate owns ALL row states: split ownership
    with qss breaks on the cascade (a later `:alternate` rule beats `:selected`
    at equal specificity — alternate rows lose their selection color). Custom
    delegates on such tables must call this FIRST in paint()."""
    if option.widget is None:
        return

    def _fill(token):
        c = theme_qcolor(token)
        if c.isValid():
            painter.fillRect(option.rect, c)

    # The row tokens are dark-host-relative washes (§20) and land on whatever
    # the host style painted the row with — palette Mid, light on a light
    # Houdini. A skin needs its own opaque ground under them.
    from soul_asset_browser.theme import active_theme_qss
    if active_theme_qss():
        _fill(theme.bg_sunken)
    if index.row() == getattr(option.widget, '_dimmed_row', -1):
        # Drag source row — faint wash (not solid selection) so the solid
        # drop-indicator line stays visible against it.
        _fill(theme.table_row_bg)
        _fill(theme.drop_indicator_drag_bg)
    elif option.state & _SEL_FLAG:
        _fill(theme.table_row_bg)
        _fill(getattr(theme, 'accent_soft', theme.table_row_selected))
        if index.column() == 0:
            accent_c = theme_qcolor(getattr(theme, 'accent', '#ea8200'))
            if accent_c.isValid():
                painter.fillRect(_QRect(option.rect.left(), option.rect.top(), 3, option.rect.height()), accent_c)
    elif index.row() == getattr(option.widget, '_hover_row', -1):
        _fill(theme.table_row_bg)
        _fill(theme.table_row_hover)
    else:
        _fill(theme.table_alt_row_bg if index.row() % 2 else theme.table_row_bg)


def apply_table_style(table, theme) -> None:
    """Uniform full-row hover for tables. Sets the stylesheet (frame-only
    with transparent item backgrounds to prevent QSS double-dipping) and
    installs the row-hover delegate + viewport mouse tracking."""
    try:
        from PySide6.QtCore import QObject, QEvent
        from PySide6.QtWidgets import QStyledItemDelegate
    except ImportError:
        from PySide2.QtCore import QObject, QEvent
        from PySide2.QtWidgets import QStyledItemDelegate

    class _HoverDelegate(QStyledItemDelegate):
        def paint(self, painter, option, index):
            paint_row_background(theme, painter, option, index)
            super().paint(painter, option, index)

    class _HoverTracker(QObject):
        def eventFilter(self, obj, ev):
            t = ev.type()
            if t == QEvent.MouseMove:
                pos = ev.position().toPoint() if hasattr(ev, 'position') else ev.pos()
                row = table.rowAt(pos.y())
            elif t == QEvent.Leave:
                row = -1
            else:
                return False
            if row != getattr(table, '_hover_row', -1):
                table._hover_row = row
                table.viewport().update()
            return False

    fs = _emit_frame_style(theme)
    if table.styleSheet() != fs:
        table.setStyleSheet(fs)
    if getattr(table, '_row_hover_tracker', None) is None:
        table._hover_row = -1
        table.setMouseTracking(True)
        table.setAlternatingRowColors(False)
        table.setItemDelegate(_HoverDelegate(table))
        tracker = _HoverTracker(table)
        table.viewport().installEventFilter(tracker)
        table._row_hover_tracker = tracker
    else:
        table.viewport().update()


def section_card_style(theme) -> str:
    radius = getattr(theme, 'radius_lg', theme.border_radius)
    style = (
        f'QWidget[role="section_card"] {{'
        f' background: {theme.card_bg};'
        f' border: 1px solid {theme.section_border};'
        f' border-radius: {radius};'
        f'}}'
    )
    if hasattr(theme, 'card_bg_inset'):
        style += (
            f'QWidget[role="section_card"] QWidget[role="section_card"] {{'
            f' background: {theme.card_bg_inset};'
            f' border: 1px solid {theme.section_border};'
            f' border-radius: {radius};'
            f'}}'
        )
    return style


def status_color(theme, state: str) -> str:
    colours = {
        'error': theme.status_error,
        'missing': theme.status_error,
        'pending': theme.status_pending,
        'warning': theme.status_warning,
        'success': theme.status_success,
        'muted': theme.text_muted,
        'ok': theme.text_muted,
    }
    return colours.get(state, theme.text_muted)


def status_text_style(theme, state: str = 'muted', *, small: bool = False) -> str:
    size = ' font-size: small;' if small else ''
    return f'color: {status_color(theme, state)};{size}'

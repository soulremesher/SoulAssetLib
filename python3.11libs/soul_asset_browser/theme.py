"""
theme.py — centralised visual tokens and stylesheet factories.

Convention: visual literals (QColor, rgb(), hex) belong only in this file. In
widget code, prefer letting Houdini's qss cascade through (delete the override).
Override only for painter widgets, drag-state visuals, or intentional brand
colours.

Modules with theme-derived module-level caches (e.g. `_BADGE_BG` in asset_grid,
`_HOUDINI_ORANGE` in main_panel) MUST export a module-level `_refresh_theme()`
function that re-derives those caches. The panel calls these on theme switch.
See `asset_grid._refresh_theme` for the convention.

Usage
-----
    from .theme import theme          # default dark instance
    widget.setStyleSheet(theme.primary_btn_style())

To load user overrides from a JSON sidecar:
    theme.load('path/to/theme.json')     # mutates the singleton in-place
    theme.reset_to_defaults()            # wipe overrides back to dataclass defaults
"""

import json
import os
from dataclasses import dataclass, asdict, fields
from typing import Optional


@dataclass
class Theme:
    # ------------------------------------------------------------------
    # Brand accent — primary CTA & active pills
    # ------------------------------------------------------------------
    accent:             str = '#ea8200'
    accent_hover:       str = '#f59e0b'
    accent_pressed:     str = '#c26a00'
    accent_border:      str = '#ea8200'
    accent_disabled:    str = '#5c3800'
    accent_soft:        str = 'rgba(234, 130, 0, 38)'
    accent_border_soft: str = 'rgba(234, 130, 0, 115)'

    # ------------------------------------------------------------------
    # Brand drop-indicator & drag visuals
    # ------------------------------------------------------------------
    drop_indicator:           str = '#cc7a00'
    drop_indicator_drag_bg:   str = 'rgba(204, 122, 0, 50)'
    drop_indicator_drag_text: str = 'rgba(220, 220, 220, 130)'

    # ------------------------------------------------------------------
    # Surface — SoulStory-aligned luminance ramp (overridden by live Houdini palette)
    # ------------------------------------------------------------------
    surface_canvas:   str = '#1c1e24'   # deepest well (grid, thumbnail framing, tree inset pills)
    surface_panel:    str = '#24272f'   # panel & card body
    surface_elevated: str = '#2c303a'   # interactive hover & elevated buttons
    surface_hover:    str = '#343945'   # elevated hover surface
    surface_top_edge: str = 'rgba(255, 255, 255, 20)'  # subtle top-edge light catch
    bg_sunken:     str = '#222'
    border_subtle: str = 'rgba(255, 255, 255, 24)'
    border_strong: str = 'rgba(255, 255, 255, 48)'
    border_hover:  str = '#777'
    card_bg:        str = 'rgba(0, 0, 0, 14)'
    card_bg_inset:  str = 'rgba(0, 0, 0, 28)'
    section_border: str = 'rgba(255, 255, 255, 24)'
    contrast_pill_bg:    str = '#f2f4f8'
    contrast_pill_fg:    str = '#111318'
    contrast_pill_hover: str = '#dcdde2'

    # ------------------------------------------------------------------
    # Browse-area surface slots (theming) — None = use Houdini's native
    # item-view / panel background (the default theme leaves all three native,
    # so the nav rows ride Houdini-light and the grid well stays Houdini-dark).
    # A custom theme bundle sets these to recolor the Browse panes. Applied:
    # preview via paintEvent, grid via the list stylesheet, nav via the tree
    # stylesheet. See UI_SYSTEM §20.
    # ------------------------------------------------------------------
    nav_panel_bg:     Optional[str] = None   # Browse nav-tree surface
    grid_panel_bg:    Optional[str] = None   # asset-grid well surface
    preview_panel_bg: Optional[str] = None   # inspector / preview surface
    # Chip pills default to the sunken well colour; a skin whose bg_sunken
    # approaches its panel bg must declare these or chips vanish (UI_SYSTEM §20).
    chip_bg:          Optional[str] = None   # chip/pill face (fallback: bg_sunken)
    chip_hover_bg:    Optional[str] = None   # chip/pill hover (fallback: border_subtle)

    # ------------------------------------------------------------------
    # Neutral chrome ramp — the surface/border/text roles a full-skin QSS
    # bundle paints with ({{token}} in theme.qss). The default theme ships no
    # qss and delegates chrome to Houdini, so these never render by default;
    # they exist as a coherent, documented fallback ramp for any skin (see
    # minimal). Darkest→lightest: bg_sunken < window_bg < input_bg < popup_bg.
    # ------------------------------------------------------------------
    window_bg:          str = '#2b2b2b'   # overall panel/window background (QWidget base, tab bar)
    input_bg:           str = '#232323'   # editable field interior (line edit, search, spinbox, checkbox box)
    button_bg:          str = '#2d333b'   # secondary button dark slate matching SoulShot
    button_hover:       str = '#38404b'   # button face — hover
    button_pressed:     str = '#22272e'   # button face — pressed
    border_field:       str = '#333842'   # resting edge of inputs/buttons/combos (focus edge uses accent)
    border_field_hover: str = '#525a68'   # brighter edge on hover; also scrollbar-handle hover fill
    text_primary:       str = '#e0e0e0'   # main body text on a skinned panel
    text_secondary:     str = '#c8c8c8'   # control labels / headers — below primary, above text_muted
    text_disabled:      str = '#6a6a6a'   # disabled control text

    # ------------------------------------------------------------------
    # Text
    # ------------------------------------------------------------------
    text_muted:    str = '#aaa'    # muted secondary labels
    text_faint:    str = '#8c8c8c'  # quiet micro-headers (inspector §19) — fainter than text_muted
    text_placeholder: str = '#7a7a7a'  # input placeholder text — apply via ui_helpers.apply_placeholder_color
    text_on_dark:  str = '#fff'   # badge fg, hover washes — always-light text on a dark painter surface
    text_on_accent: str = '#111111'  # high contrast dark text on vibrant orange CTA (SoulShot)
    text_on_accent_soft: str = '#f2f4f8'  # high contrast text on translucent accent_soft pills/rows
    tab_selected_bg: str = 'rgba(255, 255, 255, 26)'
    tab_hover_bg:    str = 'rgba(255, 255, 255, 14)'
    status_error:  str = '#e07070'  # missing-file / error state text
    status_pending: str = '#8ab4f8'  # staged / pending-commit path colour
    status_warning: str = '#c08060'
    status_success: str = '#6cbf6c'

    # ------------------------------------------------------------------
    # Shape
    # ------------------------------------------------------------------
    radius_sm:     str = '6px'
    radius_md:     str = '8px'
    radius_lg:     str = '10px'
    radius_pill:   str = '10px'
    radius_panel:  str = '12px'
    border_radius: str = '8px'   # interactive control corners

    # ------------------------------------------------------------------
    # Painter — badge / favorite star (asset grid)
    # ------------------------------------------------------------------
    badge_outline:    str = '#282828'   # badge bg (with alpha), badge text shadow, star outline
    badge_bg_alpha:   int = 220         # badge bg fill alpha
    star_fill:        str = '#f0c83c'
    star_empty:       str = '#777'
    star_button_bg_alpha: int = 205
    # Sync indicator (synced-cache machines) — circle fill per state + glyph color
    sync_synced_bg:   str = '#6cbf6c'   # circle fill when synced locally (matches status_success)
    sync_remote_bg:   str = '#777777'   # circle fill when remote-only (reachable, hydrates on load)
    sync_offline_bg:  str = '#efa42e'   # circle fill when remote unreachable — a dedicated brighter amber (a small fill needs more pop than status_warning text)
    sync_glyph:       str = '#ffffff'   # check / cloud / warning glyph
    # Card metadata band geometry (asset grid tiles)
    card_pad:         int = 6           # band edge inset (sides + top/bottom)
    card_label_gap:   int = 5           # name row -> badge row vertical gap
    card_badge_scale: float = 0.7       # type-badge font size vs the card's host font (metric-aware, UI_SYSTEM §21)
    chip_pad:         int = 5           # padding INSIDE a chip (type badge / sync chip)
    chip_radius:      int = 8           # chip corner radius
    card_radius:      int = 10          # asset card corner radius (grid tiles + drag pixmap)
    tile_size_default: int = 96         # default grid tile size (slider initial; platform-scaled at init)
    hover_wash_alpha:      int = 24     # palette tile hover — band wash
    hover_wash_icon_alpha: int = 36     # palette tile hover — icon overlay wash
    card_band_factor: int = 130         # lighter() factor for the card metadata band

    # ------------------------------------------------------------------
    # Painter — renderer-icon fallback tile
    # ------------------------------------------------------------------
    icon_fallback_bg: str = '#323232'
    icon_fallback_fg: str = '#dcdcdc'

    divider_subtle:         str = 'rgba(255, 255, 255, 16)'   # popup view separator
    collapse_handle_hover:  str = 'rgba(255, 255, 255, 18)'   # painter widget — _CollapseHandle
    popup_bg:               str = '#383838'   # solid completer/list-popup surface — overrides Houdini's default gradient that doesn't tile when scrolled
    combo_popup_solid:      bool = False      # skin themes set True so combo popups paint popup_bg; default leaves Houdini's native dropdown alone

    # ------------------------------------------------------------------
    # Menu / popup interaction — one source for every popup we own,
    # override per theme. One solid highlight (Houdini dropdowns keep it
    # solid with white text); the popup highlight follows the mouse.
    # ------------------------------------------------------------------
    menu_hover_bg:          str = '#b36600'   # rgb(179,102,0) — Houdini's menu highlight
    menu_selected_bg:       str = '#b36600'   # keyboard-current row — same solid highlight
    menu_header_bg:         str = '#2c2c2c'   # group-header band, darker than popup_bg
    popup_indent_step:      int = 14          # per-level indent in grouped popups

    # ------------------------------------------------------------------
    # Brand reference
    # ------------------------------------------------------------------
    houdini_orange: str = '#FF6B00'   # asset-count dot

    # ------------------------------------------------------------------
    # Spacing scale — use these in setSpacing() / setContentsMargins()
    # ------------------------------------------------------------------
    gap_xs:       int = 3    # tightest gaps (icon rows, dense chips)
    gap_sm:       int = 6    # small gaps (buttons, tab bars, tight rows)
    gap_md:       int = 8    # default form-row and toolbar spacing
    gap_lg:       int = 10   # panel padding, card spacing
    gap_xl:       int = 14   # section margins, generous insets
    micro_tracking: int = 1  # absolute letter-spacing (px) for quiet micro-headers (§19)
    panel_margin: int = 10   # standard outer panel inset (all four sides)

    # ------------------------------------------------------------------
    # Preferences tab layout
    # ------------------------------------------------------------------
    prefs_label_w:       int = 165   # form label column
    prefs_label_w_tab:   int = 90    # label column inside geo-format tabs
    prefs_label_w_col:   int = 178   # label width inside Import/USD dual-column layout (fits the longest label, "Material Assignment:")
    prefs_label_w_pair:  int = 155   # label width inside paired Cache/Preview cards
    prefs_ctrl_w:        int = 80    # spinbox / small fixed-width control
    prefs_combo_w_major: int = 300   # cap for wide combos (import settings); actual flush width is content-derived, floored at prefs_combo_w_min
    prefs_combo_w_min:   int = 150   # floor for the content-derived flush combo width
    prefs_combo_w_util:  int = 180   # narrow combos (theme, alignment)
    prefs_reading_label_w: int = 120
    prefs_geometry_label_w: int = 70
    prefs_field_min_w: int = 80
    prefs_compact_ratio: float = 0.875
    prefs_row_gap:       int = 8     # within-section row spacing
    prefs_tab_row_gap:   int = 10    # row spacing inside geo-format tab content
    prefs_section_gap:   int = 20    # between-section spacing
    prefs_col_gap:       int = 24    # horizontal gap between Import dual columns
    prefs_footer_gap:    int = 24    # spacing above the prefs action footer

    # ------------------------------------------------------------------
    # Toolbar sizing
    # ------------------------------------------------------------------
    toolbar_h_min:                int = 28    # floor for max(toolbar_h_min, fh + toolbar_h_pad)
    toolbar_h_pad:                int = 12    # padding addend in toolbar height formula
    toolbar_group_gap:            int = 10
    toolbar_search_min_w:         int = 90
    toolbar_slider_w:             int = 112   # thumbnail-size slider fixed width
    toolbar_renderer_combo_min_w: int = 104   # renderer combo minimum width

    # ------------------------------------------------------------------
    # FlexRow / section_pair reflow is content-derived (it pairs columns
    # whenever they fit at their natural widths), so no fixed breakpoints here.

    # ------------------------------------------------------------------
    # Splitter defaults
    # ------------------------------------------------------------------
    nav_pane_default_w:     int = 250
    grid_pane_default_w:    int = 550
    preview_pane_default_w: int = 276
    preview_pane_min_w:     int = 160   # compressed floor on narrow screens; pane still opens at preview_pane_default_w
    splitter_handle_w:      int = 10
    nav_indent:             int = 20   # per-level indent in the Browse tree; also insets the top-level chevron from the edge
    nav_chevron_gap:        int = 9    # chevron centre inset from the branch-rect right edge (drawBranches); shared by the group divider start (drawRow)
    nav_row_h:              int = 26   # Browse-tree content row height (type / folder — dense, fits the label)
    nav_group_gap:          int = 8    # top gutter in a library row: air above+below its group divider
    nav_lib_row_h:          int = 34   # library row = nav_group_gap + nav_row_h, so its label area matches content rows (divider centres with equal padding)
    nav_group_divider:      str = 'rgba(255, 255, 255, 34)'   # hairline above each library group

    # ------------------------------------------------------------------
    # Dialog / table / preview column
    # ------------------------------------------------------------------
    dialog_min_w:            int = 340
    dialog_w_lg:             int = 560   # wide dialogs (multi-column forms)
    dialog_message_w:        int = 640
    setup_initial_w:        int = 720
    table_row_bg:            str = 'rgba(0, 0, 0, 18)'
    table_alt_row_bg:        str = 'rgba(0, 0, 0, 48)'   # alternating stripe — gap from table_row_bg sets the row contrast (UI_SYSTEM §7)
    table_row_hover:         str = 'rgba(255, 255, 255, 10)'
    table_row_selected:      str = '#b36600'   # solid — selection matches the menu highlight, not a wash
    table_column_divider:    str = 'rgba(255, 255, 255, 10)'
    preview_field_w:         int = 256   # fixed-width column in preview panel (combos + spinboxes)
    preview_thumb_min:       int = 96
    preview_tags_min_w:      int = 140
    preview_name_min_w:      int = 20
    preview_name_scale:      float = 1.3  # inspector asset-name size vs body (title — UI_SYSTEM §19)
    libs_inspector_frac:     float = 0.45  # inspector pane opens at this share of the Libraries-tab width (clamped to content min/natural)
    chip_cell_lines:         float = 2.2  # ignore-chip cell min height, in font-heights
    notes_edit_lines:        float = 4.0  # notes editor fixed height, in font-heights
    combo_popup_pad:         int = 20     # extra width for combo dropdown lists
    chip_input_chars:        int = 7      # chip text-input width, in 'M' character units
    code_font_family:         str = 'Consolas'

    # ------------------------------------------------------------------
    # Stylesheet factories
    # ------------------------------------------------------------------

    def thumbnail_style(self) -> str:
        # Framed thumbnail well matching SoulStory's canvas cards.
        return (
            f'background: {self.surface_canvas};'
            f' border: 1px solid {self.border_subtle};'
            f' border-radius: {self.radius_lg};'
        )

    def info_card_style(self) -> str:
        """Framed canvas card for inspector key/value grids."""
        return (
            f'QWidget#info_card {{'
            f' background: {self.surface_canvas};'
            f' border: 1px solid {self.border_subtle};'
            f' border-radius: {self.radius_md};'
            f'}}'
        )

    def inspector_list_style(self) -> str:
        """Unified SoulStory list style for sidebar Versions, Presets, and Maps."""
        return (
            f'QListWidget {{'
            f' background: {self.surface_canvas};'
            f' border: 1px solid {self.border_subtle};'
            f' border-radius: {self.radius_md};'
            ' padding: 6px;'
            ' outline: none;'
            '}'
            f'QListWidget::item {{'
            f' border-radius: {self.radius_sm};'
            ' padding: 6px 10px;'
            ' margin: 2px 0px;'
            ' border: 1px solid transparent;'
            f' color: {self.text_secondary};'
            '}'
            f'QListWidget::item:hover:!selected {{'
            f' background: {self.surface_elevated};'
            f' color: {self.text_primary};'
            '}'
            f'QListWidget::item:selected, QListWidget::item:selected:hover {{'
            f' background: {self.accent_soft};'
            f' border: 1px solid {self.accent_border_soft};'
            f' color: {self.text_on_accent_soft};'
            ' font-weight: 600;'
            '}'
        )

    def field_frame_style(self, focused: bool = False) -> str:
        """Wrapper frame for a chrome-less input. Qt has no `:focus-within`, so
        the focused edge is toggled by `main_panel._FieldFocusFrame`."""
        if not focused:
            edge = self.section_border
        else:
            edge = self.accent if active_theme_qss() else 'palette(highlight)'
        # Exact-class selector: a plain QFrame type selector also matches the
        # wrapped input, QTextEdit being a QFrame subclass — hence two borders.
        return (
            f'.QFrame {{'
            f' border: 1px solid {edge};'
            f' border-radius: {self.border_radius};'
            f'}}'
        )

    def muted_label_style(self) -> str:
        return f'color: {self.text_muted};'

    def _menu_highlight_items(self, prefix: str = '') -> str:
        """Solid menu-token highlight for QAbstractItemView rows — one fill with
        light text for selected, the hover token under the cursor (UI_SYSTEM
        §15). Shared by combo and tag-completer popups; `prefix` scopes it to a
        host widget (e.g. 'QComboBox ')."""
        return (
            f'{prefix}QAbstractItemView::item:selected {{'
            f' background: {self.menu_selected_bg};'
            f' color: {self.text_on_accent};'
            f'}}'
            f'{prefix}QAbstractItemView::item:hover,'
            f'{prefix}QAbstractItemView::item:selected:hover {{'
            f' background: {self.menu_hover_bg};'
            f' color: {self.text_on_accent};'
            f'}}'
        )

    def combo_style(self, font_height: int) -> str:
        """QComboBox padding sized from current font metrics.

        ``padding-right`` reserves space so item text never sits underneath
        the native arrow at high UI scales; the combo body itself stays
        native. The popup item rules route the highlight through the menu
        tokens — one solid highlight with light text, replacing Houdini's
        muted selected-under-hover tone (UI_SYSTEM §15).
        """
        if _native_chrome():
            # H22+ draws combo arrows on the LEFT and any box-model rule here
            # discards the native metrics (text renders under the arrows); its
            # menu highlight also needs no replacement. Skins keep their rules.
            return ''
        pad_r = max(20, int(font_height * 1.6))
        return (
            f'QComboBox {{ padding-right: {pad_r}px; }}'
            + self._menu_highlight_items('QComboBox ')
        )

    def combo_popup_style(self) -> str:
        """Solid surface + accent highlight for a FitComboBox popup list. The
        popup is a separate top-level window, so the panel-root QSS never
        reaches it (a closed combo styles, the open list falls through to a
        bare black palette) — skin themes set it on the view directly."""
        return (
            f'QAbstractItemView {{'
            f' background: {self.popup_bg};'
            f' border: 1px solid {self.border_field};'
            f' outline: none;'
            f'}}'
            + self._menu_highlight_items()
        )

    def collection_search_popup_style(self) -> str:
        # Solid surface matching the other dropdowns — Houdini's default list
        # gradient doesn't tile when the popup scrolls (pre-22 only).
        if _native_chrome():
            return ''
        return (
            f'QAbstractItemView {{'
            f' background: {self.popup_bg};'
            f' border: 1px solid {self.border_subtle};'
            f' outline: none;'
            f'}}'
            f'QAbstractItemView::item {{ border: none; padding: 0px; }}'
            f'QAbstractItemView::item:selected {{ border: none; padding: 0px; }}'
        )

    def tag_completer_popup_style(self, font_height: int = None) -> str:
        """tag: autocomplete popup. Solid bg replaces Houdini's default list
        gradient (which leaves a cut-off band when the list scrolls, pre-22
        only); item padding gives the text room."""
        if _native_chrome():
            return ''
        pad_v = max(3, int(font_height * 0.3)) if font_height else 3
        pad_h = max(8, int(font_height * 0.5)) if font_height else 8
        return (
            f'QAbstractItemView {{'
            f' background: {self.popup_bg};'
            f' border: 1px solid {self.border_subtle};'
            f' outline: none;'
            f'}}'
            f'QAbstractItemView::item {{'
            f' padding: {pad_v}px {pad_h}px;'
            f' border: none;'
            f'}}'
            + self._menu_highlight_items()
        )

    def primary_btn_style(self, font_height: int = None) -> str:
        """Primary CTA pill button. Pass font_height for HiDPI-aware padding."""
        pad = max(5, int(font_height * 0.35)) if font_height else 5
        return (
            f'QPushButton {{'
            f' background-color: {self.accent};'
            f' color: {self.text_on_accent};'
            f' font-weight: 600;'
            f' border: 1px solid {self.accent_border};'
            f' padding: {pad}px 14px;'
            f' min-height: 16px;'
            f' border-radius: {self.radius_pill};'
            f'}}'
            f'QPushButton:hover {{'
            f' background-color: {self.accent_hover};'
            f' border-color: {self.border_hover};'
            f'}}'
            f'QPushButton:pressed {{'
            f' background-color: {self.accent_pressed};'
            f' border-color: {self.accent_border};'
            f'}}'
            f'QPushButton:disabled {{'
            f' background-color: {self.accent_disabled};'
            f' color: {self.text_muted};'
            f' border-color: {self.accent_disabled};'
            f'}}'
        )

    def contrast_btn_style(self, font_height: int = None) -> str:
        """High-contrast inverted pill CTA (SoulStory DESIGN.MD v2.0)."""
        pad = max(5, int(font_height * 0.35)) if font_height else 5
        return (
            f'QPushButton {{'
            f' background-color: {self.contrast_pill_bg};'
            f' color: {self.contrast_pill_fg};'
            f' font-weight: 600;'
            f' border: 1px solid {self.contrast_pill_bg};'
            f' padding: {pad}px 14px;'
            f' min-height: 16px;'
            f' border-radius: {self.radius_pill};'
            f'}}'
            f'QPushButton:hover {{'
            f' background-color: {self.contrast_pill_hover};'
            f' border-color: {self.contrast_pill_hover};'
            f' color: {self.contrast_pill_fg};'
            f'}}'
            f'QPushButton:pressed {{'
            f' background-color: {self.surface_elevated};'
            f' border-color: {self.border_strong};'
            f' color: {self.text_primary};'
            f'}}'
            f'QPushButton:disabled {{'
            f' background-color: {self.surface_canvas};'
            f' color: {self.text_disabled};'
            f' border-color: {self.border_subtle};'
            f'}}'
        )

    def vendor_chip_style(self) -> str:
        """Small pill marking a row as a recognized vendor source (GSG/Quixel/
        Fab…) in the first-run folder list."""
        return (
            f'QLabel {{'
            f' background: {self.card_bg_inset};'
            f' color: {self.text_muted};'
            f' border: 1px solid {self.section_border};'
            f' border-radius: {self.chip_radius}px;'
            f' padding: 1px {self.chip_pad}px;'
            f'}}'
        )

    def remote_card_style(self) -> str:
        """Inset card wrapping the remote-source cache field (first-run).
        objectName-scoped so the fill doesn't cascade to child fields."""
        return (
            f'QFrame#remoteCard {{'
            f' background: {self.card_bg_inset};'
            f' border: 1px solid {self.section_border};'
            f' border-radius: {self.border_radius};'
            f'}}'
        )

    def link_btn_style(self) -> str:
        """Flat accent text-link button (e.g. Select all / Clear). Uses the
        brightest accent-family token so it reads as a link, not body text."""
        return (
            f'QPushButton {{ border: none; background: transparent;'
            f' color: {self.accent_border}; padding: 0px; min-width: 0px; min-height: 0px; }}'
            f'QPushButton:hover {{ text-decoration: underline; }}'
            f'QPushButton:disabled {{ color: {self.text_muted}; }}'
        )

    def renderer_toggle_style(self) -> str:
        """Pill overlay for renderer toggle rows in the filter menu."""
        return (
            f'QPushButton {{'
            f' background-color: {self.button_bg};'
            f' color: {self.text_primary};'
            f' border: 1px solid {self.border_field};'
            f' border-radius: {self.radius_pill};'
            f' padding: {self.gap_sm}px {self.gap_xl - 1}px;'
            f'}}'
            f'QPushButton:hover {{'
            f' background-color: {self.button_hover};'
            f' border-color: {self.border_strong};'
            f'}}'
            f'QPushButton:checked {{'
            f' background: {self.drop_indicator};'
            f' color: {self.text_on_accent};'
            f' border: 1px solid {self.drop_indicator};'
            f' border-radius: {self.radius_pill};'
            f' padding: {self.gap_sm}px {self.gap_xl - 1}px;'
            f'}}'
        )

    def chip_style(self, font_height: int = None) -> str:
        """Filter chip pill shape. Pass font_height for HiDPI-aware padding."""
        pad_v = 2
        pad_h = max(8, int(font_height * 0.6)) if font_height else 8
        return (
            f'QPushButton {{'
            f' padding: {pad_v}px {pad_h}px;'
            f' border-radius: {self.radius_pill};'
            f' background: {self.chip_bg or self.bg_sunken};'
            f' border: 1px solid {self.border_subtle};'
            f'}}'
            f'QPushButton:hover {{'
            f' background: {self.chip_hover_bg or self.surface_elevated};'
            f' border-color: {self.border_strong};'
            f' border-radius: {self.radius_pill};'
            f'}}'
        )

    def chip_input_style(self) -> str:
        return (
            f'QLineEdit {{'
            f' background: transparent;'
            f' border: none;'
            f' border-radius: {self.border_radius};'
            f'}}'
            f'QLineEdit:hover, QLineEdit:focus {{'
            f' background: {self.chip_hover_bg or self.border_subtle};'
            f' border-radius: {self.border_radius};'
            f'}}'
        )

    def search_field_style(self) -> str:
        skinned = bool(active_theme_qss())
        base = ('' if skinned else
                f'QTextEdit {{ border: 1px solid {self.border_field}; border-radius: {self.border_radius}; }}'
                f'QTextEdit:focus {{ border: 1px solid {self.accent}; }}')
        accent = self.accent if skinned else 'palette(highlight)'
        return (base + 'QTextEdit#search_edit[searchActive="true"]:!focus {'
                f' border: 1px dashed {accent}; }}')

    def link_label_style(self) -> str:
        """Clickable inline text (breadcrumb parent segments): accent colour,
        underline on hover — muted text reads as decoration, not navigation."""
        return (f'QLabel {{ color: {self.accent}; }}'
                f' QLabel:hover {{ color: {self.accent_hover};'
                f' text-decoration: underline; }}')

    def subheader_label_style(self) -> str:
        """Bold sub-section headers within a group box."""
        return 'font-weight: bold;'

    def secondary_label_style(self) -> str:
        """Muted, slightly smaller label for low-frequency / advanced settings."""
        return f'color: {self.text_muted}; font-size: small;'

    def micro_header_style(self) -> str:
        """Faint, small colour for the inspector's quiet section micro-headers
        (uppercase + tracking come from ui_helpers.micro_hdr's font). UI_SYSTEM §19."""
        return f'color: {self.text_faint}; font-size: small;'

    def prefs_sep_style(self) -> str:
        """1px low-contrast divider line for Preferences section headers."""
        return f'background: {self.divider_subtle}; border: none;'

    def disclosure_style(self) -> str:
        """Flat arrow-only QToolButton for disclosure / collapse controls."""
        return (
            f'QToolButton {{ border: none; background: transparent; padding: 3px; border-radius: 6px; }}'
            f'QToolButton:hover {{ background: {self.collapse_handle_hover}; border-radius: 6px; }}'
        )

    def drag_target_border_style(self, selector: str) -> str:
        """2px highlight border applied to a widget during drag-over."""
        return f'{selector} {{ border: 2px solid {self.border_hover}; }}'

    def panel_bg_style(self, selector: str, bg: Optional[str]) -> str:
        """Optional Browse-surface background slot (§20) — '' when the slot is
        unset (default theme → leave Houdini's native item-view/panel bg)."""
        return f'{selector} {{ background: {bg}; }}' if bg else ''

    def tab_bar_style(self) -> str:
        """Segmented-pill tab bar matching SoulStory while reading Houdini's palette."""
        return (
            'QTabWidget::pane { border: none; background: transparent; }'
            'QTabBar { background: transparent; qproperty-drawBase: 0; }'
            'QTabBar::tab {'
            ' background: transparent;'
            f' color: {self.text_muted};'
            ' padding: 6px 14px;'
            f' border-radius: {self.radius_pill};'
            ' margin: 2px 4px;'
            ' font-weight: 500;'
            ' border: 1px solid transparent;'
            '}'
            'QTabBar::tab:hover:!selected {'
            f' color: {self.text_primary};'
            f' background: {self.surface_elevated};'
            f' border: 1px solid {self.border_subtle};'
            '}'
            'QTabBar::tab:selected {'
            f' background: {self.accent_soft};'
            f' color: {self.text_primary};'
            f' border: 1px solid {self.accent_border_soft};'
            ' font-weight: 600;'
            '}'
        )

    def toolbar_btn_style(self) -> str:
        """Compact pill toolbar buttons (Browse, Maps, View, Filter, Reload)."""
        return (
            f'QPushButton {{'
            f' background-color: {self.surface_canvas};'
            f' color: {self.text_secondary};'
            f' border: 1px solid {self.border_subtle};'
            f' border-radius: {self.radius_pill};'
            ' padding: 0px 12px;'
            '}'
            f'QPushButton[iconOnly="true"] {{'
            ' padding: 0px;'
            ' min-width: 0px;'
            ' min-height: 0px;'
            f' border-radius: {self.radius_md};'
            '}'
            f'QPushButton:hover {{'
            f' background-color: {self.surface_hover};'
            f' border-color: {self.border_strong};'
            f' color: {self.text_primary};'
            '}'
            f'QPushButton:pressed {{'
            f' background-color: {self.button_pressed};'
            f'}}'
            f'QPushButton:checked {{'
            f' background-color: {self.accent_soft};'
            f' border-color: {self.accent_border_soft};'
            f' color: {self.text_primary};'
            ' font-weight: 600;'
            '}'
        )

    def panel_chrome_qss(self) -> str:
        """Compiled root chrome QSS: slim scrollbars, custom slider, crisp text inputs."""
        return (
            f'QWidget#SoulAssetBrowserPanel, QWidget#SoulBrowserContent, QDialog#SoulThemedDialog {{'
            f' background-color: {self.window_bg};'
            f' color: {self.text_primary};'
            f'}}'
            'QScrollBar:vertical {'
            ' background: transparent;'
            ' width: 7px;'
            ' margin: 2px 0px;'
            '}'
            'QScrollBar::handle:vertical {'
            f' background: {self.border_subtle};'
            ' min-height: 24px;'
            ' border-radius: 3px;'
            '}'
            'QScrollBar::handle:vertical:hover {'
            f' background: {self.border_strong};'
            '}'
            'QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,'
            'QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {'
            ' background: transparent;'
            ' height: 0px;'
            '}'
            'QScrollBar:horizontal {'
            ' background: transparent;'
            ' height: 7px;'
            ' margin: 0px 2px;'
            '}'
            'QScrollBar::handle:horizontal {'
            f' background: {self.border_subtle};'
            ' min-width: 24px;'
            ' border-radius: 3px;'
            '}'
            'QScrollBar::handle:horizontal:hover {'
            f' background: {self.border_strong};'
            '}'
            'QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,'
            'QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {'
            ' background: transparent;'
            ' width: 0px;'
            '}'
            'QSlider::groove:horizontal {'
            ' height: 4px;'
            f' background: {self.border_strong};'
            ' border-radius: 2px;'
            '}'
            'QSlider::sub-page:horizontal {'
            f' background: {self.accent};'
            ' border-radius: 2px;'
            '}'
            'QSlider::handle:horizontal {'
            f' background: {self.accent};'
            f' border: 1px solid {self.surface_panel};'
            ' width: 12px;'
            ' height: 12px;'
            ' margin: -4px 0;'
            ' border-radius: 6px;'
            '}'
            'QSlider::handle:horizontal:hover {'
            f' background: {self.accent_hover};'
            '}'
            'QScrollArea {'
            ' background: transparent;'
            ' border: none;'
            '}'
            'QScrollArea > QWidget > QWidget {'
            ' background: transparent;'
            '}'
            'QLineEdit {'
            f' border: 1px solid {self.border_field};'
            f' border-radius: {self.radius_md};'
            f' background-color: {self.surface_canvas};'
            f' color: {self.text_primary};'
            ' padding: 4px 10px;'
            ' min-height: 18px;'
            '}'
            'QLineEdit:focus {'
            f' border: 1px solid {self.accent};'
            '}'
            'QPushButton {'
            f' background-color: {self.button_bg};'
            f' color: {self.text_primary};'
            f' border: 1px solid {self.border_field};'
            f' border-radius: {self.radius_pill};'
            ' padding: 5px 14px;'
            ' min-height: 16px;'
            '}'
            'QPushButton[iconOnly="true"] {'
            ' padding: 0px;'
            ' min-width: 0px;'
            ' min-height: 0px;'
            f' border-radius: {self.radius_md};'
            '}'
            'QPushButton:hover {'
            f' background-color: {self.button_hover};'
            f' border-color: {self.border_strong};'
            f' color: {self.text_primary};'
            '}'
            'QPushButton:pressed {'
            f' background-color: {self.button_pressed};'
            f' border-color: {self.border_field};'
            '}'
            'QPushButton:checked {'
            f' background-color: {self.accent_soft};'
            f' color: {self.text_primary};'
            f' border-color: {self.accent_border_soft};'
            ' font-weight: 600;'
            '}'
            'QPushButton:disabled {'
            f' color: {self.text_disabled};'
            f' background-color: {self.button_bg};'
            f' border-color: {self.border_field};'
            '}'
            'QPushButton:focus {'
            f' border-color: {self.accent};'
            '}'
        )

    def secondary_btn_style(self, font_height: int = None) -> str:
        """Sleek pill secondary button matching Houdini theme and SoulStory surfaces."""
        pad = max(5, int(font_height * 0.35)) if font_height else 5
        return (
            f'QPushButton {{'
            f' background-color: {self.button_bg};'
            f' color: {self.text_primary};'
            f' border: 1px solid {self.border_field};'
            f' border-radius: {self.radius_pill};'
            f' padding: {pad}px 14px;'
            ' min-height: 16px;'
            f'}}'
            f'QPushButton[iconOnly="true"] {{'
            ' padding: 0px;'
            ' min-width: 0px;'
            ' min-height: 0px;'
            f' border-radius: {self.radius_md};'
            f'}}'
            f'QPushButton:hover {{'
            f' background-color: {self.button_hover};'
            f' border-color: {self.border_strong};'
            f' color: {self.text_primary};'
            f'}}'
            f'QPushButton:pressed {{'
            f' background-color: {self.button_pressed};'
            f' border-color: {self.border_field};'
            f'}}'
            f'QPushButton:checked {{'
            f' background-color: {self.accent_soft};'
            f' color: {self.text_primary};'
            f' border-color: {self.accent_border_soft};'
            f' font-weight: 600;'
            f'}}'
            f'QPushButton:disabled {{'
            f' color: {self.text_disabled};'
            f' background-color: {self.button_bg};'
            f' border-color: {self.border_field};'
            f'}}'
        )

    def checkbox_style(self) -> str:
        """Modern checkbox matching SoulShot."""
        return (
            f'QCheckBox {{ background: transparent; spacing: 6px; color: {self.text_secondary}; }}'
            f'QCheckBox::indicator {{'
            f' width: 14px; height: 14px;'
            f' border-radius: 3px;'
            f' border: 1px solid {self.border_field};'
            f' background-color: {self.input_bg};'
            f'}}'
            f'QCheckBox::indicator:hover {{ border-color: {self.border_hover}; }}'
            f'QCheckBox::indicator:checked {{'
            f' background-color: {self.accent};'
            f' border-color: {self.accent};'
            f'}}'
        )

    def prefs_tab_pane_style(self) -> str:
        return self.tab_bar_style()

    def popup_menu_style(self, font_height: int = None) -> str:
        """Compact themed popup menu used for cursor-positioned map pickers."""
        pad_v = max(4, int(font_height * 0.35)) if font_height else 5
        pad_h = max(12, int(font_height * 0.9)) if font_height else 14
        return (
            f'QMenu {{'
            f' background-color: {self.popup_bg};'
            f' color: {self.text_primary};'
            f' border: 1px solid {self.border_strong};'
            f' border-radius: {self.radius_lg};'
            f' padding: 4px;'
            f'}}'
            f'QMenu::item {{'
            f' padding: {pad_v}px {pad_h}px;'
            f' border-radius: {self.radius_sm};'
            f' background: transparent;'
            f'}}'
            f'QMenu::item:selected {{'
            f' background-color: {self.menu_hover_bg};'
            f' color: {self.text_on_accent};'
            f' font-weight: bold;'
            f'}}'
            f'QMenu::separator {{'
            f' height: 1px;'
            f' background: {self.divider_subtle};'
            f' margin: 4px 6px;'
            f'}}'
        )

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def reset_to_defaults(self, derive_native: bool = True):
        """Reset every field to the dataclass default (palette-derived on
        H22+). Call this before loading a sparser theme JSON so prior
        overrides don't linger. Pass derive_native=False for a skin: the
        derivation targets tokens a skin declares only partially, so on a
        light host its undeclared rows/washes would come back light."""
        defaults = Theme()
        for f in fields(defaults):   # iterate defaults so new fields are included
            setattr(self, f.name, getattr(defaults, f.name))
        self._last_native_fingerprint = None
        if derive_native:
            _derive_native_tokens(self)

    def load(self, path: str):
        """Override tokens in-place from a JSON file. Unknown keys are ignored."""
        if not os.path.isfile(path):
            return
        try:
            with open(path, 'r', encoding='utf-8') as fh:
                data = json.load(fh)
            valid = {f.name for f in fields(self)}
            for key, value in data.items():
                if key in valid and isinstance(value, (str, int)):
                    setattr(self, key, value)
            # A skin that recolors its accent predates text_on_accent — its
            # on-accent text was text_on_dark, not the palette-derived value.
            if 'accent' in data and 'text_on_accent' not in data:
                self.text_on_accent = self.text_on_dark
        except Exception:
            pass

    def save(self, path: str):
        """Persist current tokens to a JSON file."""
        with open(path, 'w', encoding='utf-8') as fh:
            json.dump(asdict(self), fh, indent=2)


def _new_ui_active() -> bool:
    """True on the H22+ new UI skin (user-editable themes, left-side combo
    arrows, no popup-gradient bug). H22 can still run the deprecated old skin
    (general.newui.val = 0), where every pre-22 trap still applies."""
    try:
        import hou
        if hou.applicationVersion()[0] < 22:
            return False
        try:
            return hou.getPreference('general.newui.val') != '0'
        except Exception:
            return True
    except Exception:
        return True


def _native_chrome() -> bool:
    """True when the default theme should leave chrome fully native: new UI
    skin and no skin qss active."""
    return _new_ui_active() and not active_theme_qss()


def _srgb_channel(v: int) -> float:
    c = v / 255.0
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def _rel_luminance(c) -> float:
    return (
        0.2126 * _srgb_channel(c.red())
        + 0.7152 * _srgb_channel(c.green())
        + 0.0722 * _srgb_channel(c.blue())
    )


def _contrast_ratio(c1, c2) -> float:
    l1 = _rel_luminance(c1)
    l2 = _rel_luminance(c2)
    hi, lo = (l1, l2) if l1 >= l2 else (l2, l1)
    return (hi + 0.05) / (lo + 0.05)


def _blend_over(fg, bg):
    a = fg.alphaF()
    inv = 1.0 - a
    return type(bg)(
        int(round(fg.red() * a + bg.red() * inv)),
        int(round(fg.green() * a + bg.green() * inv)),
        int(round(fg.blue() * a + bg.blue() * inv)),
        255,
    )


def _pick_contrast_text(preferred, bg_or_bgs, min_ratio: float = 4.5,
                        light_hex: str = '#f2f4f8', dark_hex: str = '#111318') -> str:
    bgs = list(bg_or_bgs) if isinstance(bg_or_bgs, (list, tuple)) else [bg_or_bgs]
    bgs = [b for b in bgs if b is not None and b.isValid()]
    if not bgs:
        return preferred.name() if preferred is not None and preferred.isValid() else light_hex
    if preferred is not None and preferred.isValid():
        if min(_contrast_ratio(preferred, b) for b in bgs) >= min_ratio:
            return preferred.name()
    qcolor_cls = type(bgs[0])
    light_c = qcolor_cls(light_hex)
    dark_c = qcolor_cls(dark_hex)
    light_min = min(_contrast_ratio(light_c, b) for b in bgs)
    dark_min = min(_contrast_ratio(dark_c, b) for b in bgs)
    return light_hex if light_min >= dark_min else dark_hex


def _mix_with_min_contrast(fg, bg_or_bgs, alpha: float, min_ratio: float) -> str:
    bgs = list(bg_or_bgs) if isinstance(bg_or_bgs, (list, tuple)) else [bg_or_bgs]
    bgs = [b for b in bgs if b is not None and b.isValid()]
    if not bgs:
        return fg.name()
    qcolor_cls = type(fg)
    a = alpha
    while a <= 1.0:
        cand = _blend_over(qcolor_cls(fg.red(), fg.green(), fg.blue(), int(round(a * 255))), bgs[0])
        if min(_contrast_ratio(cand, b) for b in bgs) >= min_ratio:
            return cand.name()
        a += 0.1
    return fg.name()


def _derive_native_tokens(t: 'Theme') -> None:
    """Retarget theme tokens to the live Qt palette. The new UI's themes are
    user-editable at runtime (Edit > Color Theme); this derives colors from the
    live application palette so that the addon dynamically matches Houdini 22."""
    if not _new_ui_active():
        return
    try:
        from PySide6.QtWidgets import QApplication
        from PySide6.QtGui import QPalette, QColor
    except ImportError:
        try:
            from PySide2.QtWidgets import QApplication
            from PySide2.QtGui import QPalette, QColor
        except ImportError:
            return
    app = QApplication.instance()
    if app is None:
        return
    pal = app.palette()
    try:
        from hutil.qt.pluto import themes as _pluto_themes
        mgr = _pluto_themes.globalThemeManager()
        if mgr and getattr(mgr, 'appTheme', None):
            p_pal = mgr.appTheme.palette()
            if p_pal and p_pal.color(getattr(QPalette.ColorRole, 'Window', QPalette.Window)).isValid():
                pal = p_pal
    except Exception:
        pass
    try:
        import hou
        if hasattr(hou, 'qt') and hasattr(hou.qt, 'mainWindow'):
            mw = hou.qt.mainWindow()
            win_color = pal.color(getattr(QPalette.ColorRole, 'Window', QPalette.Window))
            if mw is not None and not win_color.isValid():
                pal = mw.palette()
    except Exception:
        pass

    try:
        from hutil.qt.pluto import themes as _pluto_themes
        mgr = _pluto_themes.globalThemeManager()
        hl = getattr(getattr(mgr, 'appTheme', None), 'highlight', None)
        if not hl or not isinstance(hl, QColor) or not hl.isValid():
            accent_role = getattr(QPalette.ColorRole, 'Accent', None)
            hl = pal.color(accent_role) if accent_role is not None else pal.color(QPalette.ColorRole.Highlight)
        if not hl.isValid() or hl.name() in ('#000000', '#ffffff'):
            hl = pal.color(QPalette.ColorRole.Highlight)
    except Exception:
        hl = pal.color(QPalette.ColorRole.Highlight)
    base = pal.color(QPalette.ColorRole.Base)
    win = pal.color(QPalette.ColorRole.Window)
    btn = pal.color(QPalette.ColorRole.Button)
    text = pal.color(QPalette.ColorRole.Text)
    win_text = pal.color(QPalette.ColorRole.WindowText)
    shadow = pal.color(QPalette.ColorRole.Shadow)

    fingerprint = (win.rgba(), base.rgba(), btn.rgba(), hl.rgba(), text.rgba(), win_text.rgba(), shadow.rgba())
    if fingerprint == getattr(t, '_last_native_fingerprint', None):
        return
    t._last_native_fingerprint = fingerprint

    is_light = win.lightnessF() > 0.5

    t.window_bg        = win.name()
    t.input_bg         = base.name()
    t.surface_canvas   = win.darker(118).name() if not is_light else win.darker(105).name()
    t.surface_panel    = win.name()
    t.surface_elevated = (
        btn.name() if ((not is_light and btn.lightnessF() > win.lightnessF())
                       or (is_light and btn.lightnessF() < win.lightnessF()))
        else (win.lighter(116).name() if not is_light else win.darker(108).name())
    )
    elev_c = QColor(t.surface_elevated)
    t.surface_hover    = elev_c.darker(106).name() if is_light else elev_c.lighter(110).name()
    t.surface_top_edge = 'rgba(255, 255, 255, 90)' if is_light else 'rgba(255, 255, 255, 20)'
    t.button_bg        = btn.name()
    t.button_hover     = btn.lighter(115).name() if not is_light else btn.darker(108).name()
    t.button_pressed   = btn.darker(115).name() if not is_light else btn.darker(118).name()
    t.text_primary     = _pick_contrast_text(text, (panel_c := QColor(t.surface_panel), canvas_c := QColor(t.surface_canvas)), 4.5)
    t.text_secondary   = _pick_contrast_text(win_text, (panel_c, canvas_c), 4.5)
    t.contrast_pill_bg    = t.text_primary
    t.contrast_pill_fg    = _pick_contrast_text(canvas_c, QColor(t.text_primary), 7.0, light_hex='#ffffff', dark_hex='#090909')
    t.contrast_pill_hover = _blend_over(QColor(panel_c.red(), panel_c.green(), panel_c.blue(), 36), QColor(t.text_primary)).name()
    t.border_subtle    = 'rgba(255, 255, 255, 24)' if not is_light else 'rgba(0, 0, 0, 28)'
    t.border_strong    = 'rgba(255, 255, 255, 48)' if not is_light else 'rgba(0, 0, 0, 56)'
    t.border_field     = t.border_subtle
    t.border_field_hover = t.border_strong
    t.border_hover     = hl.name() if hl.isValid() else (win.lighter(130).name() if not is_light else win.darker(160).name())
    t.bg_sunken        = t.surface_canvas

    hl_c = hl if hl.isValid() else QColor('#ea8200')
    hl_name = hl_c.name()
    soft_alpha = 72 if not is_light else 56
    border_soft_alpha = 155 if not is_light else 140
    t.accent             = hl_name
    t.accent_hover       = hl_c.lighter(112).name()
    t.accent_pressed     = hl_c.darker(125).name()
    t.accent_border      = hl_c.lighter(125).name()
    t.accent_disabled    = hl_c.darker(190).name()
    t.accent_soft        = f'rgba({hl_c.red()}, {hl_c.green()}, {hl_c.blue()}, {soft_alpha})'
    t.accent_border_soft = f'rgba({hl_c.red()}, {hl_c.green()}, {hl_c.blue()}, {border_soft_alpha})'

    hl_text_pref = pal.color(QPalette.ColorRole.HighlightedText)
    t.text_on_accent = _pick_contrast_text(hl_text_pref, hl_c, 4.5, light_hex='#ffffff', dark_hex='#111318')
    accent_soft_comp = _blend_over(QColor(hl_c.red(), hl_c.green(), hl_c.blue(), soft_alpha), canvas_c)
    t.text_on_accent_soft = _pick_contrast_text(QColor(t.text_primary), accent_soft_comp, 4.5, light_hex='#f2f4f8', dark_hex='#111318')

    t.drop_indicator  = hl_name
    t.drop_indicator_drag_bg = f'rgba({hl_c.red()}, {hl_c.green()}, {hl_c.blue()}, 56)'
    t.menu_hover_bg     = hl_name
    t.menu_selected_bg  = hl_name
    t.table_row_selected = hl_name
    t.popup_bg        = base.name()
    t.menu_header_bg  = win.darker(110).name() if not is_light else win.lighter(105).name()
    t.houdini_orange  = hl_name

    primary_c = QColor(t.text_primary)
    dis_pref = pal.color(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text)
    t.text_muted       = _mix_with_min_contrast(primary_c, (panel_c, canvas_c), 0.70, 4.5)
    t.text_faint       = _mix_with_min_contrast(primary_c, (panel_c, canvas_c), 0.50, 2.5)
    t.text_placeholder = _mix_with_min_contrast(primary_c, canvas_c, 0.50, 2.5)
    t.text_disabled    = _pick_contrast_text(dis_pref, panel_c, 2.2) if not is_light else dis_pref.name()

    if is_light:
        t.icon_fallback_fg = t.text_muted
        t.table_row_bg     = 'rgba(0, 0, 0, 14)'
        t.table_alt_row_bg = 'rgba(0, 0, 0, 32)'
        t.card_bg          = t.surface_panel
        t.card_bg_inset    = t.surface_canvas
        t.table_row_hover  = 'rgba(0, 0, 0, 24)'
        t.table_column_divider = 'rgba(0, 0, 0, 36)'
        t.nav_group_divider    = 'rgba(0, 0, 0, 90)'
        t.section_border       = t.border_subtle
        t.tab_selected_bg      = t.button_bg
        t.tab_hover_bg         = t.button_hover
    else:
        t.icon_fallback_fg = t.text_primary
        t.table_row_bg     = 'rgba(0, 0, 0, 18)'
        t.table_alt_row_bg = 'rgba(0, 0, 0, 48)'
        t.card_bg          = t.surface_panel
        t.card_bg_inset    = t.surface_canvas
        t.table_row_hover  = 'rgba(255, 255, 255, 10)'
        t.table_column_divider = 'rgba(255, 255, 255, 10)'
        t.nav_group_divider    = 'rgba(255, 255, 255, 34)'
        t.section_border       = t.border_subtle
        t.tab_selected_bg      = t.button_bg
        t.tab_hover_bg         = t.button_hover

    t.chip_bg = t.bg_sunken
    t.chip_hover_bg = t.border_subtle


# Houdini's panel hot-reload sometimes loads this module twice in one process
# (different sys.modules entries reachable via different import paths). To keep
# every importer pointing at THE SAME singleton — so a `theme.load()` call from
# main_panel is visible to preview_panel — store the instance on `builtins`.
# builtins is genuinely process-wide; module-level globals are not.
import builtins as _bi
_KEY = '_SoulAssetBrowser_theme_singleton'
if not hasattr(_bi, _KEY):
    _fresh = Theme()
    _derive_native_tokens(_fresh)
    setattr(_bi, _KEY, _fresh)
else:
    # Propagate any new default fields and update the class reference so that
    # method changes (e.g. chip_style) take effect after a hot-reload without
    # losing user-overridden field values.
    _existing = getattr(_bi, _KEY)
    _defaults = Theme()
    _added = False
    for _f in fields(_defaults):
        if not hasattr(_existing, _f.name):
            setattr(_existing, _f.name, getattr(_defaults, _f.name))
            _added = True
    _existing.__class__ = Theme
    if _added:
        _existing._last_native_fingerprint = None
        _derive_native_tokens(_existing)
theme: Theme = getattr(_bi, _KEY)

_QSS_KEY = '_SoulAssetBrowser_active_qss'


def active_theme_qss() -> str:
    """Compiled panel-root QSS for the active theme bundle ('' for default / a
    bundle that ships none). main_panel._apply_theme caches it here so standalone
    top-level dialogs (Relink, Collect) — which the panel QSS can't cascade into —
    can inherit the skin chrome without a reference to the running panel."""
    return getattr(_bi, _QSS_KEY, '')


def set_active_theme_qss(qss: str) -> None:
    setattr(_bi, _QSS_KEY, qss)

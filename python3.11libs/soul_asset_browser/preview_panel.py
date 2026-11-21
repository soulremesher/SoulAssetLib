try:
    from PySide6.QtWidgets import (
        QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QPushButton,
        QComboBox, QCheckBox, QSizePolicy, QListWidget, QListWidgetItem, QMenu, QAbstractItemView,
        QInputDialog, QFrame, QDoubleSpinBox, QSpinBox, QSlider, QLineEdit, QColorDialog
    )
    from PySide6.QtGui import QPixmap, QPainter, QImage, QImageReader, QColor
    from PySide6.QtCore import Qt, Signal, QEvent, QTimer
    _PYSIDE6 = True
except ImportError:
    from PySide2.QtWidgets import (
        QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QPushButton,
        QComboBox, QCheckBox, QSizePolicy, QListWidget, QListWidgetItem, QMenu, QAbstractItemView,
        QInputDialog, QFrame, QDoubleSpinBox, QSpinBox, QSlider, QLineEdit, QColorDialog
    )
    from PySide2.QtGui import QPixmap, QPainter, QImage, QImageReader, QColor
    from PySide2.QtCore import Qt, Signal, QEvent, QTimer
    _PYSIDE6 = False

import os
import re
import sys
import threading
from typing import Optional
from .libraries.base import AssetEntry, is_writable_library
from .fs_utils import format_size
from .instance_methods import DEFAULT, ITEMS, SCATTER_INSTANCES, VALUES
from .palette_interp import DEFAULT as DEFAULT_PALETTE_INTERP, ITEMS as PALETTE_INTERP_ITEMS
from .theme import theme
from .ui_widgets import FitComboBox
from .ui_helpers import micro_hdr, sep, scaled_font
from soul_ui_theme import section_card_style, status_text_style, theme_qcolor

_ALIGN_CENTER = Qt.AlignmentFlag.AlignCenter if _PYSIDE6 else Qt.AlignCenter
_ALIGN_LEFT   = Qt.AlignmentFlag.AlignLeft   if _PYSIDE6 else Qt.AlignLeft
_ALIGN_TOP    = Qt.AlignmentFlag.AlignTop    if _PYSIDE6 else Qt.AlignTop
_KEEP_ASPECT  = Qt.AspectRatioMode.KeepAspectRatio        if _PYSIDE6 else Qt.KeepAspectRatio
_SMOOTH       = Qt.TransformationMode.SmoothTransformation if _PYSIDE6 else Qt.SmoothTransformation
_NO_TEXT      = Qt.TextInteractionFlag.NoTextInteraction if _PYSIDE6 else Qt.NoTextInteraction
_PLAIN_TEXT   = Qt.TextFormat.PlainText if _PYSIDE6 else Qt.PlainText
_SCROLL_AS_NEEDED = Qt.ScrollBarPolicy.ScrollBarAsNeeded if _PYSIDE6 else Qt.ScrollBarAsNeeded
_SCROLL_ALWAYS_ON = Qt.ScrollBarPolicy.ScrollBarAlwaysOn if _PYSIDE6 else Qt.ScrollBarAlwaysOn
_SP_IGN       = QSizePolicy.Policy.Ignored if _PYSIDE6 else QSizePolicy.Ignored
_SP_PREF      = QSizePolicy.Policy.Preferred if _PYSIDE6 else QSizePolicy.Preferred
_SP_EXP       = QSizePolicy.Policy.Expanding if _PYSIDE6 else QSizePolicy.Expanding
_POINTING_HAND = Qt.CursorShape.PointingHandCursor if _PYSIDE6 else Qt.PointingHandCursor
_MAX_INSPECTOR_TAGS = 6
_DOT = '●  '   # status-line bullet; takes the label's status colour (UI_SYSTEM §12)

_TEXT_INSET     = theme.gap_sm


def _entry_is_abc_sequence(entry) -> bool:
    """A numbered `.abc` sequence (many single-frame archives) can't be
    Create-Instances retimed at usable speed — each per-instance offset needs
    its own archive open (unlike bgeo). Instancing is disabled for these."""
    if not entry.metadata.get('is_sequence'):
        return False
    return os.path.splitext(entry.metadata.get('file', ''))[1].lower() == '.abc'


class _TagPillWidget(QFrame):
    clicked = Signal(str)
    remove_requested = Signal(str)
    edit_requested = Signal()
    add_requested = Signal()

    def __init__(self, tag: str, parent=None):
        super().__init__(parent)
        self.tag = tag
        self.setFrameShape(QFrame.Shape.NoFrame if _PYSIDE6 else QFrame.NoFrame)
        self._refresh_style()

        layout = QHBoxLayout(self)
        layout.setContentsMargins(theme.gap_sm, 1, 3, 1)
        layout.setSpacing(2)

        self._btn_text = QPushButton(tag)
        self._btn_text.setCursor(_POINTING_HAND)
        self._btn_text.setFlat(True)
        self._btn_text.setToolTip(f"Filter by tag: {tag}")
        self._btn_text.setStyleSheet('QPushButton { border: none; background: transparent; padding: 0px 2px; text-align: left; }')
        self._btn_text.clicked.connect(lambda: self.clicked.emit(self.tag))
        layout.addWidget(self._btn_text)

        self._btn_remove = QPushButton('×')
        self._btn_remove.setCursor(_POINTING_HAND)
        self._btn_remove.setFlat(True)
        self._btn_remove.setFixedSize(14, 14)
        self._btn_remove.setToolTip(f"Remove tag '{tag}'")
        self._btn_remove.setStyleSheet(
            f'QPushButton {{ border: none; background: transparent; color: {theme.text_muted}; font-size: 11px; font-weight: bold; padding: 0px; }}'
            f'QPushButton:hover {{ color: {theme.status_error}; }}'
        )
        self._btn_remove.clicked.connect(lambda: self.remove_requested.emit(self.tag))
        layout.addWidget(self._btn_remove)

        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu if _PYSIDE6 else Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_context_menu)

    def _refresh_style(self):
        bg = theme.chip_bg or theme.bg_sunken
        border = theme.border_subtle
        self.setStyleSheet(
            f'QFrame {{'
            f' background: {bg};'
            f' border: 1px solid {border};'
            f' border-radius: {theme.chip_radius}px;'
            f'}}'
            f'QFrame:hover {{'
            f' border-color: {theme.border_hover};'
            f'}}'
        )

    def _show_context_menu(self, pos):
        menu = QMenu(self)
        menu.addAction(f"Filter by '{self.tag}'", lambda: self.clicked.emit(self.tag))
        menu.addAction(f"Remove '{self.tag}'", lambda: self.remove_requested.emit(self.tag))
        menu.addSeparator()
        menu.addAction("Edit All Tags...", lambda: self.edit_requested.emit())
        menu.addAction("Add Tag...", lambda: self.add_requested.emit())
        menu.exec_(self.mapToGlobal(pos))


class PreviewPanel(QWidget):

    load_requested = Signal(object)           # emits AssetEntry
    material_load_requested = Signal(object)  # emits AssetEntry
    tag_clicked = Signal(str)
    tag_mutation_requested = Signal(object, list, bool)  # emits (entry, [tags], remove: bool)
    variant_deleted = Signal(object, list)    # emits (entry, [deleted_paths])
    sbsar_edit_requested = Signal(object)     # emits AssetEntry -> opens SbsarEditorDialog
    sbsar_bake_requested = Signal(object, dict)  # emits (entry, bake_options)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rescale_timer = QTimer(self)
        self._rescale_timer.setSingleShot(True)
        self._rescale_timer.timeout.connect(self._rescale_thumbnail)
        self._rescale_followup_timer = QTimer(self)
        self._rescale_followup_timer.setSingleShot(True)
        self._rescale_followup_timer.timeout.connect(self._rescale_timer.start)
        self.setSizePolicy(_SP_EXP, _SP_PREF)
        self._current_entry: Optional[AssetEntry] = None
        # callable returning the grid's LIVE selection — a snapshot goes stale
        # on Ctrl+A and gets wiped by refresh-style set_entry calls
        self._selection_provider = None
        self._prefetch: Optional[tuple] = None
        self._prefetch_on = False
        self._pull_text: Optional[str] = None
        self._thumb_pixmap: Optional[QPixmap] = None
        self._renderer_name: str = ''
        self._prefer_mtlx_builder: bool = False
        self._thumbnail_side: int = 0
        self._display_name: str = ''
        self._scrollbar_locked: bool = False
        self._lock_size = None
        self._action_spacer_index: int = -1
        self._action_spacer_stretch: int = -1
        self._content_width_widgets: list = []
        self._section_dividers: list = []   # sep() hairlines — restyled on theme switch
        self._usd_info_cache: dict = {}     # (path, mtime) -> structural rows; reselecting an asset is free
        self._sbsar_default_maps: list = [
            'basecolor', 'normal', 'roughness', 'metalness',
            'displacement', 'ao', 'arm', 'opacity', 'emissive',
        ]
        self._watched_resize_widgets: set = set()
        self._uv_mode_default: str = 'uv'
        self._thumb_cache_root: str = ''
        # Mirrors AssetLoader._usd_cache_to_hip — set by the main panel on
        # preference change. Used by cache-existence checks so the info
        # label and LOP Import combo state reflect $HIP caches when the
        # pref is on.
        self._usd_cache_to_hip: bool = False
        self._usd_renderer_suffix: bool = True
        # Session-wide sticky default: stamped onto
        # every entry shown, not remembered per-entry.
        self._default_create_instances: bool = False
        self._default_single_usd_node: bool = True
        self._default_instance_method: str = DEFAULT
        self._default_palette_interp: str = DEFAULT_PALETTE_INTERP
        self._scatter_instances_available: bool = False
        self._build_ui()

    def refresh_cache_state(self):
        if self._current_entry is not None:
            self._refresh_lop_import_combo(self._current_entry)
            self._refresh_usd_section(self._current_entry)
            # the kit picker is bake-derived too: pack_card_paths is empty until
            # the pack USD exists, so a bake that just landed must re-show it
            self._refresh_pack_models_row(self._current_entry)

    def _on_lop_combo_popup(self):
        self.refresh_cache_state()
        self._lop_import_combo_showPopup()

    def set_usd_renderer_suffix(self, value: bool):
        self._usd_renderer_suffix = bool(value)
        if self._current_entry is not None:
            self._populate_info_grid(self._current_entry)
            self._refresh_usd_section(self._current_entry)
            self._refresh_lop_import_combo(self._current_entry)

    def set_usd_cache_to_hip(self, value: bool):
        self._usd_cache_to_hip = bool(value)
        if self._current_entry is not None:
            self._populate_info_grid(self._current_entry)
            self._refresh_usd_section(self._current_entry)
            self._refresh_lop_import_combo(self._current_entry)

    def set_prefer_mtlx_builder(self, value: bool):
        self._prefer_mtlx_builder = bool(value)
        if self._current_entry is not None:
            self._populate_info_grid(self._current_entry)
            self.refresh_cache_state()

    def _cache_renderer(self) -> str:
        return 'MaterialX' if self._prefer_mtlx_builder else self._renderer_name

    def set_default_lod(self, mode: str):
        self._default_lod = mode or 'lod0'

    def set_default_create_instances(self, value: bool):
        self._default_create_instances = bool(value)
        if self._current_entry is not None:
            self._refresh_instances_check(self._current_entry)

    def set_default_single_usd_node(self, value: bool):
        self._default_single_usd_node = bool(value)
        self._quiet_check(self._single_usd_node_check, self._default_single_usd_node)

    def single_usd_node_checked(self) -> bool:
        return self._default_single_usd_node

    def set_instance_method_options(self, scatter_available: bool,
                                    default_method: str):
        self._scatter_instances_available = bool(scatter_available)
        self._default_instance_method = (
            default_method if default_method in VALUES else DEFAULT)
        if self._current_entry is not None:
            self._refresh_instance_method_combo(self._current_entry)
            self._refresh_lop_import_combo(self._current_entry)

    def _cache_root(self, fallback_dir: str) -> str:
        from .asset_loader import cache_root
        return cache_root(fallback_dir, self._usd_cache_to_hip)

    def _candidate_cache_roots(self, src_dir: str) -> list:
        from .asset_loader import candidate_cache_roots
        return candidate_cache_roots(src_dir, self._usd_cache_to_hip)

    def _section(self, layout, text):
        """Borderless 'quiet section' (UI_SYSTEM §19): a hairline divider + an
        uppercase tracked micro-header, content sitting directly on the panel —
        no bordered card. Mirrors the Browse-tree quiet hierarchy (§18). Returns
        a self-contained wrapper so a section (e.g. USD) can be hidden whole."""
        wrap = QWidget()
        wl = QVBoxLayout(wrap)
        wl.setContentsMargins(0, 0, 0, 0)
        wl.setSpacing(theme.gap_xs)
        divider = sep()
        wl.addWidget(divider)
        self._section_dividers.append(divider)
        header = micro_hdr(text)
        header.setContentsMargins(_TEXT_INSET, 0, _TEXT_INSET, 0)
        header.setSizePolicy(_SP_IGN, _SP_PREF)
        wl.addWidget(header)
        wl.addSpacing(theme.gap_xs)
        content = QWidget()
        inner = QVBoxLayout(content)
        inner.setContentsMargins(_TEXT_INSET, 0, _TEXT_INSET, 0)
        inner.setSpacing(theme.gap_sm)
        wl.addWidget(content)
        layout.addWidget(wrap, alignment=_ALIGN_CENTER)
        self._content_width_widgets.append(wrap)
        return wrap, header, content, inner

    def _grid_field(self, widget):
        """Combo sized to fill its settings-grid value column."""
        widget.setMinimumWidth(0)
        widget.setSizePolicy(_SP_EXP, _SP_PREF)

    def _content_width(self) -> int:
        width = self.width()
        scroll = self._scroll_area()
        if scroll is not None:
            width = scroll.viewport().width()
            return max(theme.preview_thumb_min, width - 2 * theme.panel_margin)
        else:
            widget = self.parentWidget()
            while widget is not None:
                width = widget.width()
                widget = widget.parentWidget()
        return max(theme.preview_thumb_min, width - 2 * theme.panel_margin)

    def _scroll_area(self):
        widget = self.parentWidget()
        while widget is not None:
            viewport = getattr(widget, 'viewport', None)
            vertical = getattr(widget, 'verticalScrollBar', None)
            if callable(viewport) and callable(vertical):
                return widget
            widget = widget.parentWidget()
        return None

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.panel_margin, theme.panel_margin, theme.panel_margin, theme.panel_margin)
        layout.setSpacing(theme.gap_lg)
        self.setStyleSheet(section_card_style(theme))

        # Preview — header-less; the thumbnail, title and meta line move as one block.
        self._preview_block = QWidget()
        preview_layout = QVBoxLayout(self._preview_block)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        preview_layout.setSpacing(theme.gap_sm)
        layout.addWidget(self._preview_block, alignment=_ALIGN_CENTER)

        self._thumbnail = QLabel()
        self._thumbnail.setMinimumSize(theme.preview_thumb_min, theme.preview_thumb_min)
        self._thumbnail.setAlignment(_ALIGN_CENTER)
        self._thumbnail.setStyleSheet(theme.thumbnail_style())
        self._thumbnail.setText('No asset selected.')
        preview_layout.addWidget(self._thumbnail, alignment=_ALIGN_CENTER)
        preview_layout.addSpacing(theme.gap_sm)

        self._name_label = QLabel('')
        self._name_label.setWordWrap(True)
        self._name_label.setTextInteractionFlags(_NO_TEXT)
        self._name_label.setTextFormat(_PLAIN_TEXT)
        self._name_label.setSizePolicy(_SP_IGN, _SP_PREF)
        self._name_label.setContentsMargins(_TEXT_INSET, 0, _TEXT_INSET, 0)
        # Title size — scaled metric-aware via ui_helpers (UI_SYSTEM §6/§19).
        name_font = scaled_font(self._name_label.font(), theme.preview_name_scale)
        name_font.setBold(True)
        self._name_label.setFont(name_font)
        preview_layout.addWidget(self._name_label)
        self._content_width_widgets.append(self._preview_block)
        self._content_width_widgets.append(self._name_label)

        # Asset Info — quiet section; meta line, sync status, an aligned key/value grid, tags.
        _, self._info_header, _, info_inner = self._section(layout, 'Asset Info')

        # Meta line — type · format · size (muted), heads the Asset Info block.
        self._meta_label = QLabel('')
        self._meta_label.setWordWrap(True)
        self._meta_label.setSizePolicy(_SP_IGN, _SP_PREF)
        self._meta_label.setStyleSheet(theme.muted_label_style())
        info_inner.addWidget(self._meta_label)

        self._sync_status_label = QLabel('')
        self._sync_status_label.setWordWrap(True)
        self._sync_status_label.setSizePolicy(_SP_IGN, _SP_PREF)
        self._sync_status_label.setVisible(False)
        info_inner.addWidget(self._sync_status_label)

        self._info_grid_host = QWidget()
        self._info_grid = QGridLayout(self._info_grid_host)
        self._info_grid.setContentsMargins(0, 0, 0, 0)
        self._info_grid.setHorizontalSpacing(theme.gap_lg)
        self._info_grid.setVerticalSpacing(theme.gap_xs)
        self._info_grid.setColumnStretch(1, 1)
        self._info_grid_host.setVisible(False)
        info_inner.addWidget(self._info_grid_host)

        # Tags sit in their own card so they read as a distinct cluster and
        # don't crowd the status line above (the one carded element in the
        # otherwise borderless inspector — UI_SYSTEM §19).
        self._tags_container = QWidget()
        self._tags_container.setProperty('role', 'section_card')
        self._tags_layout = QVBoxLayout(self._tags_container)
        self._tags_layout.setContentsMargins(theme.gap_md, theme.gap_md, theme.gap_md, theme.gap_md)
        self._tags_layout.setSpacing(theme.gap_xs)
        self._tags_container.setVisible(False)
        info_inner.addSpacing(theme.gap_xs)
        info_inner.addWidget(self._tags_container)

        # USD — its own quiet section (hidden whole when the asset has no USD
        # cache / structure): cache state line + an aligned key/value grid of
        # structural info (Prim, Variants, Payloads, Materials).
        self._usd_wrap, self._usd_header, _, usd_inner = self._section(layout, 'USD')

        self._usd_grid_host = QWidget()
        self._usd_grid = QGridLayout(self._usd_grid_host)
        self._usd_grid.setContentsMargins(0, 0, 0, 0)
        self._usd_grid.setHorizontalSpacing(theme.gap_lg)
        self._usd_grid.setVerticalSpacing(theme.gap_xs)
        self._usd_grid.setColumnStretch(1, 1)
        self._usd_grid_host.setVisible(False)
        usd_inner.addWidget(self._usd_grid_host)
        self._usd_wrap.setVisible(False)

        # Import Settings — hidden per user request; kept headless so external callers
        # and tests referencing its child widgets continue to work seamlessly.
        self._settings_wrap, self._settings_header, _, settings_inner = self._section(layout, 'Import Settings')
        self._settings_wrap.setVisible(False)
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(theme.gap_lg)
        grid.setVerticalSpacing(theme.gap_sm)
        grid.setColumnStretch(0, 1)
        # A combo box's top hugs the header more tightly than text does; this
        # small spacer matches the optical header→content gap of the text
        # sections above (UI_SYSTEM §19).
        settings_inner.addSpacing(theme.gap_xs)
        settings_inner.addLayout(grid)
        self._settings_grid = grid

        def _setting_row(row, combo, tooltip):
            self._grid_field(combo)
            combo.setToolTip(tooltip)
            combo.setVisible(False)
            grid.addWidget(combo, row, 0)

        self._lod_combo = FitComboBox()
        self._lod_combo.currentIndexChanged.connect(self._on_lod_changed)
        _setting_row(0, self._lod_combo,
                     'Level of detail — lower LOD = higher polygon count')

        self._lop_import_combo = FitComboBox()
        self._lop_import_combo.addItem('USD Auto Import',    'auto')
        self._lop_import_combo.addItem('SOP Create',         'sopcreate')
        self._lop_import_combo.addItem('Component Builder',  'component_builder')
        self._lop_import_combo.addItem('Build USD',          'rebuild_usd')
        self._lop_import_combo.addItem('Use Cached USD',     'cached')
        self._lop_import_combo.currentIndexChanged.connect(self._on_lop_import_changed)
        self._lop_import_combo_showPopup = self._lop_import_combo.showPopup
        self._lop_import_combo.showPopup = self._on_lop_combo_popup
        _setting_row(
            1, self._lop_import_combo,
            'Stage context only — controls how this asset is brought into /stage (LOP). '
            'Ignored when dropping into the SOP (/obj) context.\n'
            'USD Auto Import: Follows your USD import preferences — Reference or Sublayer '
            'for USD files, the USD Import Mode for everything else.\n'
            'SOP Create: Wraps the file in a SOP Create LOP. No USD cache is written.\n'
            'Component Builder: Builds a live Component Builder chain in /stage. No cache is '
            'written, and an empty material network is added if no textures are found.\n'
            'SOP Create is unavailable when Scatter Instances is selected; Scatter needs a live '
            'USD Component Builder for its prototypes.\n'
            'Build USD: Builds the chain and saves a .usd file next to the asset. '
            'Asks before overwriting an existing cache.\n'
            'Use Cached USD: References the saved .usd file. Disabled if none exists.')

        # Resolution picker — shown for user library materials with multi-res textures
        self._res_combo = FitComboBox()
        self._res_combo.currentIndexChanged.connect(self._on_res_changed)
        _setting_row(2, self._res_combo,
                     'Texture resolution to use for this material')

        # UV Mode picker — shown for material/atlas entries
        self._uv_combo = FitComboBox()
        self._uv_combo.addItem('UV',        'uv')
        self._uv_combo.addItem('Triplanar', 'triplanar')
        self._uv_combo.currentIndexChanged.connect(self._on_uv_mode_changed)
        _setting_row(3, self._uv_combo,
                     'UV projection mode for the material')

        self._instance_method_combo = FitComboBox()
        for label, value in ITEMS:
            self._instance_method_combo.addItem(label, value)
        self._instance_method_combo.currentIndexChanged.connect(
            self._on_instance_method_changed)
        _setting_row(
            4, self._instance_method_combo,
            'Sets the Stage instance method for this asset.\n'
            'Change the default in Preferences.')

        # Palette-only: the ramp interpolation a loaded palette gets. Hidden for
        # every other asset type (see _refresh_palette_interp_combo).
        self._palette_interp_combo = FitComboBox()
        for label, value in PALETTE_INTERP_ITEMS:
            self._palette_interp_combo.addItem(label, value)
        self._palette_interp_combo.currentIndexChanged.connect(
            self._on_palette_interp_changed)
        _setting_row(
            5, self._palette_interp_combo,
            'Sets how the palette\'s colors blend when it loads as a ramp.')

        # Toggles — a distinct group below the combos (gap separates them).
        self._action_spacer = QWidget()
        self._action_spacer.setFixedHeight(theme.gap_md)
        settings_inner.addWidget(self._action_spacer)

        self._material_only_check = QCheckBox('Material Only')
        self._material_only_check.setToolTip(
            'Load only the material (no geometry). Useful for reusing '
            'textures across different geometry.'
        )
        self._material_only_check.setVisible(False)
        self._material_only_check.toggled.connect(self._on_material_only_toggled)
        settings_inner.addWidget(self._material_only_check)

        self._force_material_check = QCheckBox('Create Material')
        self._force_material_check.setToolTip(
            'Create a blank material network even though no textures were detected.'
        )
        self._force_material_check.setVisible(False)
        self._force_material_check.toggled.connect(self._on_force_material_toggled)
        settings_inner.addWidget(self._force_material_check)

        # Atlas-only (for now — generalised name in case models use it
        # later): opt-in instance chain added alongside the regular
        # atlas chain. Builds a default grid+scatter, a per-point wrangle
        # (variant / pscale / orient) and a copytopoints. Per-asset state
        # lives on entry.metadata['create_instances'].
        self._instances_check = QCheckBox('Create Instances')
        self._instances_check.setToolTip(
            'Adds an editable scatter setup alongside the asset.'
        )
        self._instances_check.toggled.connect(self._on_instances_toggled)
        settings_inner.addWidget(self._instances_check)
        self._instances_check.setVisible(False)

        self._single_usd_node_check = QCheckBox('Single USD Node')
        self._single_usd_node_check.setToolTip(
            'Combines compatible USD assets on one reference or sublayer node when loading\n'
            'a selection or creating instances. Live imports and assets with Loop on keep\n'
            'separate nodes.'
        )
        self._single_usd_node_check.setChecked(self._default_single_usd_node)
        self._single_usd_node_check.toggled.connect(self._on_single_usd_node_toggled)
        self._single_usd_node_check.setVisible(False)
        settings_inner.addWidget(self._single_usd_node_check)

        # kit-only; the list itself lives in a floating picker (UI_SYSTEM §27) — 225 rows do not fit the inspector
        self._pack_models_row = QWidget()
        _pm_layout = QVBoxLayout(self._pack_models_row)
        _pm_layout.setContentsMargins(0, 0, 0, 0)
        _pm_layout.setSpacing(0)
        self._pack_models_check = QCheckBox('Choose models')
        self._pack_models_check.setToolTip(
            "Pick which of this kit's models get scattered. Off scatters them all."
        )
        self._pack_models_check.toggled.connect(self._on_pack_models_toggled)
        _pm_layout.addWidget(self._pack_models_check)
        # its own line: the inspector gets narrow enough (§4) that a same-row count clips the label beside it
        self._pack_models_status = QWidget()
        _pm_status = QHBoxLayout(self._pack_models_status)
        _pm_status.setContentsMargins(_TEXT_INSET * 3, 0, 0, 0)
        _pm_status.setSpacing(theme.gap_sm)
        self._pack_models_count = QLabel('')
        self._pack_models_count.setStyleSheet(theme.muted_label_style())
        _pm_status.addWidget(self._pack_models_count)
        # a BUTTON, not a QLabel: QLabel paints its own text, so a stylesheet :hover on one never repaints
        self._pack_models_edit = QPushButton('Edit')
        self._pack_models_edit.setStyleSheet(theme.link_btn_style())
        self._pack_models_edit.setFlat(True)
        self._pack_models_edit.setCursor(_POINTING_HAND)
        self._pack_models_edit.setSizePolicy(_SP_PREF, _SP_PREF)
        self._pack_models_edit.clicked.connect(self._open_pack_picker)
        _pm_status.addWidget(self._pack_models_edit)
        _pm_status.addStretch(1)
        _pm_layout.addWidget(self._pack_models_status)
        self._pack_models_row.setVisible(False)
        settings_inner.addWidget(self._pack_models_row)

        self._loop_check = QCheckBox('Loop')
        self._loop_check.setToolTip(
            'Repeat this animation for the whole scene range instead of holding '
            'on its last frame.'
        )
        self._loop_check.setVisible(False)
        self._loop_check.toggled.connect(self._on_loop_toggled)
        settings_inner.addWidget(self._loop_check)

        self._force_atlas_check = QCheckBox('Import as Atlas')
        self._force_atlas_check.setToolTip(
            'Splits the packed pieces in this texture into individual cards on a '
            'grid.\nRequires the Atlas Splitter HDA.'
        )
        self._force_atlas_check.setVisible(False)
        self._force_atlas_check.toggled.connect(self._on_force_atlas_toggled)
        settings_inner.addWidget(self._force_atlas_check)

        self._settings_placeholder = QLabel('No import settings.')
        self._settings_placeholder.setStyleSheet(theme.muted_label_style())
        settings_inner.addWidget(self._settings_placeholder)

        # Versions — single-option selector list for multi-resolution HDRIs (4K EXR, 8K EXR, ...)
        self._versions_wrap, self._versions_header, _, versions_inner = self._section(layout, 'Versions')
        self._versions_list = QListWidget()
        _sel_single = (QAbstractItemView.SelectionMode.SingleSelection
                       if _PYSIDE6 else QAbstractItemView.SingleSelection)
        _ctx_custom = (Qt.ContextMenuPolicy.CustomContextMenu
                       if _PYSIDE6 else Qt.CustomContextMenu)
        self._versions_list.setSelectionMode(_sel_single)
        self._versions_list.setMinimumWidth(0)
        self._versions_list.setSizePolicy(_SP_EXP, _SP_PREF)
        self._versions_list.setMaximumHeight(140)
        self._versions_list.setContextMenuPolicy(_ctx_custom)
        self._versions_list.customContextMenuRequested.connect(self._on_version_context_menu)
        self._versions_list.currentRowChanged.connect(self._on_version_row_changed)
        self._versions_list.installEventFilter(self)
        versions_inner.addWidget(self._versions_list)
        self._versions_wrap.setVisible(False)

        # Presets — single-option selector list (Default, preset 1, preset 2, ...)
        self._presets_wrap, self._presets_header, _, presets_inner = self._section(layout, 'Presets')
        self._presets_list = QListWidget()
        self._presets_list.setSelectionMode(_sel_single)
        self._presets_list.setMinimumWidth(0)
        self._presets_list.setSizePolicy(_SP_EXP, _SP_PREF)
        self._presets_list.setMaximumHeight(140)
        self._presets_list.setContextMenuPolicy(_ctx_custom)
        self._presets_list.customContextMenuRequested.connect(self._on_preset_context_menu)
        self._presets_list.currentRowChanged.connect(self._on_preset_row_changed)
        self._presets_list.installEventFilter(self)
        presets_inner.addWidget(self._presets_list)
        self._presets_wrap.setVisible(False)

        # Maps — available PBR texture maps for 'pbr' assets
        self._maps_wrap, self._maps_header, _, maps_inner = self._section(layout, 'Maps')
        self._maps_list = QListWidget()
        self._maps_list.setSelectionMode(_sel_single)
        self._maps_list.setMinimumWidth(0)
        self._maps_list.setSizePolicy(_SP_EXP, _SP_PREF)
        self._maps_list.setMaximumHeight(180)
        self._maps_list.setContextMenuPolicy(_ctx_custom)
        self._maps_list.customContextMenuRequested.connect(self._on_map_context_menu)
        self._maps_list.currentRowChanged.connect(self._on_map_row_changed)
        self._maps_list.installEventFilter(self)
        maps_inner.addWidget(self._maps_list)
        self._maps_wrap.setVisible(False)

        # SBSAR Archive actions (full parameter editor + live preview opens in floating SbsarEditorDialog)
        self._sbsar_wrap, self._sbsar_header, _, sbs_inner = self._section(layout, 'SBSAR Archive')
        self._sbsar_parms_status = QLabel('Edit exposed parameters with live 3D/2D preview before baking.')
        self._sbsar_parms_status.setWordWrap(True)
        self._sbsar_parms_status.setStyleSheet(theme.muted_label_style())
        sbs_inner.addWidget(self._sbsar_parms_status)

        self._btn_sbsar_edit = QPushButton('Edit & Bake SBSAR...')
        self._btn_sbsar_edit.setStyleSheet(theme.primary_btn_style(self.fontMetrics().height()))
        self._btn_sbsar_edit.clicked.connect(self._on_sbsar_edit_clicked)
        sbs_inner.addWidget(self._btn_sbsar_edit)

        sbs_quick = QHBoxLayout()
        sbs_quick.setContentsMargins(0, theme.gap_xs, 0, 0)
        sbs_quick.setSpacing(theme.gap_sm)
        self._sbsar_res_combo = FitComboBox()
        self._sbsar_res_combo.addItems(['1K', '2K', '4K', '8K'])
        self._sbsar_res_combo.setCurrentText('2K')
        self._grid_field(self._sbsar_res_combo)
        self._btn_sbsar_bake = QPushButton('Quick Bake')
        self._btn_sbsar_bake.setStyleSheet(theme.secondary_btn_style())
        self._btn_sbsar_bake.clicked.connect(self._on_sbsar_bake_clicked)
        sbs_quick.addWidget(self._sbsar_res_combo)
        sbs_quick.addWidget(self._btn_sbsar_bake, 1)
        sbs_inner.addLayout(sbs_quick)
        self._sbsar_wrap.setVisible(False)

        # Action — header-less; anchored only while the inspector fits without scrolling.
        self._action_spacer_index = layout.count()
        layout.addStretch(1)
        self._action_spacer_stretch = 1
        self._action_wrap = QWidget()
        action_layout = QVBoxLayout(self._action_wrap)
        action_layout.setContentsMargins(0, 0, 0, 0)
        action_layout.setSpacing(theme.gap_sm)

        self._load_btn = QPushButton('Load into Scene')
        self._load_btn.setObjectName('load_btn')
        self._load_btn.setEnabled(False)
        self._load_btn.setMinimumWidth(0)
        self._load_btn.setMaximumWidth(theme.preview_field_w)
        self._load_btn.setStyleSheet(theme.primary_btn_style(self.fontMetrics().height()))
        self._load_btn.clicked.connect(self._on_load_clicked)
        action_layout.addWidget(self._load_btn, alignment=_ALIGN_CENTER)
        layout.addWidget(self._action_wrap, alignment=_ALIGN_CENTER)
        self._content_width_widgets.append(self._action_wrap)
        self._rescale_thumbnail()

    def _refresh_theme(self):
        """Re-apply theme-driven stylesheets after a theme switch.

        Qt's QStyleSheetStyle caches parsed stylesheets per-widget. setStyleSheet
        alone does not always invalidate this cache (esp. for QPushButton
        backgrounds). Toggling a dynamic property + unpolish/polish is the
        documented Qt workaround for forcing a stylesheet re-evaluation."""
        self.setStyleSheet(section_card_style(theme))
        for w, css in (
            (self._thumbnail,  theme.thumbnail_style()),
            (self._meta_label, theme.muted_label_style()),
            (self._load_btn,   theme.primary_btn_style(self.fontMetrics().height())),
        ):
            w.setStyleSheet(css)
            w.setProperty('_theme_dirty', not bool(w.property('_theme_dirty')))
            w.style().unpolish(w)
            w.style().polish(w)
            w.repaint()
        for lbl in (self._settings_header, self._info_header, self._usd_header, self._versions_header, self._presets_header, self._maps_header, self._sbsar_header):
            lbl.setStyleSheet(theme.micro_header_style())
        self._btn_sbsar_edit.setStyleSheet(theme.primary_btn_style(self.fontMetrics().height()))
        self._btn_sbsar_bake.setStyleSheet(theme.secondary_btn_style())
        self._sbsar_parms_status.setStyleSheet(theme.muted_label_style())
        for divider in self._section_dividers:
            divider.setStyleSheet(theme.prefs_sep_style())
        self._settings_placeholder.setStyleSheet(theme.muted_label_style())
        self._tags_container.style().unpolish(self._tags_container)
        self._tags_container.style().polish(self._tags_container)
        self._tags_container.repaint()
        self.update()   # repaint the surface-slot background (§20)
        if self._current_entry is not None:
            self._refresh_usd_section(self._current_entry)
            self._populate_info_grid(self._current_entry)
            self._refresh_tag_pills(self._current_entry)
            self.refresh_sync_state(self._current_entry)

    def _refresh_settings_section_header(self):
        any_combo_visible = any(w.isVisibleTo(self) for w in (
            self._lod_combo, self._lop_import_combo, self._res_combo,
            self._uv_combo, self._instance_method_combo,
            self._palette_interp_combo
        ))
        any_checkbox_visible = any(w.isVisibleTo(self) for w in (
            self._instances_check, self._single_usd_node_check, self._material_only_check,
            self._force_material_check, self._force_atlas_check,
            self._loop_check, self._pack_models_row
        ))

        self._action_spacer.setVisible(any_combo_visible and any_checkbox_visible)

        any_visible = any_combo_visible or any_checkbox_visible
        self._settings_placeholder.setVisible(not any_visible)
        self._settings_wrap.setVisible(False)
        self._queue_rescale_thumbnail()

    def set_thumb_cache_root(self, root: str):
        self._thumb_cache_root = root or ''

    def refresh_thumbnail_if_current(self, entries):
        """Re-run the thumbnail lookup when the displayed entry's preview was just background-cached (the grid refresh doesn't reach the inspector)."""
        cur = self._current_entry
        if cur is None:
            return
        for e in entries:
            if e is cur:
                self._set_thumbnail(cur.preview_path,
                                    (getattr(cur, 'preview_is_remote', False) or getattr(cur, '_session_preview_deferred', False)),
                                    getattr(cur, '_session_preview_image', None))
                return

    def set_selection_provider(self, provider):
        """Wire the live grid selection (main_panel passes the grid's
        ``selected_entries``) — the inspector's per-card edits apply to the
        whole selection, so it must read the selection as it is NOW, not as it
        was at the last click."""
        self._selection_provider = provider

    def _apply_to_selection(self, apply_one):
        """Stamp a per-card inspector change onto every selected card of the
        same kind: every per-card control follows the
        multi-select, the inspected card included (the handlers own its
        write). *apply_one(entry)* returns False to skip a card whose own
        state does not offer the choice (e.g. a LOD number the card lacks)."""
        if self._current_entry is None:
            return
        entries = None
        if self._selection_provider is not None:
            try:
                entries = self._selection_provider()
            except Exception:
                entries = None
        kind = self._current_entry.asset_type
        for entry in (entries or ()):
            if (entry is not None and entry is not self._current_entry
                    and entry.asset_type == kind):
                try:
                    if apply_one(entry) is False:
                        continue
                except Exception:
                    continue

    def set_entry(self, entry):
        self._lock_size = None
        if entry is None:
            self._clear()
            return
        self._current_entry = entry
        self._set_name_text(entry.name)
        self._meta_label.setText(self._build_type_line(entry))
        self._populate_info_grid(entry)
        self._refresh_tag_pills(entry)
        self._load_btn.setEnabled(True)
        thumb_path = entry.preview_path
        if entry.asset_type == 'pbr':
            from .libraries.user import pbr_basecolor_path
            thumb_path = pbr_basecolor_path(entry) or thumb_path
        self._set_thumbnail(thumb_path,
                            (getattr(entry, 'preview_is_remote', False) or getattr(entry, '_session_preview_deferred', False)),
                            getattr(entry, '_session_preview_image', None))
        if entry.asset_type == 'palette':
            self._load_btn.setVisible(True)
            self._sbsar_wrap.setVisible(False)
            self._refresh_usd_section(entry)  # hides the USD section for palettes
            self.refresh_sync_state(entry)
            for w in (self._lod_combo, self._lop_import_combo,
                      self._res_combo, self._uv_combo,
                      self._instance_method_combo,
                      self._instances_check, self._single_usd_node_check, self._material_only_check,
                      self._force_material_check, self._force_atlas_check,
                      self._loop_check, self._pack_models_row):
                w.setVisible(False)
            self._refresh_palette_interp_combo(entry)
            self._refresh_versions_section(entry)
            self._refresh_presets_section(entry)
            self._refresh_maps_section(entry)
            self._refresh_settings_section_header()
            self._queue_rescale_thumbnail()
            return
        if entry.asset_type == 'sbsar':
            self._load_btn.setVisible(False)
            self._refresh_usd_section(entry)
            self.refresh_sync_state(entry)
            for w in (self._lod_combo, self._lop_import_combo,
                      self._res_combo, self._uv_combo,
                      self._instance_method_combo, self._palette_interp_combo,
                      self._instances_check, self._single_usd_node_check, self._material_only_check,
                      self._force_material_check, self._force_atlas_check,
                      self._loop_check, self._pack_models_row):
                w.setVisible(False)
            self._versions_wrap.setVisible(False)
            self._presets_wrap.setVisible(False)
            self._maps_wrap.setVisible(False)
            self._refresh_sbsar_section(entry)
            self._refresh_settings_section_header()
            self._queue_rescale_thumbnail()
            return
        self._load_btn.setVisible(True)
        self._sbsar_wrap.setVisible(False)
        self._refresh_lod_combo(entry)
        self._refresh_usd_section(entry)
        self.refresh_sync_state(entry)
        self._refresh_res_combo(entry)
        self._refresh_uv_combo(entry)
        self._refresh_instances_check(entry)
        self._refresh_loop_check(entry)
        self._refresh_palette_interp_combo(entry)
        self._refresh_load_material_btn(entry)
        self._refresh_instance_method_combo(entry)
        # After create_instances/instance_method are stamped onto entry.metadata above —
        # its SOP-Create-vs-Scatter enabled state reads those keys (preview_panel.py P2, 2026-08-28).
        self._refresh_lop_import_combo(entry)
        self._refresh_versions_section(entry)
        self._refresh_presets_section(entry)
        self._refresh_maps_section(entry)
        self._refresh_settings_section_header()
        self._queue_rescale_thumbnail()

    def _clear_layout(self, layout):
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)   # unparent now so a rebuilt grid can't paint over the old widgets pending deletion
                w.deleteLater()
            else:
                child = item.layout()
                if child is not None:
                    self._clear_layout(child)
                    child.deleteLater()

    def _prompt_add_tags(self):
        entry = self._current_entry
        if entry is None:
            return
        text, ok = QInputDialog.getText(
            self,
            'Add Tags',
            f'Add tags to "{entry.name}" (comma-separated):'
        )
        if ok and text.strip():
            tags = [t.strip() for t in text.split(',') if t.strip()]
            self.tag_mutation_requested.emit(entry, tags, False)

    def _prompt_edit_tags(self):
        entry = self._current_entry
        if entry is None:
            return
        current_tags = sorted(getattr(entry, '_filter_tags', None) or ())
        text, ok = QInputDialog.getText(
            self,
            'Edit Tags',
            f'Edit tags for "{entry.name}" (comma-separated):',
            text=', '.join(current_tags)
        )
        if ok:
            new_tags = {t.strip() for t in text.split(',') if t.strip()}
            old_tags = set(current_tags)
            to_remove = list(old_tags - new_tags)
            to_add = list(new_tags - old_tags)
            if to_remove:
                self.tag_mutation_requested.emit(entry, to_remove, True)
            if to_add:
                self.tag_mutation_requested.emit(entry, to_add, False)

    def _on_pill_remove(self, tag):
        entry = self._current_entry
        if entry is None:
            return
        self.tag_mutation_requested.emit(entry, [tag], True)

    def _refresh_tag_pills(self, entry):
        self._clear_layout(self._tags_layout)
        if entry is None or getattr(entry, 'asset_type', None) == 'folder':
            self._tags_container.setVisible(False)
            return

        # Header row with TAGS label and + Add / Edit actions
        hdr_row = QHBoxLayout()
        hdr_row.setContentsMargins(0, 0, 0, 0)
        hdr_row.setSpacing(theme.gap_sm)

        lbl_hdr = QLabel('TAGS')
        lbl_hdr.setStyleSheet(theme.micro_header_style())
        hdr_row.addWidget(lbl_hdr)
        hdr_row.addStretch(1)

        add_btn = QPushButton('+ Add')
        add_btn.setToolTip('Add tags to this asset')
        add_btn.setStyleSheet(theme.link_btn_style())
        add_btn.setCursor(_POINTING_HAND)
        add_btn.clicked.connect(self._prompt_add_tags)
        hdr_row.addWidget(add_btn)

        edit_btn = QPushButton('Edit')
        edit_btn.setToolTip('Edit all tags on this asset')
        edit_btn.setStyleSheet(theme.link_btn_style())
        edit_btn.setCursor(_POINTING_HAND)
        edit_btn.clicked.connect(self._prompt_edit_tags)
        hdr_row.addWidget(edit_btn)

        self._tags_layout.addLayout(hdr_row)

        all_tags = sorted(getattr(entry, '_filter_tags', None) or ())
        if not all_tags:
            no_tags = QLabel('No tags assigned')
            no_tags.setStyleSheet(theme.secondary_label_style())
            self._tags_layout.addWidget(no_tags)
            self._tags_container.setVisible(True)
            return

        base = self._thumbnail_side or self._content_width()
        avail = max(theme.preview_tags_min_w, base - 2 * _TEXT_INSET - 2 * theme.gap_md)
        row, x = None, 0
        for t in all_tags:
            pill = _TagPillWidget(t, self._tags_container)
            pill.clicked.connect(lambda tag=t: self.tag_clicked.emit(tag))
            pill.remove_requested.connect(self._on_pill_remove)
            pill.edit_requested.connect(self._prompt_edit_tags)
            pill.add_requested.connect(self._prompt_add_tags)
            w = pill.sizeHint().width()
            if row is None or (row.count() and x + w > avail):
                row = QHBoxLayout()
                row.setContentsMargins(0, 0, 0, 0)
                row.setSpacing(theme.gap_xs)
                self._tags_layout.addLayout(row)
                x = 0
            row.addWidget(pill)
            x += w + theme.gap_xs

        for i in range(1, self._tags_layout.count()):
            r = self._tags_layout.itemAt(i).layout()
            if r is not None:
                r.addStretch(1)
        self._tags_container.setVisible(True)

    def _quiet_check(self, check, checked):
        """setChecked without firing the toggled handler — seeding a checkbox
        from per-entry metadata must not re-fire side effects onto the entry."""
        check.blockSignals(True)
        check.setChecked(bool(checked))
        check.blockSignals(False)

    def _refresh_load_material_btn(self, entry: AssetEntry):
        """Show the material-only checkbox for entries whose library exposes
        PBR texture channels (plants, models, atlases).  For geometry-only
        entries the mutually-exclusive 'Create material' checkbox is shown
        instead."""
        visible_mat_only = False
        if entry.asset_type in ('plant', 'model', 'atlas') and entry.library is not None:
            try:
                tex = entry.library.get_asset_files(entry)
                visible_mat_only = bool(tex) and not (len(tex) == 1 and 'file' in tex)
            except Exception:
                visible_mat_only = False
        self._material_only_check.setVisible(visible_mat_only)
        if visible_mat_only:
            entry.metadata.setdefault('material_only', False)
            self._quiet_check(self._material_only_check, bool(entry.metadata['material_only']))
        else:
            self._quiet_check(self._material_only_check, False)
        # Mutually exclusive with Create Instances — enforced explicitly, not via a signal side-effect.
        mat_only = self._material_only_check.isChecked()
        self._instances_check.setEnabled(not mat_only and not _entry_is_abc_sequence(entry))
        if mat_only:
            self._quiet_check(self._instances_check, False)

        from .libraries.user import is_vdb
        visible_force = (
            entry.asset_type in ('model', 'atlas', 'plant')
            and entry.library is not None
            and not visible_mat_only
            and not is_vdb((entry.metadata or {}).get('file', ''))   # a volume always gets its shader
        )
        self._force_material_check.setVisible(visible_force)
        if visible_force:
            entry.metadata.setdefault('force_material', True)  # geo-only: on by default
            self._quiet_check(self._force_material_check, bool(entry.metadata['force_material']))
        else:
            self._quiet_check(self._force_material_check, False)

        # Import-as-Atlas: an explicit opt-in for a loose texture (off by default).
        visible_atlas = entry.asset_type == 'texture' and entry.library is not None
        self._force_atlas_check.setVisible(visible_atlas)
        if visible_atlas:
            entry.metadata.setdefault('force_atlas', False)
            self._quiet_check(self._force_atlas_check, bool(entry.metadata['force_atlas']))
        else:
            self._quiet_check(self._force_atlas_check, False)

    def material_only_checked(self) -> bool:
        return (self._material_only_check.isVisible()
                and self._material_only_check.isChecked())

    def force_material_checked(self) -> bool:
        return (self._force_material_check.isVisible()
                and self._force_material_check.isChecked())

    def force_atlas_checked(self) -> bool:
        return (self._force_atlas_check.isVisible()
                and self._force_atlas_check.isChecked())

    def _rescale_thumbnail(self):
        avail = self._content_width()
        side = max(theme.preview_thumb_min, avail)
        self._thumbnail_side = side
        self._thumbnail.setFixedSize(side, side)
        self._thumbnail.updateGeometry()
        for widget in self._content_width_widgets:
            widget.setMinimumWidth(0)
            widget.setFixedWidth(side)
            widget.updateGeometry()
        self._refresh_name_wrap()
        if hasattr(self, '_load_btn'):
            self._load_btn.setFixedWidth(min(side, theme.preview_field_w))
            self._load_btn.updateGeometry()
        if self._thumb_pixmap is None or self._thumb_pixmap.isNull():
            self._update_scrollbar_policy()
            return
        self._thumbnail.setPixmap(
            self._thumb_pixmap.scaled(side, side, _KEEP_ASPECT, _SMOOTH)
        )
        self.updateGeometry()
        self._update_scrollbar_policy()

    def _update_scrollbar_policy(self):
        scroll = self._scroll_area()
        if scroll is None:
            return
        should_lock = scroll.verticalScrollBar().maximum() > 0
        self._set_action_anchored(not should_lock)
        if should_lock == self._scrollbar_locked:
            return
        # Unlocking at the size that locked oscillates (scrollbar width <-> thumbnail size) and livelocks the main thread; the scroll area's own size only moves on a real splitter/window resize, and set_entry clears the latch.
        if not should_lock and scroll.size() == self._lock_size:
            return
        self._lock_size = scroll.size() if should_lock else None
        self._scrollbar_locked = should_lock
        scroll.setVerticalScrollBarPolicy(_SCROLL_ALWAYS_ON if should_lock else _SCROLL_AS_NEEDED)
        self._rescale_timer.start(0)

    def _set_action_anchored(self, anchored: bool):
        stretch = 1 if anchored else 0
        if stretch == self._action_spacer_stretch or self._action_spacer_index < 0:
            return
        self._action_spacer_stretch = stretch
        layout = self.layout()
        if layout is not None:
            layout.setStretch(self._action_spacer_index, stretch)
            self.updateGeometry()

    def _queue_rescale_thumbnail(self):
        self._rescale_timer.start(0)
        self._rescale_followup_timer.start(0)

    def showEvent(self, event):
        super().showEvent(event)
        self._watch_resize_widget(self.parentWidget())
        parent = self.parentWidget()
        if parent is not None and parent.parentWidget() is not None:
            self._watch_resize_widget(parent.parentWidget())
        self._rescale_thumbnail()

    def _watch_resize_widget(self, widget):
        if widget is None:
            return
        key = id(widget)
        if key in self._watched_resize_widgets:
            return
        try:
            widget.installEventFilter(self)
            self._watched_resize_widgets.add(key)
        except Exception:
            pass

    def eventFilter(self, obj, event):
        et = event.type()
        evt_key = QEvent.Type.KeyPress if _PYSIDE6 else QEvent.KeyPress
        if et == evt_key and obj in (self._versions_list, self._presets_list, self._maps_list):
            key_del = Qt.Key.Key_Delete if _PYSIDE6 else Qt.Key_Delete
            key_bs = Qt.Key.Key_Backspace if _PYSIDE6 else Qt.Key_Backspace
            del_keys = (key_del, key_bs) if sys.platform == 'darwin' else (key_del,)
            if event.key() in del_keys:
                if obj is self._presets_list:
                    self._delete_selected_preset()
                elif obj is self._maps_list:
                    self._delete_selected_map()
                elif obj is self._versions_list:
                    self._delete_selected_version()
                return True
        if et == QEvent.Resize:
            try:
                self._queue_rescale_thumbnail()
            except RuntimeError:
                pass
        return super().eventFilter(obj, event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        try:
            self._queue_rescale_thumbnail()
        except RuntimeError:
            pass

    def paintEvent(self, event):
        # Browse-surface background slot (§20): the default theme leaves this None
        # (preview shows Houdini's window bg); a custom theme recolours it here.
        bg = theme.preview_panel_bg
        if bg:
            p = QPainter(self)
            p.fillRect(event.rect(), theme_qcolor(bg))
            p.end()
        super().paintEvent(event)


    def _set_sync_status_style(self, kind: str):
        css = status_text_style(theme, kind)
        if css != getattr(self, '_last_sync_status_css', None):
            self._last_sync_status_css = css
            self._sync_status_label.setStyleSheet(css)

    def refresh_sync_state(self, entry=None):
        """Synced-locally line — visible only for cache-opt-in libraries (reads the dot's stamped state)."""
        # An active background pull owns the label panel-wide (the queued
        # gesture survives browsing away, so its status must too).
        if getattr(self, '_pull_text', None):
            self._sync_status_label.setText(_DOT + self._pull_text)
            self._set_sync_status_style('pending')
            self._sync_status_label.setVisible(True)
            return
        e = entry if entry is not None else self._current_entry
        lib = getattr(e, 'library', None) if e is not None else None
        show = (e is not None and getattr(e, 'asset_type', None) != 'folder'
                and lib is not None and getattr(lib, '_cache_enabled', None)
                and lib._cache_enabled())
        self._sync_status_label.setVisible(bool(show))
        if not show:
            return
        if self._prefetch is not None and self._prefetch[0] is e:
            _, done, total = self._prefetch
            self._sync_status_label.setText(
                _DOT + 'Local cache: Prefetching… {:.0f} / {:.0f} MB'.format(
                    done / 1048576.0, total / 1048576.0))
            self._set_sync_status_style('pending')
        elif getattr(e, '_cache_synced', False):
            self._sync_status_label.setText(_DOT + 'Local cache: Synced')
            self._set_sync_status_style('success')
        else:
            self._sync_status_label.setText(
                _DOT + 'Local cache: Online-only'
                + ('' if self._prefetch_on else ' · Prefetch off'))
            self._set_sync_status_style('muted')

    def set_prefetch_enabled(self, on: bool):
        self._prefetch_on = bool(on)

    def set_prefetch_progress(self, entry, done: int, total: int):
        self._prefetch = (entry, done, total)
        if entry is self._current_entry:
            self.refresh_sync_state()

    def clear_prefetch_status(self):
        self._prefetch = None

    def set_pull_status(self, text):
        """Background pull queue status line (None clears). Overrides the
        per-entry sync/prefetch text while a pull is active."""
        self._pull_text = text or None
        self.refresh_sync_state()

    def _set_thumbnail(self, path: Optional[str], is_remote: bool = False, prepared_image=None):
        from .renderer_icons import is_virtual, pixmap_from_virtual_path
        from .thumbnail_cache import cached_thumb_if_valid, is_cached
        from .image_convert import _composite_alpha_qimage
        from . import fs_utils

        if prepared_image is not None and prepared_image[0] == path and not prepared_image[1].isNull():
            self._thumb_pixmap = QPixmap.fromImage(prepared_image[1])
            self._rescale_thumbnail()
            return
        if path and not is_virtual(path):
            if is_remote:
                path = cached_thumb_if_valid(path, self._thumb_cache_root)
            elif self._thumb_cache_root:
                cached = cached_thumb_if_valid(path, self._thumb_cache_root)
                if cached and is_cached(path, self._thumb_cache_root):
                    path = cached
        if path:
            if is_virtual(path):
                pixmap = pixmap_from_virtual_path(path, 512)
            else:
                pixmap = QPixmap()
                reader = QImageReader(path)
                orig = reader.size()
                if orig.isValid() and (orig.width() > 512 or orig.height() > 512):
                    reader.setScaledSize(orig.scaled(512, 512, _KEEP_ASPECT))
                img = reader.read()
                if not img.isNull() and (img.width() > 2 or img.height() > 2):
                    if img.hasAlphaChannel():
                        img = _composite_alpha_qimage(img)
                    pixmap = QPixmap.fromImage(img)
                elif not is_remote and self._thumb_cache_root:
                    try:
                        if (os.path.isfile(path) and not fs_utils.is_online_only(path)
                                and os.path.getsize(path) <= 16 * 1024 * 1024):
                            from . import texture_preview
                            conv = texture_preview.ensure_preview(path, self._thumb_cache_root)
                            if conv:
                                pixmap = QPixmap(conv)
                    except Exception:
                        pass
            if not pixmap.isNull():
                self._thumb_pixmap = pixmap
                self._rescale_thumbnail()
                return
        self._thumb_pixmap = None
        self._rescale_thumbnail()
        self._thumbnail.clear()
        self._thumbnail.setText('No preview.')

    def _set_name_text(self, name: str):
        self._display_name = name or ''
        self._refresh_name_wrap()

    def _refresh_name_wrap(self):
        if not hasattr(self, '_name_label'):
            return
        if not self._display_name:
            self._name_label.setText('')
            return
        width = max(theme.preview_name_min_w, (self._thumbnail_side or self._content_width()) - 2 * _TEXT_INSET)
        self._name_label.setText(self._wrap_text(self._display_name, width, self._name_label.fontMetrics()))
        self._name_label.updateGeometry()

    @staticmethod
    def _wrap_text(text: str, width: int, metrics) -> str:
        lines = []
        line = ''
        for chunk in re.split(r'([_\-\s]+)', text):
            if not chunk:
                continue
            candidate = line + chunk
            if not line or metrics.horizontalAdvance(candidate) <= width:
                line = candidate
                continue
            lines.append(line.rstrip())
            line = chunk.lstrip()
            while line and metrics.horizontalAdvance(line) > width:
                cut = len(line)
                while cut > 1 and metrics.horizontalAdvance(line[:cut]) > width:
                    cut -= 1
                lines.append(line[:cut])
                line = line[cut:]
        if line:
            lines.append(line.rstrip())
        return '\n'.join(lines)

    def _usd_info(self, file_path: str) -> list:
        """Return (key, value) info rows for a .usd/.usda/.usdc file. Memoized by
        (path, mtime) so re-selecting an asset (or a renderer/LOD refresh that
        re-resolves the same cache) doesn't re-open and re-traverse the stage."""
        try:
            mtime = os.path.getmtime(file_path)
        except OSError:
            mtime = 0
        key = (file_path, mtime)
        cached = self._usd_info_cache.get(key)
        if cached is not None:
            return list(cached)
        rows = []
        try:
            from pxr import Usd, UsdShade
        except ImportError:
            return rows
        try:
            stage = Usd.Stage.Open(file_path, Usd.Stage.LoadNone)
            if stage is None:
                return rows
            dp = stage.GetDefaultPrim()
            rows.append(('Prim', dp.GetName() if dp else '(none)'))
            root_prims = [p for p in stage.GetPseudoRoot().GetChildren()
                          if not p.GetName().startswith('Houdini')]
            # Variants
            if dp:
                vsets = dp.GetVariantSets()
                names = vsets.GetNames() if vsets else []
                for vs_name in names:
                    vs = vsets.GetVariantSet(vs_name)
                    choices = vs.GetVariantNames()
                    if choices:
                        rows.append(('Variant "{}"'.format(vs_name), ', '.join(choices)))
            # Payloads
            has_payload = any(p.HasAuthoredPayloads() for p in root_prims)
            if has_payload:
                rows.append(('Payloads', 'yes'))
            # Materials — IsA type check avoids constructing a schema wrapper per prim
            mat_count = sum(1 for p in stage.Traverse() if p.IsA(UsdShade.Material))
            if mat_count:
                rows.append(('Materials', str(mat_count)))
            self._usd_info_cache[key] = list(rows)
        except Exception:
            pass
        return rows

    def _build_type_line(self, entry: AssetEntry) -> str:
        parts = [entry.asset_type]
        file_path = entry.metadata.get('file', '')
        ext = os.path.splitext(file_path)[1].lower() if file_path else ''
        if file_path and ext:
            parts.append(ext.lstrip('.').upper())
            try:
                parts.append(format_size(os.path.getsize(file_path)))
            except OSError:
                pass
        return ' · '.join(parts)

    def _find_plant_cache(self, entry: AssetEntry) -> str:
        """Best plant USD cache for the active renderer. Folder-keyed bakes FIRST —
        Quixel vars plants have metadata['file'] == '' so a file-gated lookup never
        sees their cache (the loader has always used find_vars_cache); the gltf
        single-file flavor is the fallback."""
        from . import usd_baker
        sel_lod = entry.metadata.get('selected_lod', 0)
        for _root in self._candidate_cache_roots(entry.folder_path):
            cand = usd_baker.find_vars_cache(
                entry.folder_path, entry.name, sel_lod, cache_root=_root,
                renderer=self._cache_renderer(), renderer_suffix=self._usd_renderer_suffix)
            if cand:
                return cand
        _plant_file = entry.metadata.get('file', '')
        if _plant_file:
            _pext = os.path.splitext(_plant_file)[1].lower().lstrip('.')
            _gltf_lod = sel_lod if _pext in ('gltf', 'glb') else None
            for _root in self._candidate_cache_roots(os.path.dirname(_plant_file)):
                cand = usd_baker.find_model_cache(
                    _plant_file, cache_root=_root, renderer=self._cache_renderer(),
                    selected_lod=_gltf_lod, renderer_suffix=self._usd_renderer_suffix)
                if cand:
                    return cand
        return ''

    def _find_model_cache(self, entry: AssetEntry) -> str:
        """USD cache path for a bakeable (non-native-USD) model, '' if none.
        LOD-aware: keys off the selected LOD's file when a LOD is chosen."""
        from . import usd_baker
        file_path = entry.metadata.get('file', '')
        ext = os.path.splitext(file_path)[1].lower() if file_path else ''
        if not (entry.asset_type == 'model' and file_path
                and ext not in ('.usd', '.usda', '.usdc', '.usdz')):
            return ''
        if not usd_baker.is_bakeable(file_path):
            return ''
        lods = entry.metadata.get('lods', [])
        _lookup_path = file_path
        _sel = entry.metadata.get('selected_lod')
        _gltf_lod = _sel if ext.lstrip('.') in ('gltf', 'glb') else None
        if _sel is not None and len(lods) > 1:
            _lm = {d['lod']: d for d in lods if 'lod' in d}
            if _sel in _lm:
                _lookup_path = _lm[_sel].get('fbx', file_path)
                lods = [_lm[_sel]]
        for _root in self._candidate_cache_roots(os.path.dirname(_lookup_path)):
            cand = (usd_baker.find_lods_cache(lods, cache_root=_root,
                                               renderer=self._cache_renderer(),
                                              renderer_suffix=self._usd_renderer_suffix)
                    if len(lods) > 1
                    else usd_baker.find_model_cache(_lookup_path, cache_root=_root,
                                                     renderer=self._cache_renderer(),
                                                    selected_lod=_gltf_lod,
                                                    renderer_suffix=self._usd_renderer_suffix))
            if cand:
                return cand
        return ''

    def _cache_loc(self, cache_path: str) -> str:
        """Friendly label for where a USD cache lives — $HIP vs next to the asset."""
        try:
            import hou
            hip = hou.text.expandString('$HIP') or ''
        except Exception:
            hip = ''
        folder = os.path.dirname(cache_path or '')
        if hip and os.path.normpath(folder).lower().startswith(os.path.normpath(hip).lower()):
            return '$HIP'
        return 'asset folder'

    def _refresh_usd_section(self, entry: AssetEntry):
        """USD group: a Cache row (state + where) plus the structural grid, all
        in one key/value table. Hidden whole when the asset has no USD cache
        concept and no USD structure to show."""
        from . import usd_baker
        file_path = entry.metadata.get('file', '')
        ext = os.path.splitext(file_path)[1].lower() if file_path else ''
        is_native_usd = ext in ('.usd', '.usda', '.usdc', '.usdz')
        cache_path = None  # None → cache concept N/A (native USD, materials, …)
        if entry.uses_plant_geo():
            # Native-USD plants never get a bake cache — no cache concept, no red row.
            if not (entry.metadata.get('usd_vars') or is_native_usd):
                cache_path = self._find_plant_cache(entry)
        elif entry.asset_type == 'model' and file_path and not is_native_usd:
            if usd_baker.is_bakeable(file_path):
                cache_path = self._find_model_cache(entry)
        rows = []
        if cache_path:
            rows.append(('Cache', 'Cached · ' + self._cache_loc(cache_path), 'success'))
        elif cache_path is not None:
            rows.append(('Cache', 'Not cached', 'error'))
        rows.extend(self._usd_rows(entry, cache_path))
        self._fill_kv_grid(self._usd_grid, self._usd_grid_host, rows)
        self._usd_wrap.setVisible(bool(rows))

    def _usd_rows(self, entry: AssetEntry, cache_path) -> list:
        """USD structural rows (Prim / Variants / Payloads / Materials) read from
        the cache path already resolved by _refresh_usd_section (or the native USD
        file). cache_path is None for non-cacheable types; '' for not-yet-cached."""
        file_path = entry.metadata.get('file', '')
        ext = os.path.splitext(file_path)[1].lower() if file_path else ''
        if ext in ('.usd', '.usda', '.usdc', '.usdz') and file_path:
            return self._usd_info(file_path)
        return self._usd_info(cache_path) if cache_path else []

    def _clear(self):
        self._current_entry = None
        self.clear_prefetch_status()
        self._thumb_pixmap = None
        self._thumbnail.clear()
        self._thumbnail.setText('No asset selected.')
        self._set_name_text('')
        self._meta_label.setText('')
        self._usd_wrap.setVisible(False)
        self._versions_wrap.setVisible(False)
        self._presets_wrap.setVisible(False)
        self._maps_wrap.setVisible(False)
        self._sbsar_wrap.setVisible(False)
        self._load_btn.setVisible(True)
        self._sync_status_label.setVisible(False)
        self._fill_kv_grid(self._usd_grid, self._usd_grid_host, [])
        self._populate_info_grid(None)
        self._refresh_tag_pills(None)
        self._load_btn.setEnabled(False)
        for w in (self._lod_combo, self._lop_import_combo,
                  self._res_combo, self._uv_combo,
                  self._instance_method_combo, self._palette_interp_combo,
                  self._material_only_check, self._force_material_check,
                  self._force_atlas_check, self._instances_check, self._single_usd_node_check,
                  self._loop_check, self._pack_models_row):
            w.setVisible(False)
        self._refresh_settings_section_header()
        self._queue_rescale_thumbnail()

    def _fill_kv_grid(self, grid, host, rows):
        """Rebuild an aligned key/value grid (UI_SYSTEM §19) — muted key in
        column 0, left-aligned value in its own column 1; host hides when empty.
        A row is (key, value) or (key, value, state) — state colours the value
        via status_text_style (§12)."""
        self._clear_layout(grid)
        host.setVisible(bool(rows))
        for r, row in enumerate(rows):
            key, value = row[0], row[1]
            state = row[2] if len(row) > 2 else None
            k = QLabel(key)
            k.setStyleSheet(theme.muted_label_style())
            grid.addWidget(k, r, 0, _ALIGN_LEFT | _ALIGN_TOP)
            v = QLabel(value)
            v.setWordWrap(True)
            v.setAlignment(_ALIGN_LEFT | _ALIGN_TOP)
            if state:
                v.setStyleSheet(status_text_style(theme, state))
            grid.addWidget(v, r, 1)

    def _populate_info_grid(self, entry: Optional[AssetEntry]):
        rows = self._info_rows(entry) if entry is not None else []
        self._fill_kv_grid(self._info_grid, self._info_grid_host, rows)

    def _info_rows(self, entry: AssetEntry) -> list:
        """Non-USD key/value rows for the Asset Info grid. USD structural info
        lives in its own section (see _usd_rows)."""
        rows = []

        if entry.asset_type == 'palette':
            count = entry.metadata.get('palette_count', 0)
            if count:
                rows.append(('Colors', str(count)))
            return rows

        # Node tree info
        if entry.asset_type == 'node_tree':
            meta = entry.metadata.get('node_tree_meta', {})
            if meta.get('is_material_preset'):
                rows.append(('Type', 'Preset'))
                if meta.get('root_network_type'):
                    rows.append(('Target Node', str(meta['root_network_type'])))
            else:
                if meta.get('root_network_type'):
                    rows.append(('Network', str(meta['root_network_type'])))
                if meta.get('node_count') is not None:
                    rows.append(('Nodes', str(meta['node_count'])))
        elif entry.asset_type == 'hdri':
            versions = entry.metadata.get('hdri_versions') or []
            if len(versions) > 1:
                rows.append(('Versions', ', '.join(v.get('label', '') for v in versions if v.get('label'))))
        elif entry.asset_type == 'pbr':
            channels = entry.metadata.get('channels')
            if channels:
                rows.append(('Maps', str(len(channels))))
            resolutions = entry.metadata.get('resolutions')
            if resolutions:
                rows.append(('Resolutions', ', '.join(str(r) for r in resolutions)))
        elif entry.asset_type == 'material':
            channels = entry.metadata.get('channels')
            if channels:
                rows.append(('Channels', ', '.join(sorted(channels.keys()))))
            else:
                params = entry.metadata.get('params', {})
                ss = params.get('standard_surface', {})
                if ss:
                    specular = ss.get('specular')
                    ior = ss.get('specular_IOR')
                    if specular is not None:
                        rows.append(('Specular', '{:.2f}'.format(specular)))
                    if ior is not None:
                        rows.append(('IOR', '{:.2f}'.format(ior)))
                nm = params.get('normal_map', {})
                if nm:
                    strength = nm.get('strength')
                    if strength is not None:
                        rows.append(('Normal strength', '{:.2f}'.format(strength)))

        if entry.metadata.get('is_sequence'):
            fr = entry.metadata.get('frame_range')
            if fr:
                rows.append(('Frames', '{}-{}'.format(fr[0], fr[1])))
        if entry.metadata.get('is_udim'):
            tiles = entry.metadata.get('udim_tiles') or []
            rows.append(('UDIM tiles', str(len(tiles))))
        return rows

    def _refresh_lod_combo(self, entry: AssetEntry):
        lods = entry.metadata.get('lods', [])
        visible = bool(lods)
        self._lod_combo.setVisible(visible)
        if not visible:
            return
        self._lod_combo.blockSignals(True)
        self._lod_combo.clear()
        for lod in lods:
            lod_num = lod['lod']
            normal_tag = ' + normal' if lod.get('normal') else ''
            label = lod.get('label') or 'LOD {}'.format(lod_num)
            self._lod_combo.addItem(label + normal_tag)
        # Default pick per Preferences → Import 'Default LOD' ('label' marks the
        # High/source entry; 'lowest' means the highest-numbered real LOD).
        default_lod = getattr(self, '_default_lod', 'lod0')
        idx = 0
        if default_lod == 'high':
            idx = next((i for i, d in enumerate(lods) if d.get('label')), 0)
        elif default_lod == 'lowest':
            nums = [(d['lod'], i) for i, d in enumerate(lods) if not d.get('label')]
            if nums:
                idx = max(nums)[1]
        selected = entry.metadata.get('selected_lod')
        idx = next((i for i, d in enumerate(lods) if d['lod'] == selected), idx)
        self._lod_combo.setCurrentIndex(idx)
        self._lod_combo.blockSignals(False)
        # Initialise selected_lod so texture picker knows which LOD to target;
        # 'file' must follow the combo or a prior LOD switch silently loads the
        # wrong LOD (mirrors _on_lod_changed).
        if lods:
            chosen = lods[idx]
            entry.metadata['selected_lod'] = chosen['lod']
            if 'fbx' in chosen:
                entry.metadata['file'] = chosen['fbx']

    def _on_lod_changed(self, index: int):
        if self._current_entry is None:
            return
        lods = self._current_entry.metadata.get('lods', [])
        if 0 <= index < len(lods):
            lod = lods[index]
            if 'fbx' in lod:  # plain 3d asset — update the active file path
                self._current_entry.metadata['file'] = lod['fbx']
            self._current_entry.metadata['selected_lod'] = lod['lod']

            def apply_one(entry):
                # by LOD NUMBER — each card follows with its own file for
                # that LOD; a card without that LOD keeps its pick
                for other in entry.metadata.get('lods', []):
                    if other.get('lod') == lod['lod']:
                        if 'fbx' in other:
                            entry.metadata['file'] = other['fbx']
                        entry.metadata['selected_lod'] = other['lod']
                        return True
                return False

            self._apply_to_selection(apply_one)
            # Cache existence + info text are LOD-specific for plants now,
            # so refresh so the panel reflects the newly-selected LOD.
            self._populate_info_grid(self._current_entry)
            self._refresh_usd_section(self._current_entry)
            self._refresh_lop_import_combo(self._current_entry)

    def _lop_import_eligibility(self, entry: AssetEntry, need_cache: bool = False):
        """Per-entry import-mode facts, shared by the combo refresh and the
        multi-selection propagation: ``(is_native_usd, cb_enabled, has_cache,
        scatter_selected)``. The combo enables a mode for the inspected card
        from these; a multi-select edit applies it only to selected cards the
        SAME facts allow — an ineligible card keeps its working mode instead
        of later skipping its load (e.g. 'cached' without a cache on disk).
        *need_cache* gates the cache probe: it touches the filesystem, and a
        NAS-backed selection multiplies it per card on the UI thread, so only
        the mode that needs it asks for it."""
        from . import usd_baker
        file_path = entry.metadata.get('file', '')
        ext = os.path.splitext(file_path)[1].lower() if file_path else ''
        is_native_usd = ext in ('.usd', '.usda', '.usdc', '.usdz')
        # Component Builder / Rebuild USD are available for single-file
        # models and all plants (variant-set path handles them).
        cb_enabled = False
        has_cache = False
        if entry.uses_plant_geo():
            cb_enabled = True
            if need_cache:
                has_cache = bool(self._find_plant_cache(entry))
        elif entry.asset_type == 'model' and file_path and not is_native_usd:
            if usd_baker.is_bakeable(file_path):
                cb_enabled = True
                if need_cache:
                    has_cache = bool(self._find_model_cache(entry))
        scatter_selected = (
            self._scatter_instances_available
            and entry.asset_type in ('model', 'plant')
            and entry.metadata.get('create_instances', False)
            and entry.metadata.get('instance_method', self._default_instance_method)
            == SCATTER_INSTANCES)
        return is_native_usd, cb_enabled, has_cache, scatter_selected

    def _lop_mode_usable(self, entry: AssetEntry, mode: str) -> bool:
        """Would the combo ENABLE *mode* for *entry*?"""
        is_native_usd, cb_enabled, has_cache, scatter_selected = \
            self._lop_import_eligibility(entry, need_cache=(mode == 'cached'))
        if mode == 'auto':
            return True
        if mode == 'sopcreate':
            return not is_native_usd and not scatter_selected
        if mode in ('component_builder', 'rebuild_usd'):
            return cb_enabled
        if mode == 'cached':
            return has_cache
        return False

    def _refresh_lop_import_combo(self, entry: AssetEntry):
        """Show/hide the LOP Import combo for bakeable model/plant assets."""
        file_path = entry.metadata.get('file', '')
        ext = os.path.splitext(file_path)[1].lower() if file_path else ''
        is_native_usd, cb_enabled, has_cache, scatter_selected = \
            self._lop_import_eligibility(entry, need_cache=True)
        # show the combo for plants, bakeable models, and native USD —
        # native USD enables only Auto (follows USD Import As pref)
        visible = bool(entry.uses_plant_geo()
                       or (entry.asset_type == 'model' and file_path
                           and (is_native_usd or cb_enabled)))

        self._lop_import_combo.setVisible(visible)
        self._single_usd_node_check.setVisible(visible)
        if not visible:
            return

        self._lop_import_combo.blockSignals(True)
        model = self._lop_import_combo.model()
        # Index layout: 0=Auto, 1=SOP Create, 2=Component Builder,
        # 3=Build USD, 4=Use Cached USD.
        sop_create_item = model.item(1)  # SOP Create
        if sop_create_item is not None:
            scatter_selected = (
                self._scatter_instances_available
                and entry.asset_type in ('model', 'plant')
                and entry.metadata.get('create_instances', False)
                and entry.metadata.get('instance_method', self._default_instance_method)
                == SCATTER_INSTANCES)
            sop_create_item.setEnabled(
                visible and not is_native_usd and not scatter_selected)
        # Rigged uses sopcharacterimport, not componentgeometry: relabel the two build rows "USD Skel" (live) / "Bake USD"; reset explicitly since the combo is shared.
        from .asset_loader import _is_rigged_fbx_entry
        try:
            rigged = _is_rigged_fbx_entry(entry, ext)
        except PermissionError:
            rigged = False
        self._lop_import_combo.setItemText(2, 'USD Skel' if rigged else 'Component Builder')
        self._lop_import_combo.setItemData(2, 'component_builder')
        self._lop_import_combo.setItemText(3, 'Bake USD' if rigged else 'Build USD')
        self._lop_import_combo.setItemData(3, 'rebuild_usd')
        cb_item = model.item(2)
        if cb_item is not None:
            cb_item.setEnabled(cb_enabled)
        rebuild_item = model.item(3)
        if rebuild_item is not None:
            rebuild_item.setEnabled(cb_enabled)
        try:
            self._lop_import_combo.view().setRowHidden(2, False)
            self._lop_import_combo.view().setRowHidden(3, False)
        except Exception:
            pass
        cached_item = model.item(4)  # Use Cached USD
        if cached_item is not None:
            cached_item.setEnabled(has_cache)

        current_mode = entry.metadata.get('lop_import_mode', 'auto')
        restore_idx = 0
        found_disabled = False
        for i in range(self._lop_import_combo.count()):
            if self._lop_import_combo.itemData(i) == current_mode:
                item = model.item(i)
                if item is not None and item.isEnabled():
                    restore_idx = i
                else:
                    found_disabled = True
                break
        if found_disabled:
            for i in range(self._lop_import_combo.count()):
                item = model.item(i)
                if item is not None and item.isEnabled():
                    restore_idx = i
                    break
        self._lop_import_combo.setCurrentIndex(restore_idx)
        if not found_disabled:
            # A transiently-disabled mode (renderer switch / deleted cache) keeps the
            # user's persisted pick; the loader falls back gracefully at load time.
            entry.metadata['lop_import_mode'] = self._lop_import_combo.itemData(restore_idx) or 'auto'
        self._lop_import_combo.blockSignals(False)

    def _on_lop_import_changed(self, index: int):
        if self._current_entry is None:
            return
        data = self._lop_import_combo.itemData(index) or 'auto'

        def apply_one(entry):
            if self._lop_mode_usable(entry, data):
                entry.metadata['lop_import_mode'] = data
                return True
            return False

        self._apply_to_selection(apply_one)
        self._current_entry.metadata['lop_import_mode'] = data

    def _refresh_instances_check(self, entry: AssetEntry):
        """Show Create Instances (atlas/model/plant) and stamp the sticky default onto entry.metadata."""
        visible = entry.asset_type in ('atlas', 'model', 'plant')
        self._instances_check.setVisible(visible)
        if not visible:
            return
        abc_seq = _entry_is_abc_sequence(entry)
        self._instances_check.setEnabled(not abc_seq)  # baseline; Material Only disables it in _refresh_load_material_btn
        if abc_seq:
            self._instances_check.setToolTip(
                'Unavailable for .abc sequences — each per-instance offset needs its '
                'own archive open, which is too slow to be usable. Bake to a '
                '.bgeo/.bgeo.sc sequence to use Create Instances.')
            entry.metadata['create_instances'] = False
        else:
            self._instances_check.setToolTip('Adds an editable scatter setup alongside the asset.')
            entry.metadata['create_instances'] = bool(self._default_create_instances)
        self._instances_check.blockSignals(True)
        self._instances_check.setChecked(bool(entry.metadata['create_instances']))
        self._instances_check.blockSignals(False)
        self._refresh_instance_method_combo(entry)
        self._refresh_pack_models_row(entry)

    def _refresh_instance_method_combo(self, entry: AssetEntry):
        visible = (self._scatter_instances_available
                   and entry.asset_type in ('model', 'plant')
                   and self._instances_check.isChecked())
        self._instance_method_combo.setVisible(visible)
        if not visible:
            return
        entry.metadata['instance_method'] = self._default_instance_method
        index = self._instance_method_combo.findData(self._default_instance_method)
        self._instance_method_combo.blockSignals(True)
        self._instance_method_combo.setCurrentIndex(max(0, index))
        self._instance_method_combo.blockSignals(False)

    def stamp_sticky_defaults(self, entries):
        """Stamp the sticky create_instances/instance_method onto a batch never individually previewed."""
        for e in entries:
            if getattr(e, 'asset_type', None) in ('atlas', 'model', 'plant'):
                e.metadata['create_instances'] = (bool(self._default_create_instances)
                                                    and not _entry_is_abc_sequence(e))
                e.metadata['instance_method'] = self._default_instance_method
            elif getattr(e, 'asset_type', None) == 'palette':
                e.metadata['palette_interp'] = self._default_palette_interp

    def _on_instances_toggled(self, checked: bool):
        if self._current_entry is None:
            return
        self._default_create_instances = bool(checked)
        self._current_entry.metadata['create_instances'] = bool(checked)
        self._refresh_instance_method_combo(self._current_entry)
        self._refresh_pack_models_row(self._current_entry)
        self._refresh_lop_import_combo(self._current_entry)
        self._refresh_settings_section_header()

    def _on_single_usd_node_toggled(self, checked: bool):
        self._default_single_usd_node = bool(checked)

    def _refresh_pack_models_row(self, entry: AssetEntry):
        """Show the kit picker for a BAKED pack, on either instance method.

        Before the first import a kit is indistinguishable from any other FBX
        without a ~5s geometry load — ``pack_card_paths`` answers off the bake.
        """
        from . import usd_catalog
        paths = (usd_catalog.pack_card_paths(entry)
                 if entry.metadata.get('create_instances') else [])
        self._pack_models_row.setVisible(bool(paths))
        if not paths:
            entry.metadata.pop('pack_models', None)
            return
        # absent means all; a LIST is a real choice, empty included
        stored = entry.metadata.get('pack_models')
        if stored is not None:
            entry.metadata['pack_models'] = [p for p in stored if p in paths]
        self._quiet_check(self._pack_models_check, stored is not None)
        self._refresh_pack_models_count(entry, paths)

    def _refresh_pack_models_count(self, entry: AssetEntry, paths=None):
        if paths is None:
            from . import usd_catalog
            paths = usd_catalog.pack_card_paths(entry)
        chosen = entry.metadata.get('pack_models')
        picked = len(paths) if chosen is None else len(chosen)
        self._pack_models_status.setVisible(chosen is not None)
        self._pack_models_count.setText(
            '{} of {} models ·'.format(picked, len(paths)))

    def _on_pack_models_toggled(self, checked: bool):
        if self._current_entry is None:
            return
        entry = self._current_entry
        if not checked:
            entry.metadata.pop('pack_models', None)
            self._refresh_pack_models_count(entry)
            return
        # ticking the box IS the choice, so seed it — checked must never mean "nothing stored"
        from . import usd_catalog
        if entry.metadata.get('pack_models') is None:
            entry.metadata['pack_models'] = list(usd_catalog.pack_card_paths(entry))
        self._refresh_pack_models_count(entry)
        self._open_pack_picker()

    def _open_pack_picker(self):
        from .pack_picker import show_picker
        entry = self._current_entry
        show_picker(entry, entry.metadata.get('pack_models'),
                    self._on_pack_models_picked)

    def _on_pack_models_picked(self, entry: AssetEntry, chosen):
        entry.metadata['pack_models'] = list(chosen)
        if entry is self._current_entry:
            self._quiet_check(self._pack_models_check, True)
            self._refresh_pack_models_count(entry)

    def _on_instance_method_changed(self, index: int):
        if self._current_entry is None:
            return
        method = self._instance_method_combo.itemData(index) or DEFAULT
        self._default_instance_method = method
        self._current_entry.metadata['instance_method'] = method
        self._refresh_pack_models_row(self._current_entry)
        self._refresh_lop_import_combo(self._current_entry)

    def _refresh_palette_interp_combo(self, entry: AssetEntry):
        visible = entry.asset_type == 'palette'
        self._palette_interp_combo.setVisible(visible)
        if not visible:
            return
        entry.metadata['palette_interp'] = self._default_palette_interp
        index = self._palette_interp_combo.findData(self._default_palette_interp)
        self._palette_interp_combo.blockSignals(True)
        self._palette_interp_combo.setCurrentIndex(max(0, index))
        self._palette_interp_combo.blockSignals(False)

    def _on_palette_interp_changed(self, index: int):
        if self._current_entry is None:
            return
        value = (self._palette_interp_combo.itemData(index)
                 or DEFAULT_PALETTE_INTERP)
        self._default_palette_interp = value
        self._current_entry.metadata['palette_interp'] = value

    def _refresh_loop_check(self, entry: AssetEntry):
        """Show Loop only for an entry that bakes to an animated USD — a per-asset
        fact the user asserts about the clip, not a style preference, so no sticky
        default."""
        from .asset_loader import is_animated_model_entry
        try:
            visible = is_animated_model_entry(entry)
        except PermissionError:
            visible = False
        self._loop_check.setVisible(visible)
        if not visible:
            return
        self._loop_check.blockSignals(True)
        self._loop_check.setChecked(bool(entry.metadata.get('loop', False)))
        self._loop_check.blockSignals(False)

    def _on_loop_toggled(self, checked: bool):
        if self._current_entry is None:
            return
        from .asset_loader import is_animated_model_entry
        self._current_entry.metadata['loop'] = bool(checked)

        def apply_one(entry):
            if not is_animated_model_entry(entry):
                return False
            entry.metadata['loop'] = bool(checked)
            return True

        self._apply_to_selection(apply_one)

    def _refresh_res_combo(self, entry: AssetEntry):
        if entry.asset_type == 'hdri' and (entry.metadata or {}).get('hdri_versions'):
            self._res_combo.setVisible(False)
            return
        resolutions = entry.metadata.get('resolutions', [])
        if entry.asset_type == 'pbr' and len(resolutions) > 1:
            self._res_combo.setVisible(False)
            return
        resolutions = entry.metadata.get('resolutions', [])
        visible = len(resolutions) > 1
        self._res_combo.setVisible(visible)
        if not visible:
            return
        self._res_combo.blockSignals(True)
        self._res_combo.clear()
        for res in resolutions:
            self._res_combo.addItem(res)
        current = entry.metadata.get('selected_resolution', '')
        if current and current in resolutions:
            self._res_combo.setCurrentText(current)
        else:
            self._res_combo.setCurrentIndex(0)
            entry.metadata['selected_resolution'] = resolutions[0]
        self._res_combo.blockSignals(False)

    def _on_res_changed(self, index: int):
        if self._current_entry is None:
            return
        resolutions = self._current_entry.metadata.get('resolutions', [])
        if 0 <= index < len(resolutions):
            res = resolutions[index]
            self._current_entry.metadata['selected_resolution'] = res

            def apply_one(entry):
                # by resolution NAME — a card without that option keeps its pick
                if res in entry.metadata.get('resolutions', []):
                    entry.metadata['selected_resolution'] = res
                    return True
                return False

            self._apply_to_selection(apply_one)
            if self._current_entry.asset_type == 'pbr':
                self._refresh_maps_section(self._current_entry)
                from .libraries.user import pbr_basecolor_path
                bc = pbr_basecolor_path(self._current_entry)
                if bc:
                    self._set_thumbnail(bc)

    def set_renderer(self, renderer_name: str):
        self._renderer_name = renderer_name
        self._lock_size = None
        if self._current_entry is not None:
            self._refresh_lop_import_combo(self._current_entry)
            self._refresh_usd_section(self._current_entry)
            self._refresh_settings_section_header()
            self._queue_rescale_thumbnail()

    def set_default_uv_mode(self, mode: str):
        """Update the panel-level default UV mode (mirrors the Preferences setting)."""
        self._uv_mode_default = mode
        if self._current_entry is not None:
            self._refresh_uv_combo(self._current_entry)

    def _refresh_uv_combo(self, entry: AssetEntry):
        visible = entry.asset_type in ('material', 'atlas')
        self._uv_combo.setVisible(visible)
        if not visible:
            return
        self._uv_combo.blockSignals(True)
        saved = entry.metadata.get('uv_mode', self._uv_mode_default)
        for i in range(self._uv_combo.count()):
            if self._uv_combo.itemData(i) == saved:
                self._uv_combo.setCurrentIndex(i)
                break
        else:
            self._uv_combo.setCurrentIndex(0)
            saved = self._uv_combo.itemData(0)
        entry.metadata['uv_mode'] = saved
        self._uv_combo.blockSignals(False)

    def _on_uv_mode_changed(self, index: int):
        if self._current_entry is None:
            return
        value = self._uv_combo.itemData(index)
        self._current_entry.metadata['uv_mode'] = value

        def apply_one(entry):
            entry.metadata['uv_mode'] = value
            return True

        self._apply_to_selection(apply_one)

    def _on_material_only_toggled(self, checked: bool):
        if self._current_entry is not None:
            self._current_entry.metadata['material_only'] = bool(checked)

            def apply_one(entry):
                entry.metadata['material_only'] = bool(checked)
                return True

            self._apply_to_selection(apply_one)
        # the sticky Create Instances interplay stays session-wide — its own
        # mechanism already follows every load target
        if checked:
            self._instances_check.setChecked(False)
        self._instances_check.setEnabled(not checked)

    def _on_force_material_toggled(self, checked: bool):
        if self._current_entry is not None:
            self._current_entry.metadata['force_material'] = bool(checked)

            def apply_one(entry):
                entry.metadata['force_material'] = bool(checked)
                return True

            self._apply_to_selection(apply_one)

    def _on_force_atlas_toggled(self, checked: bool):
        if self._current_entry is not None:
            self._current_entry.metadata['force_atlas'] = bool(checked)

            def apply_one(entry):
                entry.metadata['force_atlas'] = bool(checked)
                return True

            self._apply_to_selection(apply_one)

    def _on_load_clicked(self):
        if self._current_entry is not None:
            if self._material_only_check.isVisible() and self._material_only_check.isChecked():
                self.material_load_requested.emit(self._current_entry)
            else:
                if self._force_material_check.isVisible() and self._force_material_check.isChecked():
                    self._current_entry.metadata['_force_material'] = True
                if self._force_atlas_check.isVisible() and self._force_atlas_check.isChecked():
                    self._current_entry.metadata['_force_atlas'] = True
                self.load_requested.emit(self._current_entry)

    # ------------------------------------------------------------------
    # Versions section (HDRI resolutions & PBR variants/resolutions)
    # ------------------------------------------------------------------

    @staticmethod
    def _versions_for_entry(entry: Optional[AssetEntry]) -> list:
        if entry is None:
            return []
        md = entry.metadata or {}
        if entry.asset_type == 'hdri':
            return list(md.get('hdri_versions') or ())
        if entry.asset_type == 'pbr':
            resolutions = list(md.get('resolutions') or ())
            if len(resolutions) < 2:
                return []
            channels = md.get('channels') or {}
            out = []
            for res_lbl in resolutions:
                bc = ''
                first_p = ''
                for ch, rmap in channels.items():
                    if not isinstance(rmap, dict) or res_lbl not in rmap:
                        continue
                    p = rmap[res_lbl]
                    if not first_p and p:
                        first_p = p
                    if str(ch).lower() in ('basecolor', 'albedo', 'diffuse', 'color') and p:
                        bc = p
                        break
                out.append({
                    'label': str(res_lbl),
                    'resolution': str(res_lbl),
                    'file': bc or first_p,
                    'preview': bc or first_p,
                })
            return out
        return []

    def _refresh_versions_section(self, entry: Optional[AssetEntry]):
        versions = self._versions_for_entry(entry)
        if len(versions) < 2:
            self._versions_wrap.setVisible(False)
            return
        self._versions_wrap.setVisible(True)
        self._versions_list.blockSignals(True)
        self._versions_list.clear()
        _user_role = Qt.ItemDataRole.UserRole if _PYSIDE6 else Qt.UserRole
        selected_label = (entry.metadata or {}).get('selected_resolution', '') or versions[0].get('label', '')
        selected_row = 0
        for idx, ver in enumerate(versions):
            v_label = str(ver.get('label') or ver.get('resolution') or f'Version {idx + 1}')
            item = QListWidgetItem(v_label)
            item.setData(_user_role, v_label)
            if ver.get('file'):
                item.setToolTip(ver['file'])
            self._versions_list.addItem(item)
            if v_label == selected_label:
                selected_row = idx
        chosen = versions[selected_row]
        entry.metadata['selected_resolution'] = chosen.get('label', '')
        if entry.asset_type == 'hdri' and chosen.get('file'):
            entry.metadata['file'] = chosen['file']
        self._versions_list.setCurrentRow(selected_row)
        row_h = max(24, self.fontMetrics().height() + 8)
        total_h = min(140, max(32, self._versions_list.count() * row_h + 6))
        self._versions_list.setFixedHeight(total_h)
        self._versions_list.blockSignals(False)

    def _on_version_row_changed(self, row: int):
        if self._current_entry is None or row < 0:
            return
        versions = self._versions_for_entry(self._current_entry)
        if not (0 <= row < len(versions)):
            return
        ver = versions[row]
        v_label = ver.get('label', '')
        self._current_entry.metadata['selected_resolution'] = v_label
        if self._current_entry.asset_type == 'hdri' and ver.get('file'):
            self._current_entry.metadata['file'] = ver['file']

        def apply_one(entry):
            for other in self._versions_for_entry(entry):
                if other.get('label') == v_label:
                    entry.metadata['selected_resolution'] = v_label
                    if entry.asset_type == 'hdri' and other.get('file'):
                        entry.metadata['file'] = other['file']
                    return True
            return False

        self._apply_to_selection(apply_one)
        self._populate_info_grid(self._current_entry)
        self._meta_label.setText(self._build_type_line(self._current_entry))
        if self._current_entry.asset_type == 'pbr':
            self._refresh_maps_section(self._current_entry)
            from .libraries.user import pbr_basecolor_path
            bc = pbr_basecolor_path(self._current_entry)
            if bc:
                self._set_thumbnail(bc, False, None)
        elif ver.get('preview'):
            self._set_thumbnail(ver['preview'], False, None)

    def _on_version_context_menu(self, pos):
        if self._current_entry is None or self._current_entry.asset_type not in ('hdri', 'pbr'):
            return
        item = self._versions_list.itemAt(pos)
        if item is None:
            return
        _user_role = Qt.ItemDataRole.UserRole if _PYSIDE6 else Qt.UserRole
        v_label = item.data(_user_role) or item.text()
        if not v_label:
            return
        versions = self._versions_for_entry(self._current_entry)
        ver = next((v for v in versions if v.get('label') == v_label), None)
        if not ver:
            return
        menu = QMenu(self)
        copy_act = menu.addAction(f'Copy {v_label} Path')
        del_act = None
        if len(versions) > 1:
            menu.addSeparator()
            del_act = menu.addAction(f'Delete {v_label}...')
        global_pos = self._versions_list.viewport().mapToGlobal(pos)
        chosen = menu.exec(global_pos) if _PYSIDE6 else menu.exec_(global_pos)
        if chosen == copy_act and ver.get('file'):
            try:
                from PySide6.QtGui import QGuiApplication
            except ImportError:
                from PySide2.QtGui import QGuiApplication
            from .library_folder_dialog import relativize_path_to_library_var
            QGuiApplication.clipboard().setText(relativize_path_to_library_var(ver['file']))
        elif del_act is not None and chosen == del_act:
            self._delete_version(v_label)

    def _delete_selected_version(self):
        item = self._versions_list.currentItem()
        if item is None:
            return
        _user_role = Qt.ItemDataRole.UserRole if _PYSIDE6 else Qt.UserRole
        v_label = item.data(_user_role) or item.text()
        if v_label:
            self._delete_version(v_label)

    def _delete_version(self, v_label: str):
        entry = self._current_entry
        if entry is None or entry.asset_type not in ('hdri', 'pbr'):
            return
        if not is_writable_library(entry.library):
            return
        versions = self._versions_for_entry(entry)
        if len(versions) <= 1:
            return
        ver = next((v for v in versions if v.get('label') == v_label), None)
        if not ver or not ver.get('file'):
            return
        try:
            import hou
            if hou.isUIAvailable():
                kind_lbl = 'HDRI' if entry.asset_type == 'hdri' else 'Material'
                choice = hou.ui.displayMessage(
                    f"Move {kind_lbl} version '{v_label}' to the Recycle Bin?\n\n{ver['file']}",
                    buttons=('Delete', 'Cancel'),
                    severity=hou.severityType.Warning,
                    default_choice=1,
                    close_choice=1,
                    title=f'Delete {kind_lbl} Version [Soul]',
                )
                if choice != 0:
                    return
        except Exception:
            pass
        deleted = delete_version_from_entry(entry, v_label)
        self._refresh_versions_section(entry)
        self._populate_info_grid(entry)
        self._meta_label.setText(self._build_type_line(entry))
        if entry.asset_type == 'pbr':
            self._refresh_maps_section(entry)
            from .libraries.user import pbr_basecolor_path
            bc = pbr_basecolor_path(entry)
            if bc:
                self._set_thumbnail(bc, False, None)
        elif entry.preview_path:
            self._set_thumbnail(entry.preview_path, False, None)
        if deleted:
            self.variant_deleted.emit(entry, deleted)

    # ------------------------------------------------------------------
    # Presets section
    # ------------------------------------------------------------------

    def refresh_presets(self):
        """Re-read presets from disk for the currently inspected entry."""
        if self._current_entry is not None:
            self._refresh_presets_section(self._current_entry)
            self._queue_rescale_thumbnail()

    def _refresh_presets_section(self, entry: Optional[AssetEntry]):
        if entry is None or entry.asset_type in ('folder', 'palette', 'hdri', 'texture', 'pbr'):
            self._presets_wrap.setVisible(False)
            return
        from .asset_loader import preset_key_path
        from soul_pipeline import material_presets
        key_path = preset_key_path(entry)
        if not key_path:
            self._presets_wrap.setVisible(False)
            return
        presets = material_presets.list_asset_presets(key_path)
        self._presets_wrap.setVisible(True)
        self._presets_list.blockSignals(True)
        self._presets_list.clear()
        default_item = QListWidgetItem('Default')
        _user_role = Qt.ItemDataRole.UserRole if _PYSIDE6 else Qt.UserRole
        default_item.setData(_user_role, 'Default')
        self._presets_list.addItem(default_item)
        selected_name = (entry.metadata or {}).get('selected_preset', 'Default') or 'Default'
        selected_row = 0
        for idx, p in enumerate(presets, start=1):
            pname = str(p.get('name') or f'Preset {idx}')
            item = QListWidgetItem(pname)
            item.setData(_user_role, pname)
            self._presets_list.addItem(item)
            if pname == selected_name:
                selected_row = idx
        if selected_row == 0 and selected_name != 'Default':
            entry.metadata['selected_preset'] = 'Default'
        else:
            entry.metadata['selected_preset'] = selected_name
        self._presets_list.setCurrentRow(selected_row)
        row_h = max(24, self.fontMetrics().height() + 8)
        total_h = min(140, max(32, self._presets_list.count() * row_h + 6))
        self._presets_list.setFixedHeight(total_h)
        self._presets_list.blockSignals(False)

    def _on_preset_row_changed(self, row: int):
        if self._current_entry is None or row < 0:
            return
        item = self._presets_list.item(row)
        if item is None:
            return
        _user_role = Qt.ItemDataRole.UserRole if _PYSIDE6 else Qt.UserRole
        preset_name = item.data(_user_role) or item.text() or 'Default'
        self._current_entry.metadata['selected_preset'] = preset_name

        def apply_one(entry):
            entry.metadata['selected_preset'] = preset_name
            return True

        self._apply_to_selection(apply_one)

    def _on_preset_context_menu(self, pos):
        if self._current_entry is None:
            return
        item = self._presets_list.itemAt(pos)
        if item is None:
            return
        _user_role = Qt.ItemDataRole.UserRole if _PYSIDE6 else Qt.UserRole
        preset_name = item.data(_user_role) or item.text()
        if not preset_name or preset_name == 'Default':
            return
        from .asset_loader import preset_key_path
        from soul_pipeline import material_presets
        key_path = preset_key_path(self._current_entry)
        if not key_path:
            return
        menu = QMenu(self)
        rename_act = menu.addAction('Rename Preset...')
        delete_act = menu.addAction('Delete Preset')
        global_pos = self._presets_list.viewport().mapToGlobal(pos)
        chosen = menu.exec(global_pos) if _PYSIDE6 else menu.exec_(global_pos)
        if chosen == rename_act:
            try:
                import hou
                btn, values = hou.ui.readInput(
                    f"New name for preset '{preset_name}':",
                    buttons=('Rename', 'Cancel'),
                    severity=hou.severityType.Message,
                    default_choice=0,
                    close_choice=1,
                    title='Rename Preset',
                    initial_contents=preset_name,
                )
                new_name = (values[0] if values else '').strip()
                if btn == 0 and new_name and new_name != preset_name and new_name.lower() != 'default':
                    if material_presets.rename_asset_preset(key_path, preset_name, new_name):
                        if self._current_entry.metadata.get('selected_preset') == preset_name:
                            self._current_entry.metadata['selected_preset'] = new_name
                        self.refresh_presets()
            except Exception:
                pass
        elif chosen == delete_act:
            self._delete_preset(preset_name)

    def _delete_selected_preset(self):
        item = self._presets_list.currentItem()
        if item is None:
            return
        _user_role = Qt.ItemDataRole.UserRole if _PYSIDE6 else Qt.UserRole
        preset_name = item.data(_user_role) or item.text()
        if preset_name and preset_name != 'Default':
            self._delete_preset(preset_name)

    def _delete_preset(self, preset_name: str):
        if self._current_entry is None or not preset_name or preset_name == 'Default':
            return
        from .asset_loader import preset_key_path
        from soul_pipeline import material_presets
        key_path = preset_key_path(self._current_entry)
        if not key_path:
            return
        try:
            import hou
            if hou.isUIAvailable():
                choice = hou.ui.displayMessage(
                    f"Delete preset '{preset_name}'?",
                    buttons=('Delete', 'Cancel'),
                    severity=hou.severityType.Warning,
                    default_choice=1,
                    close_choice=1,
                    title='Delete Preset',
                )
                if choice != 0:
                    return
            if material_presets.delete_asset_preset(key_path, preset_name):
                if self._current_entry.metadata.get('selected_preset') == preset_name:
                    self._current_entry.metadata['selected_preset'] = 'Default'
                self.refresh_presets()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Maps section (PBR assets)
    # ------------------------------------------------------------------

    def _refresh_maps_section(self, entry: Optional[AssetEntry]):
        if entry is None or entry.asset_type != 'pbr':
            self._maps_wrap.setVisible(False)
            return
        from .libraries.user import ordered_pbr_maps
        maps = ordered_pbr_maps(entry)
        if not maps:
            self._maps_wrap.setVisible(False)
            return
        self._maps_wrap.setVisible(True)
        self._maps_list.blockSignals(True)
        self._maps_list.clear()
        _user_role = Qt.ItemDataRole.UserRole if _PYSIDE6 else Qt.UserRole
        selected_row = 0
        for idx, (ch, label, path) in enumerate(maps):
            item = QListWidgetItem(label)
            item.setData(_user_role, (ch, label, path))
            if path:
                item.setToolTip(os.path.basename(path))
            self._maps_list.addItem(item)
            if ch.lower() in ('basecolor', 'albedo', 'diffuse', 'color') and selected_row == 0:
                selected_row = idx
        self._maps_list.setCurrentRow(selected_row)
        row_h = max(24, self.fontMetrics().height() + 8)
        total_h = min(180, max(32, self._maps_list.count() * row_h + 6))
        self._maps_list.setFixedHeight(total_h)
        self._maps_list.blockSignals(False)

    def _on_map_row_changed(self, row: int):
        if self._current_entry is None or self._current_entry.asset_type != 'pbr' or row < 0:
            return
        item = self._maps_list.item(row)
        if item is None:
            return
        _user_role = Qt.ItemDataRole.UserRole if _PYSIDE6 else Qt.UserRole
        data = item.data(_user_role)
        if isinstance(data, tuple) and len(data) == 3 and data[2]:
            self._set_thumbnail(data[2])

    def _on_map_context_menu(self, pos):
        if self._current_entry is None or self._current_entry.asset_type != 'pbr':
            return
        item = self._maps_list.itemAt(pos)
        if item is None:
            return
        _user_role = Qt.ItemDataRole.UserRole if _PYSIDE6 else Qt.UserRole
        data = item.data(_user_role)
        if not (isinstance(data, tuple) and len(data) == 3 and data[2]):
            return
        _ch, label, path = data
        menu = QMenu(self)
        copy_act = menu.addAction(f'Copy {label} Path')
        copy_all_act = menu.addAction('Copy All Map Paths')
        copy_abs_act = menu.addAction('Copy Absolute Path')
        del_act = None
        if is_writable_library(self._current_entry.library):
            menu.addSeparator()
            del_act = menu.addAction(f'Delete {label} Map...')
        global_pos = self._maps_list.viewport().mapToGlobal(pos)
        chosen = menu.exec(global_pos) if _PYSIDE6 else menu.exec_(global_pos)
        if del_act is not None and chosen == del_act:
            self._delete_map(_ch, label, path)
            return
        if chosen in (copy_act, copy_all_act, copy_abs_act):
            try:
                from PySide6.QtGui import QGuiApplication
            except ImportError:
                from PySide2.QtGui import QGuiApplication
            from .library_folder_dialog import relativize_path_to_library_var
            if chosen == copy_act:
                var_path = relativize_path_to_library_var(path)
                QGuiApplication.clipboard().setText(var_path)
                try:
                    import hou
                    if hasattr(hou, 'ui') and hasattr(hou.ui, 'setStatusMessage'):
                        hou.ui.setStatusMessage(f'Copied: {var_path}', hou.severityType.Message)
                except Exception:
                    pass
            elif chosen == copy_all_act:
                lines = []
                for i in range(self._maps_list.count()):
                    m_item = self._maps_list.item(i)
                    m_data = m_item.data(_user_role) if m_item else None
                    if isinstance(m_data, tuple) and len(m_data) == 3 and m_data[2]:
                        lines.append(relativize_path_to_library_var(m_data[2]))
                if lines:
                    text_block = '\n'.join(lines)
                    QGuiApplication.clipboard().setText(text_block)
                    try:
                        import hou
                        if hasattr(hou, 'ui') and hasattr(hou.ui, 'setStatusMessage'):
                            hou.ui.setStatusMessage(f'Copied {len(lines)} map paths to clipboard', hou.severityType.Message)
                    except Exception:
                        pass
            elif chosen == copy_abs_act:
                abs_p = os.path.normpath(path).replace('\\', '/')
                QGuiApplication.clipboard().setText(abs_p)
                try:
                    import hou
                    if hasattr(hou, 'ui') and hasattr(hou.ui, 'setStatusMessage'):
                        hou.ui.setStatusMessage(f'Copied: {abs_p}', hou.severityType.Message)
                except Exception:
                    pass

    def _delete_selected_map(self):
        if self._current_entry is None or self._current_entry.asset_type != 'pbr':
            return
        item = self._maps_list.currentItem()
        if item is None:
            return
        _user_role = Qt.ItemDataRole.UserRole if _PYSIDE6 else Qt.UserRole
        data = item.data(_user_role)
        if isinstance(data, tuple) and len(data) == 3 and data[2]:
            ch, label, path = data
            self._delete_map(ch, label, path)

    def _delete_map(self, ch: str, label: str, path: str):
        entry = self._current_entry
        if entry is None or entry.asset_type != 'pbr' or not path:
            return
        if not is_writable_library(entry.library):
            return
        try:
            import hou
            if hou.isUIAvailable():
                choice = hou.ui.displayMessage(
                    f"Move '{label}' map to the Recycle Bin?\n\n{path}",
                    buttons=('Delete', 'Cancel'),
                    severity=hou.severityType.Warning,
                    default_choice=1,
                    close_choice=1,
                    title='Delete Map [Soul]',
                )
                if choice != 0:
                    return
        except Exception:
            pass
        deleted = delete_map_from_entry(entry, ch, path)
        self._refresh_maps_section(entry)
        self._populate_info_grid(entry)
        self._meta_label.setText(self._build_type_line(entry))
        if entry.preview_path:
            self._set_thumbnail(entry.preview_path, False, None)
        else:
            from .libraries.user import pbr_basecolor_path
            bc = pbr_basecolor_path(entry)
            if bc:
                self._set_thumbnail(bc, False, None)
        if deleted:
            self.variant_deleted.emit(entry, deleted)

    # ------------------------------------------------------------------
    # SBSAR Archive actions
    # ------------------------------------------------------------------

    def set_sbsar_default_maps(self, maps):
        self._sbsar_default_maps = list(maps or ())

    def set_sbsar_bake_busy(self, busy: bool, status_msg: str = ''):
        if hasattr(self, '_btn_sbsar_bake') and self._btn_sbsar_bake is not None:
            self._btn_sbsar_bake.setEnabled(not busy)
            self._btn_sbsar_bake.setText('Baking...' if busy else 'Quick Bake')
        if status_msg and hasattr(self, '_sbsar_parms_status'):
            self._sbsar_parms_status.setText(status_msg)

    def _refresh_sbsar_section(self, entry: Optional[AssetEntry]):
        if entry is None or entry.asset_type != 'sbsar':
            self._sbsar_wrap.setVisible(False)
            return
        self._sbsar_wrap.setVisible(True)
        path = (entry.metadata or {}).get('file', '') or ''
        exists = bool(path and os.path.isfile(path))
        self._btn_sbsar_edit.setEnabled(exists)
        self._btn_sbsar_bake.setEnabled(exists)
        if not exists:
            self._sbsar_parms_status.setText('SBSAR file not available locally.')
        else:
            self._sbsar_parms_status.setText('Edit exposed parameters with live 3D/2D preview before baking.')

    def _on_sbsar_edit_clicked(self):
        if self._current_entry is None or self._current_entry.asset_type != 'sbsar':
            return
        self.sbsar_edit_requested.emit(self._current_entry)

    def _on_sbsar_bake_clicked(self):
        if self._current_entry is None or self._current_entry.asset_type != 'sbsar':
            return
        opts = {
            'resolution': self._sbsar_res_combo.currentText() or '2K',
            'maps': list(self._sbsar_default_maps),
            'variant': '',
            'parm_overrides': {},
        }
        self.sbsar_bake_requested.emit(self._current_entry, opts)


def _norm_p(p: str) -> str:
    return os.path.normcase(os.path.normpath(p)) if p else ''


def _prune_polyhaven_manifests(entry: AssetEntry, deleted_paths: list, trash_fn):
    """Remove deleted file(s) from Poly Haven .json manifests so remaining maps stay valid."""
    import json
    from .polyhaven_paths import local_path
    del_set = {_norm_p(p) for p in deleted_paths if p}
    if not del_set:
        return
    md = entry.metadata or {}
    lib_root = getattr(entry.library, 'root', None) or entry.folder_path or ''
    manifests = list(md.get('polyhaven_manifests') or ())
    # Discover matching manifests if caller didn't pre-populate
    ph_id = md.get('polyhaven_id', '')
    if not manifests and ph_id and lib_root:
        ph_dir = os.path.join(lib_root, '.soulassetlib', 'polyhaven')
        if os.path.isdir(ph_dir):
            try:
                for fn in os.listdir(ph_dir):
                    if fn.endswith('.json') and (fn == ph_id + '.json' or fn.startswith(ph_id + '-')):
                        manifests.append(os.path.join(ph_dir, fn))
            except OSError:
                pass
    kept_manifests = []
    for mpath in manifests:
        if not mpath or not os.path.isfile(mpath):
            continue
        try:
            with open(mpath, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if not isinstance(data, dict):
                kept_manifests.append(mpath)
                continue
            orig_files = data.get('files') or []
            base_root = lib_root or os.path.dirname(os.path.dirname(os.path.dirname(mpath)))
            remaining = []
            for item in orig_files:
                try:
                    resolved = str(local_path(base_root, item.get('path', '')))
                except Exception:
                    resolved = ''
                if _norm_p(resolved) not in del_set:
                    remaining.append(item)
            if len(remaining) != len(orig_files):
                if not remaining:
                    trash_fn(mpath)
                    deleted_paths.append(mpath)
                    continue
                data['files'] = remaining
                if data.get('preview'):
                    try:
                        pv = str(local_path(base_root, data['preview']))
                        if _norm_p(pv) in del_set:
                            data['preview'] = ''
                    except Exception:
                        pass
                tmp_m = mpath + '.tmp'
                with open(tmp_m, 'w', encoding='utf-8') as f:
                    json.dump(data, f, separators=(',', ':'))
                os.replace(tmp_m, mpath)
            kept_manifests.append(mpath)
        except Exception:
            kept_manifests.append(mpath)
    md['polyhaven_manifests'] = kept_manifests


def delete_map_from_entry(entry: AssetEntry, ch: str, path: str, trash_fn=None) -> list:
    """Trash a single map file from a PBR entry and prune metadata + Poly Haven manifests."""
    if trash_fn is None:
        from .fs_utils import move_to_trash
        trash_fn = move_to_trash
    deleted = []
    target_norm = _norm_p(path)
    if path and os.path.isfile(path):
        trash_fn(path)
        deleted.append(path)
    md = entry.metadata or {}
    channels = md.get('channels') or {}
    if ch in channels and isinstance(channels[ch], dict):
        drop_keys = [r for r, p in channels[ch].items() if _norm_p(p) == target_norm]
        for rk in drop_keys:
            channels[ch].pop(rk, None)
        if not channels[ch]:
            channels.pop(ch, None)
    else:
        for k_ch in list(channels.keys()):
            rmap = channels[k_ch]
            if isinstance(rmap, dict):
                for rk in [r for r, p in rmap.items() if _norm_p(p) == target_norm]:
                    rmap.pop(rk, None)
                if not rmap:
                    channels.pop(k_ch, None)

    for list_key in ('polyhaven_files', 'members'):
        if isinstance(md.get(list_key), list):
            md[list_key] = [p for p in md[list_key] if _norm_p(p) != target_norm]

    all_res = {r for rmap in channels.values() if isinstance(rmap, dict) for r in rmap}
    if all_res:
        from .libraries.user import _parse_res
        md['resolutions'] = sorted(all_res, key=_parse_res, reverse=True)
        if md.get('selected_resolution') not in md['resolutions']:
            md['selected_resolution'] = md['resolutions'][0]
    else:
        md['resolutions'] = []

    if entry.preview_path and _norm_p(entry.preview_path) == target_norm:
        from .libraries.user import pbr_basecolor_path, ordered_pbr_maps
        entry.preview_path = pbr_basecolor_path(entry) or next(
            (mp for _, _, mp in ordered_pbr_maps(entry) if mp), None
        )

    _prune_polyhaven_manifests(entry, deleted, trash_fn)
    return deleted


def delete_version_from_entry(entry: AssetEntry, version_label: str, trash_fn=None) -> list:
    """Trash one resolution/variant version from a multi-version HDRI or PBR entry and update metadata."""
    if trash_fn is None:
        from .fs_utils import move_to_trash
        trash_fn = move_to_trash
    md = entry.metadata or {}
    if getattr(entry, 'asset_type', None) == 'pbr':
        channels = md.get('channels') or {}
        target_paths = []
        keep_paths = set()
        for rmap in channels.values():
            if not isinstance(rmap, dict):
                continue
            for rk, fp in rmap.items():
                if not fp:
                    continue
                if rk == version_label:
                    target_paths.append(fp)
                else:
                    keep_paths.add(_norm_p(fp))
        if not target_paths:
            return []
        deleted = []
        seen_del = set()
        for fp in target_paths:
            nf = _norm_p(fp)
            if nf in keep_paths or nf in seen_del:
                continue
            seen_del.add(nf)
            if os.path.isfile(fp):
                trash_fn(fp)
                deleted.append(fp)
        for ch_key in list(channels.keys()):
            rmap = channels[ch_key]
            if isinstance(rmap, dict):
                rmap.pop(version_label, None)
                if not rmap:
                    channels.pop(ch_key, None)
        all_res = {r for rmap in channels.values() if isinstance(rmap, dict) for r in rmap}
        if all_res:
            from .libraries.user import _parse_res, pbr_basecolor_path, ordered_pbr_maps
            md['resolutions'] = sorted(all_res, key=_parse_res, reverse=True)
            if md.get('selected_resolution') == version_label or md.get('selected_resolution') not in md['resolutions']:
                md['selected_resolution'] = md['resolutions'][0]
            if entry.preview_path and _norm_p(entry.preview_path) in seen_del:
                entry.preview_path = pbr_basecolor_path(entry) or next(
                    (mp for _, _, mp in ordered_pbr_maps(entry) if mp), None
                )
        else:
            md['resolutions'] = []
        for list_key in ('polyhaven_files', 'members'):
            if isinstance(md.get(list_key), list):
                md[list_key] = [p for p in md[list_key] if _norm_p(p) not in seen_del]
        _prune_polyhaven_manifests(entry, deleted, trash_fn)
        return deleted

    versions = md.get('hdri_versions') or []
    target = next((v for v in versions if v.get('label') == version_label), None)
    if target is None:
        return []
    remaining = [v for v in versions if v is not target]
    keep_files = {_norm_p(v.get('file')) for v in remaining if v.get('file')}
    keep_previews = {_norm_p(v.get('preview')) for v in remaining if v.get('preview')}
    deleted = []
    for candidate in (target.get('file'),):
        if candidate and _norm_p(candidate) not in keep_files and os.path.isfile(candidate):
            trash_fn(candidate)
            deleted.append(candidate)
    prev = target.get('preview')
    if prev and _norm_p(prev) not in keep_files and _norm_p(prev) not in keep_previews and os.path.isfile(prev):
        trash_fn(prev)
        deleted.append(prev)
    man = target.get('manifest')
    if man and os.path.isfile(man):
        trash_fn(man)
        deleted.append(man)

    md['hdri_versions'] = remaining
    md['resolutions'] = [v.get('label', '') for v in remaining if v.get('label')]
    if remaining:
        if md.get('selected_resolution') == version_label or md.get('selected_resolution') not in md['resolutions']:
            md['selected_resolution'] = remaining[0].get('label', '')
            md['file'] = remaining[0].get('file', '')
        else:
            cur_v = next((v for v in remaining if v.get('label') == md.get('selected_resolution')), remaining[0])
            md['file'] = cur_v.get('file', '')
        if entry.preview_path and _norm_p(entry.preview_path) in {_norm_p(d) for d in deleted}:
            entry.preview_path = remaining[0].get('preview')
    else:
        md['file'] = ''

    del_norm = {_norm_p(d) for d in deleted}
    for list_key in ('polyhaven_files', 'polyhaven_manifests', 'members'):
        if isinstance(md.get(list_key), list):
            md[list_key] = [p for p in md[list_key] if _norm_p(p) not in del_norm]
    return deleted

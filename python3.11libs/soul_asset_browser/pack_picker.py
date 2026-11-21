"""Floating model picker for a baked asset pack (UI_SYSTEM §27).

Which of a kit's models Create Instances scatters. Lives off-panel because a
225-row list has no place in the inspector, and non-modal because picking is
something you do *while* looking at the scene, not a gate in front of a drop.
"""

import os
import sys

try:
    from PySide6 import QtCore, QtWidgets
    from PySide6.QtCore import Qt, QSize, QRectF, Signal
    from PySide6.QtGui import QIcon, QPixmap, QPainterPath
    _PYSIDE6 = True
except ImportError:
    from PySide2 import QtCore, QtWidgets
    from PySide2.QtCore import Qt, QSize, QRectF, Signal
    from PySide2.QtGui import QIcon, QPixmap, QPainterPath
    _PYSIDE6 = False

import hou

from soul_ui_theme import apply_placeholder_color, apply_table_style, table_header_style
from soul_ui_theme import section_card_style
from . import usd_catalog
from .theme import active_theme_qss, theme

_CHECKED = Qt.CheckState.Checked if _PYSIDE6 else Qt.Checked
_UNCHECKED = Qt.CheckState.Unchecked if _PYSIDE6 else Qt.Unchecked
_NO_FRAME = QtWidgets.QFrame.Shape.NoFrame if _PYSIDE6 else QtWidgets.QFrame.NoFrame
_NO_EDIT = (QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers if _PYSIDE6
            else QtWidgets.QAbstractItemView.NoEditTriggers)
_SELECT_ROWS = (QtWidgets.QAbstractItemView.SelectionBehavior.SelectRows if _PYSIDE6
                else QtWidgets.QAbstractItemView.SelectRows)
_STRETCH = (QtWidgets.QHeaderView.ResizeMode.Stretch if _PYSIDE6
            else QtWidgets.QHeaderView.Stretch)


class _ModelTable(QtWidgets.QTableWidget):
    """Remembers the selection as it stood at mouse-press.

    Qt collapses a multi-row selection on press but only toggles the check on
    release, so by the time ``itemChanged`` fires the other rows are already
    deselected — a tick would apply to one row however many were highlighted.

    Also drives the row-icon hover-zoom animation and the double-click-the-
    thumbnail preview trigger (UI_SYSTEM §27), mirroring the grid's timing.
    """

    preview_requested = Signal(int)

    def __init__(self, *args):
        super().__init__(*args)
        self.rows_at_press = set()
        self._filter_edit = None
        from .asset_grid import _HOVER_EXPAND_PCT, _ANIM_INTERVAL, _ANIM_IN_STEP, _ANIM_OUT_STEP
        self._hover_expand_pct = _HOVER_EXPAND_PCT
        self._anim_in_step = _ANIM_IN_STEP
        self._anim_out_step = _ANIM_OUT_STEP
        self._hover_progress = {}
        self._hovered_row = -1
        self._anim_timer = QtCore.QTimer(self)
        self._anim_timer.setInterval(_ANIM_INTERVAL)
        self._anim_timer.timeout.connect(self._anim_tick)

    def mousePressEvent(self, event):
        self.rows_at_press = {i.row() for i in self.selectionModel().selectedRows()}
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        pos = event.position().toPoint() if hasattr(event, 'position') else event.pos()
        index = self.indexAt(pos)
        if index.isValid() and self._icon_rect_at(index).contains(pos):
            self.preview_requested.emit(index.row())
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event):
        key_space = Qt.Key.Key_Space if _PYSIDE6 else Qt.Key_Space
        mods = (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
                | Qt.KeyboardModifier.MetaModifier
                if _PYSIDE6 else Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier)
        if event.key() == key_space:
            # Space previews instead of Qt's check toggle; the focused preview closes on the next Space
            if self.currentRow() >= 0:
                self.preview_requested.emit(self.currentRow())
            return
        text = event.text()
        if text and text.isprintable() and not (event.modifiers() & mods) and self._filter_edit is not None:
            self._filter_edit.setFocus()
            self._filter_edit.insert(text)
            return
        super().keyPressEvent(event)

    def _icon_rect_at(self, index):
        if hasattr(self, 'initViewItemOption'):
            option = QtWidgets.QStyleOptionViewItem()
            self.initViewItemOption(option)
        else:
            option = self.viewOptions()   # Qt5 spelling; initViewItemOption is Qt6-only
        option.rect = self.visualRect(index)
        return self.itemDelegate().icon_rect(option, index, self)

    def mouseMoveEvent(self, event):
        pos = event.position().toPoint() if hasattr(event, 'position') else event.pos()
        new_row = self.rowAt(pos.y())
        if new_row != self._hovered_row:
            self._hovered_row = new_row
            if new_row >= 0 and new_row not in self._hover_progress:
                self._hover_progress[new_row] = 0.0
            if not self._anim_timer.isActive():
                self._anim_timer.start()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self._hovered_row = -1
        if self._hover_progress and not self._anim_timer.isActive():
            self._anim_timer.start()
        super().leaveEvent(event)

    def _anim_tick(self):
        still_going = False
        dirty_rows = set(self._hover_progress.keys())
        if self._hovered_row >= 0:
            p = self._hover_progress.get(self._hovered_row, 0.0)
            if p < 1.0:
                p = min(1.0, p + self._anim_in_step)
                self._hover_progress[self._hovered_row] = p
                still_going = p < 1.0
        for row in list(self._hover_progress.keys()):
            if row == self._hovered_row:
                continue
            p = self._hover_progress[row] - self._anim_out_step
            if p <= 0.0:
                del self._hover_progress[row]
            else:
                self._hover_progress[row] = p
                still_going = True
        dirty_rows |= set(self._hover_progress.keys())
        for row in dirty_rows:
            idx = self.model().index(row, 0)
            if idx.isValid():
                r = self.visualRect(idx)
                if not r.isEmpty():
                    self.viewport().update(r)
        if not still_going:
            self._anim_timer.stop()


class _HoverZoomDelegate(QtWidgets.QStyledItemDelegate):
    """Wraps the row-hover delegate ``apply_table_style`` installs so its
    background paint still runs first, then over-paints the icon expanded by
    the row's hover progress — same center-crop zoom as the grid (§27)."""

    def __init__(self, base_delegate, parent=None):
        super().__init__(parent)
        self._base = base_delegate

    def icon_rect(self, option, index, widget):
        # a bare view option has no HasDecoration/icon, and the style then yields an empty rect
        opt = QtWidgets.QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        se = (QtWidgets.QStyle.SubElement.SE_ItemViewItemDecoration if _PYSIDE6
              else QtWidgets.QStyle.SE_ItemViewItemDecoration)
        style = widget.style() if widget is not None else QtWidgets.QApplication.style()
        return style.subElementRect(se, opt, widget)

    def paint(self, painter, option, index):
        self._base.paint(painter, option, index)
        widget = option.widget
        if widget is None:
            return
        raw_p = getattr(widget, '_hover_progress', {}).get(index.row(), 0.0)
        if raw_p <= 0.0:
            return
        role = Qt.ItemDataRole.DecorationRole if _PYSIDE6 else Qt.DecorationRole
        icon = index.data(role)
        if icon is None or icon.isNull():
            return
        icon_rect = self.icon_rect(option, index, widget)
        if icon_rect.isEmpty():
            return
        hover_t = 1.0 - (1.0 - raw_p) ** 3
        expand_pct = getattr(widget, '_hover_expand_pct', 25)
        expand = max(1, int(icon_rect.width() * expand_pct / 100.0 * hover_t))
        draw_rect = icon_rect.adjusted(-expand, -expand, expand, expand)
        clip = QPainterPath()
        clip.addRect(QRectF(icon_rect))
        painter.save()
        painter.setClipPath(clip)
        icon.paint(painter, draw_rect, Qt.AlignmentFlag.AlignCenter if _PYSIDE6 else Qt.AlignCenter)
        painter.restore()


class _PreviewWindow(QtWidgets.QDialog):
    """Large non-modal preview of one row's 512px render, stepped Prev/Next
    through the picker's currently filter-visible rows (§27)."""

    def __init__(self, picker):
        super().__init__(hou.qt.mainWindow() if hasattr(hou, 'qt') else None,
                          Qt.WindowType.Window if _PYSIDE6 else Qt.Window)
        self._picker = picker
        self._pixmap = None
        self._row = -1
        self._build_ui()
        self.resize(560, 560)

    def _build_ui(self):
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(theme.gap_lg, theme.gap_lg, theme.gap_lg, theme.gap_lg)
        root.setSpacing(theme.gap_md)
        self.setStyleSheet(active_theme_qss())

        align_center = Qt.AlignmentFlag.AlignCenter if _PYSIDE6 else Qt.AlignCenter
        self._image = QtWidgets.QLabel()
        self._image.setAlignment(align_center)
        self._image.setMinimumSize(64, 64)
        root.addWidget(self._image, 1)

        self._note = QtWidgets.QLabel('Rendering in background…')
        self._note.setStyleSheet(theme.muted_label_style())
        self._note.setAlignment(align_center)
        self._note.hide()
        root.addWidget(self._note)

        nav = QtWidgets.QHBoxLayout()
        nav.setSpacing(theme.gap_md)
        no_focus = Qt.FocusPolicy.NoFocus if _PYSIDE6 else Qt.NoFocus
        prev_btn = QtWidgets.QPushButton('‹ Prev')
        # focusable buttons claim the arrows for dialog focus-hopping (and Space clicks them)
        prev_btn.setFocusPolicy(no_focus)
        prev_btn.clicked.connect(lambda: self._step(-1))
        nav.addWidget(prev_btn)
        nav.addStretch(1)
        next_btn = QtWidgets.QPushButton('Next ›')
        next_btn.setFocusPolicy(no_focus)
        next_btn.clicked.connect(lambda: self._step(1))
        nav.addWidget(next_btn)
        root.addLayout(nav)

    def show_row(self, row):
        item = self._picker._table.item(row, 0)
        if item is None:
            return
        self._row = row
        self.setWindowTitle(item.text())
        self._load(self._picker._thumb_path_for_row(row))
        self.show()
        self.raise_()
        self.activateWindow()

    def _load(self, path):
        if path and os.path.isfile(path):
            self._pixmap = QPixmap(path)
            self._note.hide()
            self._image.show()
            self._apply_scaled()
        else:
            self._pixmap = None
            self._image.clear()
            self._image.hide()
            self._note.show()

    def _apply_scaled(self):
        if self._pixmap is None or self._pixmap.isNull():
            return
        keep_aspect = Qt.AspectRatioMode.KeepAspectRatio if _PYSIDE6 else Qt.KeepAspectRatio
        smooth = Qt.TransformationMode.SmoothTransformation if _PYSIDE6 else Qt.SmoothTransformation
        self._image.setPixmap(self._pixmap.scaled(self._image.size(), keep_aspect, smooth))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._apply_scaled()

    def _step(self, direction):
        rows = self._picker._visible_rows()
        if not rows:
            return
        if self._row not in rows:
            self.show_row(rows[0])
            return
        i = (rows.index(self._row) + direction) % len(rows)
        self.show_row(rows[i])

    def keyPressEvent(self, event):
        key = event.key()
        key_left = Qt.Key.Key_Left if _PYSIDE6 else Qt.Key_Left
        key_right = Qt.Key.Key_Right if _PYSIDE6 else Qt.Key_Right
        key_space = Qt.Key.Key_Space if _PYSIDE6 else Qt.Key_Space
        if key == key_left:
            self._step(-1)
        elif key == key_right:
            self._step(1)
        elif key == key_space:
            self.close()
        else:
            super().keyPressEvent(event)


class PackModelPicker(QtWidgets.QDialog):
    """Non-modal checklist of a baked kit's models, applied as you click."""

    selection_changed = Signal(object, list)   # entry, chosen prim paths

    def __init__(self, parent=None):
        super().__init__(parent or (hou.qt.mainWindow() if hasattr(hou, 'qt') else None),
                         Qt.WindowType.Window if _PYSIDE6 else Qt.Window)
        self.setWindowTitle('Scatter Models')
        self._entry = None
        self._paths = []
        self._labels = {}
        self._thumb_paths = {}
        self._missing = set()
        self._preview = None
        self._build_ui()
        self._poll_timer = QtCore.QTimer(self)
        self._poll_timer.setInterval(1500)
        self._poll_timer.timeout.connect(self._poll_pending)
        screen = QtWidgets.QApplication.primaryScreen().availableGeometry()
        self.resize(min(int(screen.width() * 0.22), 460),
                    min(int(screen.height() * 0.5), 620))

    def _build_ui(self):
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(theme.gap_lg, theme.gap_lg, theme.gap_lg, theme.gap_lg)
        root.setSpacing(theme.gap_md)
        self.setStyleSheet(active_theme_qss() + '\n' + section_card_style(theme))

        toolbar = QtWidgets.QHBoxLayout()
        toolbar.setSpacing(theme.gap_md)
        self._filter = QtWidgets.QLineEdit()
        self._filter.setPlaceholderText(
            'Filter…' if sys.platform == 'darwin' else '🔍  Filter…')
        self._filter.setClearButtonEnabled(True)
        apply_placeholder_color(self._filter, theme)
        self._filter.textChanged.connect(self._apply_filter)
        toolbar.addWidget(self._filter, 1)

        from .main_panel import _ResetSlider
        horizontal = Qt.Orientation.Horizontal if _PYSIDE6 else Qt.Horizontal
        thumb_min = int(self.fontMetrics().height() * 2.4)
        self._thumb_default = (thumb_min + 128) // 2
        self._zoom_slider = _ResetSlider(self._thumb_default, horizontal)
        self._zoom_slider.setMinimum(thumb_min)
        self._zoom_slider.setMaximum(128)
        self._zoom_slider.setValue(self._thumb_default)
        self._zoom_slider.setFixedWidth(theme.toolbar_slider_w)
        self._zoom_slider.setToolTip('Thumbnail size')
        self._zoom_slider.valueChanged.connect(self._on_zoom_changed)
        toolbar.addWidget(self._zoom_slider)

        no_focus = Qt.FocusPolicy.NoFocus if _PYSIDE6 else Qt.NoFocus
        all_btn = QtWidgets.QPushButton('All')
        all_btn.setFocusPolicy(no_focus)
        all_btn.clicked.connect(lambda: self._set_all(True))
        toolbar.addWidget(all_btn)
        none_btn = QtWidgets.QPushButton('None')
        none_btn.setFocusPolicy(no_focus)
        none_btn.clicked.connect(lambda: self._set_all(False))
        toolbar.addWidget(none_btn)
        root.addLayout(toolbar)

        self._table = _ModelTable(0, 1)
        self._table.setHorizontalHeaderLabels(['Model'])
        apply_table_style(self._table, theme)
        self._table.horizontalHeader().setStyleSheet(table_header_style(theme))
        self._table.horizontalHeader().setSectionResizeMode(0, _STRETCH)
        self._table.verticalHeader().setVisible(False)
        self._table.setShowGrid(False)
        self._table.setFrameShape(_NO_FRAME)
        self._table.setEditTriggers(_NO_EDIT)
        self._table.setSelectionBehavior(_SELECT_ROWS)
        self._table.setIconSize(QSize(self._thumb_default, self._thumb_default))
        self._table.verticalHeader().setDefaultSectionSize(self._thumb_default + theme.gap_sm)
        self._table.setItemDelegate(_HoverZoomDelegate(self._table.itemDelegate(), self._table))
        self._table.itemChanged.connect(self._on_item_changed)
        self._table.preview_requested.connect(self._open_preview)
        self._table._filter_edit = self._filter
        root.addWidget(self._table, 1)

        footer = QtWidgets.QHBoxLayout()
        footer.setSpacing(theme.gap_md)
        self._count = QtWidgets.QLabel('')
        self._count.setStyleSheet(theme.muted_label_style())
        footer.addWidget(self._count)
        footer.addStretch(1)
        # picks apply live, so this only closes — but without it the next step reads as unfinished (§27)
        done = QtWidgets.QPushButton('Confirm Selection')
        done.setStyleSheet(theme.primary_btn_style(self.fontMetrics().height()))
        done.setDefault(True)
        done.clicked.connect(self.close)
        footer.addWidget(done)
        root.addLayout(footer)

    def set_entry(self, entry, chosen):
        """Point the picker at *entry*'s baked pack; *chosen* is None for all."""
        if self._preview is not None and self._entry is not entry:
            self._preview.close()
        self._entry = entry
        paths = usd_catalog.pack_card_paths(entry)
        self._labels = usd_catalog.pack_card_labels(paths)
        # by label: the bake's prim order is a USD traversal, which put the props above the buildings
        self._paths = sorted(paths, key=lambda p: self._labels.get(p, p).lower())
        self._thumb_paths = usd_catalog.pack_thumbnail_paths(entry, self._paths)
        missing = [p for p in self._paths if not os.path.isfile(self._thumb_paths.get(p, ''))]
        self._missing = set(missing)
        if missing:
            usd_catalog.queue_pack_thumbnails(entry, missing)
            self._poll_timer.start()
        else:
            self._poll_timer.stop()
        picked = set(self._paths if chosen is None else chosen)

        self._table.blockSignals(True)
        self._table.setRowCount(len(self._paths))
        for row, path in enumerate(self._paths):
            item = QtWidgets.QTableWidgetItem(self._labels.get(path, path))
            item.setData(Qt.ItemDataRole.UserRole if _PYSIDE6 else Qt.UserRole, path)
            item.setCheckState(_CHECKED if path in picked else _UNCHECKED)
            picture = self._thumb_paths.get(path, '')
            if picture and os.path.isfile(picture):
                item.setIcon(QIcon(QPixmap(picture)))
            self._table.setItem(row, 0, item)
        self._table.blockSignals(False)
        self.setWindowTitle('Scatter Models — {}'.format(entry.name))
        self._apply_filter(self._filter.text())
        self._refresh_count()

    def hideEvent(self, event):
        self._poll_timer.stop()
        if self._preview is not None:
            self._preview.close()
        super().hideEvent(event)

    def keyPressEvent(self, event):
        # catch-all for when no child holds focus — same Finder keys as the table
        key_space = Qt.Key.Key_Space if _PYSIDE6 else Qt.Key_Space
        mods = (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
                | Qt.KeyboardModifier.MetaModifier
                if _PYSIDE6 else Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier)
        if event.key() == key_space and self._table.currentRow() >= 0:
            self._open_preview(self._table.currentRow())
            return
        text = event.text()
        if text and text.isprintable() and not (event.modifiers() & mods):
            self._filter.setFocus()
            self._filter.insert(text)
            return
        super().keyPressEvent(event)

    def _on_zoom_changed(self, v):
        self._table.setIconSize(QSize(v, v))
        self._table.verticalHeader().setDefaultSectionSize(v + theme.gap_sm)

    def _visible_rows(self):
        return [r for r in range(self._table.rowCount()) if not self._table.isRowHidden(r)]

    def _thumb_path_for_row(self, row):
        item = self._table.item(row, 0)
        if item is None:
            return ''
        role = Qt.ItemDataRole.UserRole if _PYSIDE6 else Qt.UserRole
        return self._thumb_paths.get(item.data(role), '')

    def _open_preview(self, row):
        if self._preview is None:
            self._preview = _PreviewWindow(self)
        self._preview.show_row(row)

    def _poll_pending(self):
        if not self._missing:
            self._poll_timer.stop()
            return
        landed = {p for p in self._missing if os.path.isfile(self._thumb_paths.get(p, ''))}
        if not landed:
            return
        role = Qt.ItemDataRole.UserRole if _PYSIDE6 else Qt.UserRole
        # setIcon emits itemChanged, which would replay the multi-row check-copy on untouched rows
        self._table.blockSignals(True)
        for row in range(self._table.rowCount()):
            item = self._table.item(row, 0)
            path = item.data(role) if item is not None else None
            if path in landed:
                item.setIcon(QIcon(QPixmap(self._thumb_paths.get(path, ''))))
        self._table.blockSignals(False)
        self._missing -= landed
        if self._preview is not None and self._preview.isVisible() and self._preview._row >= 0:
            preview_item = self._table.item(self._preview._row, 0)
            preview_path = preview_item.data(role) if preview_item is not None else None
            if preview_path in landed:
                self._preview._load(self._thumb_paths.get(preview_path, ''))
        if not self._missing:
            self._poll_timer.stop()

    def _apply_filter(self, text):
        needle = (text or '').strip().lower()
        for row in range(self._table.rowCount()):
            item = self._table.item(row, 0)
            self._table.setRowHidden(row, bool(needle) and needle not in item.text().lower())

    def _set_all(self, checked):
        self._table.blockSignals(True)
        for row in range(self._table.rowCount()):
            if not self._table.isRowHidden(row):
                self._table.item(row, 0).setCheckState(_CHECKED if checked else _UNCHECKED)
        self._table.blockSignals(False)
        self._emit()

    def _on_item_changed(self, item):
        """A tick applies to every SELECTED row, so a block of models toggles at
        once; ticking an unselected row still means just that row."""
        rows = self._table.rows_at_press
        if len(rows) > 1 and item.row() in rows:
            self._table.blockSignals(True)
            for row in rows:
                self._table.item(row, 0).setCheckState(item.checkState())
            self._table.blockSignals(False)
            self._reselect(rows)
        self._emit()

    def _reselect(self, rows):
        """Put the multi-row selection back — the press that toggled the block
        collapsed it, and losing it after every tick makes the block unusable."""
        model = self._table.selectionModel()
        flags = ((QtCore.QItemSelectionModel.SelectionFlag.Select
                  | QtCore.QItemSelectionModel.SelectionFlag.Rows) if _PYSIDE6 else
                 (QtCore.QItemSelectionModel.Select | QtCore.QItemSelectionModel.Rows))
        model.clearSelection()
        for row in rows:
            model.select(self._table.model().index(row, 0), flags)
        self._table.rows_at_press = set(rows)

    def _chosen(self):
        role = Qt.ItemDataRole.UserRole if _PYSIDE6 else Qt.UserRole
        return [self._table.item(row, 0).data(role)
                for row in range(self._table.rowCount())
                if self._table.item(row, 0).checkState() == _CHECKED]

    def _refresh_count(self):
        self._count.setText('{} of {} models'.format(
            len(self._chosen()), self._table.rowCount()))

    def _emit(self):
        self._refresh_count()
        if self._entry is not None:
            self.selection_changed.emit(self._entry, self._chosen())


def show_picker(entry, chosen, on_change):
    """Open (or re-point) the one picker window and return it."""
    picker = getattr(hou.session, '_soulassetlib_pack_picker', None)
    # a dev_reload leaves the old window holding the old class — rebuild, don't re-point
    if picker is not None and type(picker) is not PackModelPicker:
        try:
            picker.close()
        except RuntimeError:
            pass
        picker = None
    if picker is not None:
        try:
            picker.selection_changed.disconnect()
        except (RuntimeError, TypeError):
            picker = None
    if picker is None:
        picker = PackModelPicker()
        hou.session._soulassetlib_pack_picker = picker
    picker.selection_changed.connect(on_change)
    picker.set_entry(entry, chosen)
    picker.show()
    picker.raise_()
    picker.activateWindow()
    picker._table.setFocus()
    return picker

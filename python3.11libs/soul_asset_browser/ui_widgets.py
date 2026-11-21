"""
ui_widgets.py — small reusable widget subclasses shared across panels.
"""
try:
    from PySide6.QtWidgets import (
        QBoxLayout, QComboBox, QWidget, QPushButton, QLineEdit,
    )
    from PySide6.QtCore import Signal, Qt
    from PySide6 import QtCore
    _PYSIDE6 = True
except ImportError:
    from PySide2.QtWidgets import (
        QBoxLayout, QComboBox, QWidget, QPushButton, QLineEdit,
    )
    from PySide2.QtCore import Signal, Qt
    from PySide2 import QtCore
    _PYSIDE6 = False

from soul_ui_theme import apply_placeholder_color as _apply_placeholder_color

from .theme import theme
from .libraries.user import _parse_ignore_patterns


class FitComboBox(QComboBox):
    """QComboBox whose padding and minimum width scale with the current font.

    Houdini's global UI scale changes the widget font size; this subclass
    re-derives the dropdown-arrow width and right padding from the live
    ``QFontMetrics`` so the arrow never overlaps the item text. Use
    everywhere instead of bare ``QComboBox``.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._refreshing = False
        self.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self._refresh_style()

    def _refresh_style(self):
        if self._refreshing:
            return
        self._refreshing = True
        try:
            new_css = theme.combo_style(self.fontMetrics().height())
            if self.styleSheet() != new_css:
                self.setStyleSheet(new_css)
            view_css = theme.combo_popup_style() if theme.combo_popup_solid else ''
            v = self.view()
            if v is not None and v.styleSheet() != view_css:
                v.setStyleSheet(view_css)
            if self.property('prefs_width'):
                self.setMaximumWidth(self._preference_width('prefs_width'))
            self.updateGeometry()
        finally:
            self._refreshing = False

    def changeEvent(self, event):
        # Only react to font changes — StyleChange would re-fire from our own
        # setStyleSheet call and recurse.
        et = event.type()
        if et in (QtCore.QEvent.FontChange, QtCore.QEvent.ApplicationFontChange):
            self._refresh_style()
        super().changeEvent(event)

    def addItem(self, *args, **kwargs):
        super().addItem(*args, **kwargs)
        self.updateGeometry()

    def addItems(self, *args, **kwargs):
        super().addItems(*args, **kwargs)
        self.updateGeometry()

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        if self.property('prefs_width'):
            hint.setWidth(self._preference_width('prefs_min_width'))
            return hint
        fm = self.fontMetrics()
        widest = 0
        for i in range(self.count()):
            w = fm.horizontalAdvance(self.itemText(i))
            if w > widest:
                widest = w
        arrow = max(18, int(fm.height() * 1.4))
        pad   = max(6, int(fm.height() * 0.5)) * 2
        needed = widest + arrow + pad + 4
        if needed > hint.width():
            hint.setWidth(needed)
        return hint

    def sizeHint(self):
        if self.property('prefs_width'):
            hint = super().minimumSizeHint()
            hint.setWidth(self._preference_width('prefs_width'))
            return hint
        return self.minimumSizeHint()

    def _preference_width(self, property_name):
        return round(self.property(property_name) * self.fontMetrics().height()
                     / max(1, self.property('prefs_font_height')))

    def showPopup(self):
        content_w = self.view().sizeHintForColumn(0) + theme.combo_popup_pad
        self.view().setMinimumWidth(max(self.width(), content_w))
        super().showPopup()


class IgnoreChipsCell(QWidget):
    """YouTube-tags chip editor; chips positioned manually so they overflow rather than compress."""

    patternsChanged = Signal()

    def __init__(self, initial_text: str = '', parent=None):
        super().__init__(parent)
        self._patterns = _parse_ignore_patterns(initial_text)
        self._chip_buttons = []

        self._line = QLineEdit(self)
        self._line.setFrame(False)
        self._line.setStyleSheet(theme.chip_input_style())
        self._line.setPlaceholderText('+ tag')
        _apply_placeholder_color(self._line, theme)
        fm = self._line.fontMetrics()
        self._line.setFixedWidth(int(fm.horizontalAdvance('M') * theme.chip_input_chars))
        self._line.textChanged.connect(self._on_text_changed)
        self._line.editingFinished.connect(self._on_editing_finished)

        self._rebuild_chips()
        self._update_line_visibility()

    def focus_widget(self) -> QLineEdit:
        return self._line

    def to_text(self) -> str:
        return ', '.join(self._patterns)

    def set_text(self, text: str) -> None:
        """Replace all patterns from a comma-separated string (no signal emitted)."""
        self._patterns = _parse_ignore_patterns(text)
        self._rebuild_chips()
        self._update_line_visibility()

    def _update_line_visibility(self):
        keep = (self.underMouse() or self._line.hasFocus()
                or bool(self._line.text()))
        was_visible = self._line.isVisible()
        self._line.setVisible(bool(keep))
        if bool(keep) != was_visible:
            self._relayout()

    def enterEvent(self, event):
        self._update_line_visibility()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._update_line_visibility()
        super().leaveEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._relayout()

    def _make_chip(self, pattern: str) -> QPushButton:
        btn = QPushButton('{}  ×'.format(pattern), self)
        btn.setToolTip('Click to remove')
        btn.setCursor(Qt.CursorShape.PointingHandCursor if _PYSIDE6
                      else Qt.PointingHandCursor)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus if _PYSIDE6 else Qt.NoFocus)
        btn.setStyleSheet(theme.chip_style())
        btn.adjustSize()
        btn.clicked.connect(lambda _=False, p=pattern: self._remove_pattern(p))
        return btn

    def _rebuild_chips(self):
        for btn in self._chip_buttons:
            btn.deleteLater()
        self._chip_buttons = []
        for p in self._patterns:
            btn = self._make_chip(p)
            btn.show()
            self._chip_buttons.append(btn)
        self._relayout()

    def _relayout(self):
        h = self.height()
        if h <= 0:
            return
        x = theme.gap_xs
        for btn in self._chip_buttons:
            bw = btn.width()
            bh = btn.height()
            y = max(0, (h - bh) // 2)
            btn.setGeometry(x, y, bw, bh)
            x += bw + theme.gap_sm
        if self._line.isVisible():
            lw = self._line.width()
            lh = self._line.sizeHint().height()
            ly = max(0, (h - lh) // 2)
            self._line.setGeometry(x, ly, lw, lh)

    def _remove_pattern(self, pattern: str):
        if pattern in self._patterns:
            self._patterns.remove(pattern)
            self._rebuild_chips()
            self.patternsChanged.emit()
            self._update_line_visibility()

    def _commit_text(self, text: str, clear_line_if_valid: bool) -> bool:
        if not text.strip():
            return False
        parsed = _parse_ignore_patterns(text)
        if not parsed:
            return False
        if clear_line_if_valid:
            self._line.setText('')
        added = False
        for p in parsed:
            if p not in self._patterns:
                self._patterns.append(p)
                added = True
        if added:
            self._rebuild_chips()
            self.patternsChanged.emit()
        self._update_line_visibility()
        return added

    def _on_text_changed(self, text: str):
        if ',' not in text:
            return
        # Comma is the chip separator — a glob can't legitimately contain one,
        # so committing on every comma is unambiguous and matches paste flow.
        head, _, tail = text.rpartition(',')
        self._line.blockSignals(True)
        self._line.setText(tail)
        self._line.blockSignals(False)
        self._commit_text(head, clear_line_if_valid=False)

    def _on_editing_finished(self):
        self._commit_text(self._line.text(), clear_line_if_valid=True)
        self._update_line_visibility()


class FlexRow(QWidget):
    """Lays children side-by-side while they fit at their natural widths, else
    stacks them vertically. The threshold is content-derived (sum of the
    children's preferred widths + gaps), so the row pairs at the right width on
    any UI scale rather than a fixed breakpoint authored at one scale. `min_w`
    is an optional absolute floor for the rare case of unreliable size hints."""
    def __init__(self, widgets, gap: int, min_w: int = 0):
        super().__init__()
        self._min_w = min_w
        _LR = (QBoxLayout.Direction.LeftToRight if _PYSIDE6 else QBoxLayout.LeftToRight)
        self._box = QBoxLayout(_LR, self)
        self._box.setSpacing(gap)
        self._box.setContentsMargins(0, 0, 0, 0)
        for w in widgets:
            self._box.addWidget(w, 1)
        self._wide = None

    def _fits_side_by_side(self, width: int) -> bool:
        n = self._box.count()
        if n <= 1:
            return True
        need = self._box.spacing() * (n - 1)
        for i in range(n):
            w = self._box.itemAt(i).widget()
            if w is not None:
                need += w.sizeHint().width()
        return width >= max(need, self._min_w)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        wide = self._fits_side_by_side(event.size().width())
        if wide == self._wide:
            return
        self._wide = wide
        if _PYSIDE6:
            self._box.setDirection(
                QBoxLayout.Direction.LeftToRight if wide else QBoxLayout.Direction.TopToBottom
            )
        else:
            self._box.setDirection(
                QBoxLayout.LeftToRight if wide else QBoxLayout.TopToBottom
            )

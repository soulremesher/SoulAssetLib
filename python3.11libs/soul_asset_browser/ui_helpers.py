"""
ui_helpers.py — shared UI primitive constructors for soul_asset_browser panels.
"""
try:
    from PySide6.QtWidgets import (
        QCheckBox, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit,
        QPushButton, QSizePolicy, QVBoxLayout, QWidget,
    )
    from PySide6.QtGui import QFont
    from PySide6.QtCore import Qt
    _PYSIDE6 = True
except ImportError:
    from PySide2.QtWidgets import (
        QCheckBox, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit,
        QPushButton, QSizePolicy, QVBoxLayout, QWidget,
    )
    from PySide2.QtGui import QFont
    from PySide2.QtCore import Qt
    _PYSIDE6 = False

_ABS_SPACING = QFont.SpacingType.AbsoluteSpacing if _PYSIDE6 else QFont.AbsoluteSpacing
_DEMI_BOLD = QFont.Weight.DemiBold if _PYSIDE6 else QFont.DemiBold

from soul_ui_theme import apply_placeholder_color as _apply_placeholder_color_base

from .theme import theme
from .ui_widgets import FlexRow


def apply_placeholder_color(widget):
    """Browser-local wrapper — see soul_ui_theme.apply_placeholder_color."""
    _apply_placeholder_color_base(widget, theme)


def ui_scale() -> float:
    """Effective Houdini UI scale via the scaledSize probe — theme px tokens are
    authored at 1.0. NEVER globalScaleFactor(): it reports 1.5 on macOS where Qt's
    DPR already handles Retina (KNOWN_ISSUES → Houdini Limitations)."""
    try:
        import hou
        return max(1.0, hou.ui.scaledSize(100) / 100.0)
    except Exception:
        return 1.0


def _resize_font(f: QFont, *, scale: float = None, point_delta: int = None):
    """Resize a QFont in place, metric-aware: Houdini's panel font reports
    pointSize()==-1 and sizes via pixelSize, so a naïve setPointSize would
    shrink it to a degenerate value. Sanctioned font manipulation (UI_SYSTEM §6)."""
    ps = f.pointSizeF()
    if ps > 0:
        if scale is not None:
            f.setPointSizeF(ps * scale)
        if point_delta:
            f.setPointSizeF(f.pointSizeF() + point_delta)
    else:
        px = f.pixelSize()
        if px > 0:
            if scale is not None:
                f.setPixelSize(max(1, round(px * scale)))
            if point_delta:
                f.setPixelSize(max(1, round(f.pixelSize() + point_delta * 1.33)))


def scaled_font(base: QFont, factor: float) -> QFont:
    """A copy of `base` scaled by `factor`, metric-aware (see _resize_font)."""
    f = QFont(base)
    _resize_font(f, scale=factor)
    return f


def hdr(text: str) -> QLabel:
    w = QLabel(text)
    f = w.font()
    f.setBold(True)
    _resize_font(f, point_delta=1)
    w.setFont(f)
    return w


def micro_hdr(text: str) -> QLabel:
    """Uppercase, tracked, faint micro-header for the borderless 'quiet section'
    pattern (UI_SYSTEM §19) — a divider + this label replaces the bold hdr()+card
    pairing inside the inspector. Font manipulation is sanctioned here only, as in hdr()."""
    w = QLabel(text.upper())
    f = w.font()
    f.setLetterSpacing(_ABS_SPACING, theme.micro_tracking)
    f.setWeight(_DEMI_BOLD)
    w.setFont(f)
    w.setStyleSheet(theme.micro_header_style())
    return w


def lbl(text: str, width: int = None) -> QLabel:
    w = QLabel(text)
    base = width if width is not None else theme.prefs_label_w
    # font-metric floor: at UI scale 2.0 fonts don't scale exactly 2×, so the
    # scaled token alone can still truncate a long label by a few px
    w.setFixedWidth(max(int(round(base * ui_scale())),
                        w.fontMetrics().horizontalAdvance(text) + theme.gap_sm))
    return w


def ctrl(widget, max_w: int = None) -> QHBoxLayout:
    base = max_w if max_w is not None else theme.prefs_ctrl_w
    widget.setMaximumWidth(int(round(base * ui_scale())))
    row = QHBoxLayout()
    row.setSpacing(0)
    row.setContentsMargins(0, 0, 0, 0)
    row.addWidget(widget)
    row.addStretch()
    return row


def pref_combo(form, label, label_w, items, current, tip, slot, max_w):
    """One Preferences combo row: FitComboBox + fixed-width label. *max_w* is
    the final pixel width (callers pre-scale their combo tokens). *current*/
    *tip* may be None for combos whose value/tooltip is set elsewhere."""
    from .ui_widgets import FitComboBox
    _SP_EXP = QSizePolicy.Policy.Expanding if _PYSIDE6 else QSizePolicy.Expanding
    _SP_FXD = QSizePolicy.Policy.Fixed if _PYSIDE6 else QSizePolicy.Fixed
    combo = FitComboBox()
    combo.addItems(list(items))
    if current is not None:
        combo.setCurrentText(current)
    if tip is not None:
        combo.setToolTip(tip)
    combo.currentTextChanged.connect(slot)
    combo.setMaximumWidth(max_w)
    combo.setSizePolicy(_SP_EXP, _SP_FXD)
    form.addRow(lbl(label, label_w), combo)
    return combo


def pref_check(text, checked, tip, slot, form=None, label='', label_w=None, checkbox_class=QCheckBox):
    """One Preferences checkbox: value set before the slot connects so no
    change signal fires during construction. Pass *form* (+ label/label_w)
    to also add it as a form row; omit for caller-placed checkboxes."""
    chk = checkbox_class(text)
    chk.setChecked(checked)
    if tip is not None:
        chk.setToolTip(tip)
    chk.stateChanged.connect(slot)
    if form is not None:
        form.addRow(lbl(label, label_w), chk)
    return chk


def check_row(layout, text, tip):
    """Library-inspector checkbox row: hbox + stretch, gap_sm spacing after."""
    row = QHBoxLayout()
    row.setSpacing(theme.gap_sm)
    row.setContentsMargins(0, 0, 0, 0)
    chk = QCheckBox(text)
    chk.setToolTip(tip)
    row.addWidget(chk)
    row.addStretch()
    layout.addLayout(row)
    layout.addSpacing(theme.gap_sm)
    return chk


def path_row_layout(line_edit: QLineEdit, btn: QPushButton) -> QHBoxLayout:
    row = QHBoxLayout()
    row.setSpacing(theme.gap_sm)
    row.setContentsMargins(0, 0, 0, 0)
    row.addWidget(line_edit)
    row.addWidget(btn)
    return row


def sep() -> QFrame:
    s = QFrame()
    s.setFixedHeight(1)
    s.setStyleSheet(theme.prefs_sep_style())
    return s


def form(spacing: int = None) -> QFormLayout:
    _FGP_ALL = (
        QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow
        if _PYSIDE6 else QFormLayout.AllNonFixedFieldsGrow
    )
    f = QFormLayout()
    f.setFieldGrowthPolicy(_FGP_ALL)
    # FlexRow reflows column pairs only; without this a squeezed row collides label/control.
    f.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows if _PYSIDE6
                       else QFormLayout.WrapLongRows)
    f.setSpacing(spacing if spacing is not None else theme.prefs_row_gap)
    f.setContentsMargins(0, 0, 0, 0)
    return f


def card():
    c = QWidget()
    c.setProperty('role', 'section_card')
    c.setAttribute(Qt.WidgetAttribute.WA_StyledBackground if _PYSIDE6 else Qt.WA_StyledBackground, True)
    inner = QVBoxLayout(c)
    inner.setSpacing(theme.prefs_row_gap)
    inner.setContentsMargins(theme.gap_xl, theme.gap_lg, theme.gap_xl, theme.gap_lg)
    return c, inner


def card_compact():
    """Single-row utility sections — tighter vertical padding than card()."""
    c = QWidget()
    c.setProperty('role', 'section_card')
    c.setAttribute(Qt.WidgetAttribute.WA_StyledBackground if _PYSIDE6 else Qt.WA_StyledBackground, True)
    inner = QVBoxLayout(c)
    inner.setSpacing(theme.prefs_row_gap)
    inner.setContentsMargins(theme.gap_xl, theme.gap_sm, theme.gap_xl, theme.gap_sm)
    return c, inner


def form_col(f: QFormLayout) -> QWidget:
    w = QWidget()
    vl = QVBoxLayout(w)
    vl.setContentsMargins(0, 0, 0, 0)
    vl.setSpacing(0)
    vl.addLayout(f)
    return w


def section(layout: QVBoxLayout, text: str, first: bool = False, compact: bool = False) -> QVBoxLayout:
    """Appends a section header + card to layout; returns the inner card layout."""
    if not first:
        layout.addSpacing(theme.prefs_section_gap)
    title = hdr(text)
    title.setContentsMargins(theme.gap_md, 0, 0, 0)
    layout.addWidget(title)
    layout.addSpacing(theme.gap_md)
    c, inner = card_compact() if compact else card()
    layout.addWidget(c)
    return inner


def section_pair(layout: QVBoxLayout, text_a: str, text_b: str, columns_class=FlexRow):
    """Appends paired side-by-side sections; returns (inner_a, inner_b)."""
    _SP_EXP = QSizePolicy.Policy.Expanding if _PYSIDE6 else QSizePolicy.Expanding

    layout.addSpacing(theme.prefs_section_gap)

    def _panel(text):
        panel = QWidget()
        panel.setSizePolicy(_SP_EXP, _SP_EXP)
        pv = QVBoxLayout(panel)
        pv.setSpacing(theme.gap_md)
        pv.setContentsMargins(0, 0, 0, 0)
        title = hdr(text)
        title.setContentsMargins(theme.gap_md, 0, 0, 0)
        pv.addWidget(title)
        c, inner = card()
        pv.addWidget(c, 1)
        return panel, inner

    panel_a, inner_a = _panel(text_a)
    panel_b, inner_b = _panel(text_b)
    flex = columns_class([panel_a, panel_b], gap=theme.gap_xl)
    layout.addWidget(flex)
    return inner_a, inner_b


def progress_dialog(label: str, maximum: int, parent=None, minimum_width=None):
    """The one constructor for modal loading popups (UI_SYSTEM § Modal progress dialogs)."""
    try:
        from PySide6.QtWidgets import QProgressDialog, QProgressBar
        from PySide6.QtCore import Qt as _Qt
    except ImportError:
        from PySide2.QtWidgets import QProgressDialog, QProgressBar
        from PySide2.QtCore import Qt as _Qt
    # an unknown or single-item total shows a 0%-stuck bar the whole run — animate busy instead
    if maximum <= 1:
        maximum = 0

    class _BusySafe(QProgressDialog):
        def setValue(self, v):
            # on a (0,0) busy dialog Qt auto-resets at value >= maximum, killing the popup mid-run
            if self.maximum() == 0:
                return
            QProgressDialog.setValue(self, v)

    dlg = _BusySafe(label, 'Cancel', 0, maximum, parent)
    dlg.setWindowModality(_Qt.WindowModal)
    dlg.setMinimumDuration(0)
    dlg.setMinimumWidth(min(minimum_width or theme.dialog_min_w,
                            dlg.screen().availableGeometry().width()))
    dlg.findChild(QLabel).setAlignment(
        (_Qt.AlignmentFlag.AlignLeft | _Qt.AlignmentFlag.AlignVCenter) if _PYSIDE6
        else (_Qt.AlignLeft | _Qt.AlignVCenter))
    # Houdini's qss draws QProgressBar as a thin strip — the built-in % text can't fit and clips
    dlg.findChild(QProgressBar).setTextVisible(False)
    if maximum == 0:
        # a busy dialog gets no setValue (no-op above), which is what normally triggers QProgressDialog's show
        dlg.show()
    return dlg


try:
    from PySide6.QtWidgets import QInputDialog as _QInputDialogRef
except ImportError:
    from PySide2.QtWidgets import QInputDialog as _QInputDialogRef
_ORIG_QINPUT_GET_TEXT = _QInputDialogRef.getText


def prompt_text(parent, title: str, label: str, text: str = ''):
    """Single-line text prompt that reliably accepts Return/Enter inside Houdini.

    Houdini's QInputDialog.getText can leave the OK button without default-key
    focus or let ShortcutOverride swallow Return/Enter. Connecting
    QLineEdit.returnPressed and claiming ShortcutOverride ensures Enter submits.
    """
    try:
        from PySide6.QtWidgets import QDialog, QDialogButtonBox, QInputDialog
        from PySide6.QtCore import QEvent, Qt as _Qt
    except ImportError:
        from PySide2.QtWidgets import QDialog, QDialogButtonBox, QInputDialog
        from PySide2.QtCore import QEvent, Qt as _Qt

    if QInputDialog.getText != _ORIG_QINPUT_GET_TEXT:
        return QInputDialog.getText(parent, title, label, text=text)

    _RET = _Qt.Key.Key_Return if _PYSIDE6 else _Qt.Key_Return
    _ENT = _Qt.Key.Key_Enter if _PYSIDE6 else _Qt.Key_Enter
    _SC_OVR = QEvent.Type.ShortcutOverride if _PYSIDE6 else QEvent.ShortcutOverride
    _OK = QDialogButtonBox.StandardButton.Ok if _PYSIDE6 else QDialogButtonBox.Ok
    _CANCEL = QDialogButtonBox.StandardButton.Cancel if _PYSIDE6 else QDialogButtonBox.Cancel
    _ACCEPTED = QDialog.DialogCode.Accepted if _PYSIDE6 else QDialog.Accepted

    class _PromptLineEdit(QLineEdit):
        def event(self, ev):
            if ev.type() == _SC_OVR and ev.key() in (_RET, _ENT):
                ev.accept()
                return True
            return super().event(ev)

    dlg = QDialog(parent)
    dlg.setWindowTitle(title)
    dlg.setModal(True)
    dlg.setMinimumWidth(min(320, dlg.screen().availableGeometry().width()))

    lay = QVBoxLayout(dlg)
    lay.setSpacing(theme.gap_md)
    lay.addWidget(QLabel(label, dlg))

    edit = _PromptLineEdit(text, dlg)
    edit.selectAll()
    lay.addWidget(edit)

    buttons = QDialogButtonBox(_OK | _CANCEL, dlg)
    ok_btn = buttons.button(_OK)
    if ok_btn is not None:
        ok_btn.setDefault(True)
        ok_btn.setAutoDefault(True)
    buttons.accepted.connect(dlg.accept)
    buttons.rejected.connect(dlg.reject)
    edit.returnPressed.connect(dlg.accept)
    lay.addWidget(buttons)

    edit.setFocus()
    exec_fn = dlg.exec if hasattr(dlg, 'exec') else dlg.exec_
    accepted = exec_fn() == _ACCEPTED
    return edit.text(), accepted


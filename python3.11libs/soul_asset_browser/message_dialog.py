try:
    from PySide6 import QtWidgets
    from PySide6.QtCore import Qt, QTimer
except ImportError:
    from PySide2 import QtWidgets
    from PySide2.QtCore import Qt, QTimer

from soul_asset_browser.theme import theme, active_theme_qss
from soul_asset_browser.ui_helpers import form, hdr, lbl
from soul_ui_theme import status_text_style


class _ToolMessageDialog(QtWidgets.QDialog):
    def __init__(self, parent, text, buttons=('Close',), default_choice=0,
                 close_choice=0, details='', warning=False, summary='', paths=(),
                 note='', notice='', state='', primary_choice=None, title=None,
                 selection=None):
        super().__init__(parent)
        self._close_choice = close_choice
        self._placed = False
        available = parent.screen().availableGeometry()
        self.setWindowTitle(title if title is not None else parent.windowTitle())
        self.setWindowModality(Qt.WindowModal)
        self.setStyleSheet(active_theme_qss())
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(theme.prefs_col_gap, theme.prefs_col_gap,
                                  theme.prefs_col_gap, theme.prefs_col_gap)
        layout.setSpacing(theme.gap_lg)
        body = QtWidgets.QWidget()
        root = QtWidgets.QVBoxLayout(body)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(theme.gap_lg)
        self._body_layout = root
        self._scroll = QtWidgets.QScrollArea()
        self._scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setWidgetResizable(True)
        self._scroll.setWidget(body)
        self._scroll.viewport().setAutoFillBackground(False)
        layout.addWidget(self._scroll, 1)

        def label(value, style=''):
            widget = QtWidgets.QLabel(value)
            widget.setTextFormat(Qt.PlainText)
            widget.setWordWrap(True)
            policy = widget.sizePolicy()
            policy.setVerticalPolicy(QtWidgets.QSizePolicy.Maximum)
            widget.setSizePolicy(policy)
            if style:
                widget.setStyleSheet(style)
            return widget

        heading = hdr(text)
        heading.setTextFormat(Qt.PlainText)
        heading.setWordWrap(True)
        state = state or ('warning' if warning else '')
        if state:
            heading.setStyleSheet(status_text_style(theme, state))
        root.addWidget(heading)
        if summary:
            root.addWidget(label(summary, theme.muted_label_style()))
        if paths:
            root.addSpacing(theme.gap_lg)
            rows = form()
            for name, path in paths:
                name_label = lbl(name, theme.prefs_label_w_tab)
                name_label.setStyleSheet(theme.secondary_label_style())
                value = label(path)
                value.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
                policy = value.sizePolicy()
                policy.setHorizontalPolicy(QtWidgets.QSizePolicy.Ignored)
                value.setSizePolicy(policy)
                value.setMinimumWidth(0)
                rows.addRow(name_label, value)
            root.addLayout(rows)
        self.combo = None
        if selection is not None:
            from soul_asset_browser.ui_widgets import FitComboBox
            items, current = selection
            self.combo = FitComboBox()
            self.combo.addItems(items)
            self.combo.setCurrentIndex(current)
            root.addWidget(self.combo)
        if notice:
            root.addSpacing(theme.gap_lg)
            root.addWidget(label(notice, status_text_style(theme, state) if state else ''))
        self._details = None
        if details:
            self._details = QtWidgets.QPlainTextEdit()
            self._details.setReadOnly(True)
            self._details.setPlainText(details)
            self._details.setMaximumHeight(available.height() // 4)
            self._details.hide()
            root.addWidget(self._details, 1)
        if note:
            root.addSpacing(theme.gap_lg)
            root.addWidget(label(note, theme.muted_label_style()))
        root.addSpacing(theme.gap_lg)
        footer = QtWidgets.QHBoxLayout()
        self._footer = footer
        footer.setSpacing(theme.gap_lg)
        footer.addStretch()
        self._buttons = []
        for index, text in enumerate(buttons):
            button = QtWidgets.QPushButton(text)
            button.setAutoDefault(False)
            button.clicked.connect(lambda checked=False, index=index: self.done(index))
            self._buttons.append(button)
        self._buttons[default_choice].setDefault(True)
        self._buttons[default_choice].setFocus()
        self._primary = None
        if self._details is not None:
            review = QtWidgets.QPushButton('Review Details')
            review.setAutoDefault(False)
            review.clicked.connect(self._show_details)
            self._buttons.append(review)
        candidate = self._buttons[default_choice if primary_choice is None else primary_choice]
        if candidate.text() not in ('Close', 'Cancel', 'Discard and Close'):
            self._primary = candidate
        self._native_height = max(button.sizeHint().height() for button in self._buttons)
        order = [self._buttons[close_choice]] + [button for index, button in enumerate(self._buttons)
                                               if index != close_choice]
        if self._details is not None:
            order.remove(review)
            order.insert(0, review)
        for button in order:
            if button is not self._primary:
                footer.addWidget(button)
        if self._primary is not None:
            footer.addWidget(self._primary)
            self._primary.setStyleSheet(
                theme.primary_btn_style(self._primary.fontMetrics().height())
                + 'QPushButton { padding-top: 0px; padding-bottom: 0px; }')
        layout.addLayout(footer)
        self.setMinimumWidth(min(theme.dialog_message_w,
                                 available.width() - theme.prefs_col_gap * 2))
        self.setMaximumHeight(available.height() - theme.prefs_col_gap * 2)
        self.adjustSize()
        self._fit_content_height()

    def _fit_content_height(self):
        margins = self.layout().contentsMargins()
        width = self._scroll.viewport().width()
        height = (self._body_layout.totalHeightForWidth(width) + self._footer.sizeHint().height()
                  + margins.top() + margins.bottom() + self.layout().spacing()
                  + self._scroll.height() - self._scroll.viewport().height())
        self.resize(self.width(), min(height, self.maximumHeight()))

    def _fit_buttons(self):
        if self._primary is not None:
            peers = [button.height() for button in self._buttons if button is not self._primary]
            self._primary.setFixedHeight(max(peers) if peers else self._native_height)
        self._fit_content_height()

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self._place_initial)

    def _place_initial(self):
        self._fit_buttons()
        if self._placed:
            return
        owner = self.parentWidget().window()
        available = owner.screen().availableGeometry()
        frame = self.frameGeometry()
        frame.moveCenter(owner.frameGeometry().center())
        frame.moveLeft(max(available.left(), min(frame.left(), available.right() - frame.width() + 1)))
        frame.moveTop(max(available.top(), min(frame.top(), available.bottom() - frame.height() + 1)))
        self.move(frame.topLeft())
        self._placed = True

    def _show_details(self):
        self._details.show()
        self._fit_content_height()

    def reject(self):
        self.done(self._close_choice)


def message(text, parent=None, **content):
    if parent is None:
        import hou
        parent = hou.qt.mainWindow()
    dialog = _ToolMessageDialog(parent, text, **content)
    try:
        return (dialog.exec if hasattr(dialog, 'exec') else dialog.exec_)()
    finally:
        dialog.deleteLater()


def choose_item(parent, title, text, items, current=0, action='Use Selection', summary=''):
    if parent is None:
        import hou
        parent = hou.qt.mainWindow()
    dialog = _ToolMessageDialog(parent, text, buttons=(action, 'Cancel'), close_choice=1,
                                title=title, summary=summary, selection=(items, current))
    accepted = (dialog.exec if hasattr(dialog, 'exec') else dialog.exec_)() == 0
    selected = dialog.combo.currentText()
    dialog.deleteLater()
    return selected, accepted

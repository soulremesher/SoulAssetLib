try:
    from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLineEdit, QLabel, QSizePolicy, QToolButton
    from PySide6.QtCore import Signal, Qt
except ImportError:
    from PySide2.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLineEdit, QLabel, QSizePolicy, QToolButton
    from PySide2.QtCore import Signal, Qt

from soul_ui_theme import status_text_style
from . import asset_root
from .theme import theme
from .ui_helpers import form, form_col, lbl
from .ui_widgets import FitComboBox, FlexRow


class _VariableCombo(FitComboBox):
    def showPopup(self):
        selected = self.currentData()
        self.blockSignals(True)
        self.clear()
        names = asset_root.variable_options()
        if selected and selected not in names:
            names.append(selected)
        for name in names:
            label = '$' + name + (' (Default)' if asset_root.DEFAULT_VARIABLE and name == asset_root.DEFAULT_VARIABLE else '')
            self.addItem(label, name)
        self.addItem('New variable', '')
        self.setCurrentIndex(self.findData(selected))
        self.blockSignals(False)
        super().showPopup()


class _VariableColumns(FlexRow):
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.updateGeometry()


class AssetRootPicker(QWidget):
    changed = Signal(str)
    renamed = Signal(str)

    def __init__(self, parent=None, optional=False, responsive=False):
        super().__init__(parent)
        form_factory, columns_class = form, _VariableColumns
        if responsive:
            from .preferences_layout import PreferenceForm, PreferenceColumns
            form_factory, columns_class = PreferenceForm, PreferenceColumns
        label_width = theme.prefs_reading_label_w if responsive else None
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred if responsive else QSizePolicy.Maximum)
        self._default_root = ''
        self._replace_default_root = False
        self._optional = optional
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme.gap_sm)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(theme.gap_sm)
        self.toggle = QToolButton()
        self.toggle.setCheckable(True)
        self.toggle.setArrowType(Qt.RightArrow)
        self.toggle.setStyleSheet(theme.disclosure_style())
        self.toggle.setToolTip('Names the variable used for library paths.')
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setStyleSheet(theme.muted_label_style())
        self.summary.setCursor(Qt.PointingHandCursor)
        self.summary.setToolTip(self.toggle.toolTip())
        self.summary.mousePressEvent = lambda event: self.toggle.click()
        header.addWidget(self.toggle)
        header.addWidget(self.summary, 1)
        layout.addLayout(header)
        self.body = QWidget()
        body_layout = QVBoxLayout(self.body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(theme.gap_sm)
        rows = form_factory()
        self.combo = _VariableCombo()
        self.combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        for name in asset_root.variable_options():
            self.combo.addItem('$' + name, name)
        self.combo.addItem('New variable', '')
        self.combo.setToolTip('Uses a SoulAssetLib-managed variable or an existing Houdini variable.')
        rows.addRow(lbl('Asset Variable:', label_width), self.combo)
        self.custom = QLineEdit()
        self.custom.setPlaceholderText('MY_ASSETS')
        self.custom.setToolTip('Names the variable SoulAssetLib saves for your asset folder.\nEnter its name with or without $.')
        self.custom_label = lbl('Variable Name:', label_width)
        rows.addRow(self.custom_label, self.custom)
        self.preview = QLabel()
        self.preview.setTextFormat(Qt.PlainText)
        self.preview.setWordWrap(True)
        self.preview.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        self.preview.setStyleSheet(theme.muted_label_style())
        preview_policy = self.preview.sizePolicy()
        preview_policy.setHorizontalPolicy(QSizePolicy.Ignored)
        self.preview.setSizePolicy(preview_policy)
        self.preview.setMinimumWidth(0)
        self.preview.setToolTip('Folder this variable points to in the current Houdini session.')
        self.status = QLabel()
        self.status.setWordWrap(True)
        if optional:
            rows.addRow(lbl('Resolved Folder:', label_width), self.preview)
            body_layout.addLayout(rows)
            body_layout.addWidget(self.status)
        else:
            controls = form_col(rows)
            details = QWidget()
            details_layout = QVBoxLayout(details)
            details_layout.setContentsMargins(0, 0, 0, 0)
            details_layout.setSpacing(theme.gap_sm)
            folder_row = form_factory()
            folder_row.addRow(lbl('Resolved Folder:', label_width), self.preview)
            details_layout.addLayout(folder_row)
            details_layout.addWidget(self.status)
            self.columns = columns_class([controls, details], gap=theme.prefs_col_gap)
            body_layout.addWidget(self.columns)
        layout.addWidget(self.body)
        self.body.hide()
        self.toggle.toggled.connect(self.body.setVisible)
        self.toggle.toggled.connect(
            lambda expanded: self.toggle.setArrowType(Qt.DownArrow if expanded else Qt.RightArrow))
        self.combo.currentIndexChanged.connect(self._selection_changed)
        self.custom.textChanged.connect(self._refresh)
        self.custom.editingFinished.connect(self._changed)
        self.set_variable(asset_root.preferred_variable())

    def set_variable(self, name):
        self.combo.blockSignals(True)
        self.custom.blockSignals(True)
        index = self.combo.findData(name)
        if index < 0:
            index = self.combo.count() - 1
            self.combo.insertItem(index, '$' + name, name)
        self.custom.setText(name if asset_root.is_managed(name) else '')
        self.combo.setCurrentIndex(index)
        self.combo.blockSignals(False)
        self.custom.blockSignals(False)
        self._refresh()

    def variable(self):
        selected = self.combo.currentData()
        return asset_root.variable_name(self.custom.text() if not selected or asset_root.is_managed(selected) else selected)

    def _selection_changed(self, *args):
        selected = self.combo.currentData()
        self.custom.setText(selected if selected and asset_root.is_managed(selected) else '')
        if self._refresh():
            self.changed.emit(self.variable())

    def set_default_root(self, path, replace=False):
        self._default_root = path
        self._replace_default_root = replace
        self._refresh()

    def _refresh(self, *args):
        custom = not self.combo.currentData() or asset_root.is_managed(self.combo.currentData())
        self.custom.setVisible(custom)
        self.custom_label.setVisible(custom)
        name = self.variable()
        root = asset_root.resolved_root(name) if name else ''
        conflict = custom and name and asset_root.name_conflict(name)
        if custom:
            root = (self._default_root if self._optional else '') or asset_root.resolved_root(
                self.combo.currentData() or asset_root.preferred_variable())
        self.preview.setText(root.replace('\\', '/'))
        if not name:
            message, state = 'Enter a variable name using letters, numbers, and underscores.', 'warning'
        elif conflict:
            message, state = 'This variable name is already in use. Choose another name.', 'warning'
        elif not root and not custom:
            message, state = '${} does not resolve to an absolute folder path in Houdini.'.format(name), 'warning'
        elif not root:
            message, state = 'Choose a folder in setup to define this variable.', 'muted'
        elif name in ('HIP', 'JOB'):
            message, state = '${} can change with the scene or project.'.format(name), 'warning'
        elif custom:
            message, state = 'Renaming keeps library folders unchanged. The old name remains available for saved scenes.', 'muted'
        else:
            message, state = 'New libraries only. Folders outside this root keep absolute paths.', 'muted'
        self.status.setText(message)
        self.status.setStyleSheet(status_text_style(theme, state))
        summary = 'Asset Variable (Optional)' if self._optional else 'Asset Variable'
        if name and name != asset_root.DEFAULT_VARIABLE:
            summary += ': $' + name
            if not root:
                summary += ' (Unavailable)'
        self.summary.setText(summary)
        self.toggle.setAccessibleName(summary)
        return bool(name and not conflict and (root or custom))

    def _changed(self, *args):
        if self._refresh():
            self.renamed.emit(self.variable())

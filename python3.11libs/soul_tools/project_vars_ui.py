"""Project Variables and File Link Manager UI for SoulAssetLib.

Provides interactive variable management and scene absolute-path auditing and fixing.
Can be used embedded as a tab in SoulAssetBrowser or as a standalone dialog.
"""
from __future__ import annotations

import os
from typing import List, Optional

try:
    from PySide6 import QtCore, QtGui, QtWidgets
    from PySide6.QtCore import Qt, Signal
except ImportError:
    from PySide2 import QtCore, QtGui, QtWidgets
    from PySide2.QtCore import Qt
    from PySide2.QtCore import Signal

try:
    import hou
except ImportError:
    hou = None

from . import project_vars
from .project_vars import ProjectVariable, SceneFileReference

try:
    from soul_asset_browser.theme import theme, _derive_native_tokens
    _derive_native_tokens(theme)
    from soul_ui_theme import theme_qcolor, apply_table_style, table_header_style
except ImportError:
    class DummyTheme:
        accent = '#ea8200'
        accent_hover = '#f59e0b'
        accent_pressed = '#c26a00'
        accent_border = '#c26a00'
        text_on_accent = '#ffffff'
        button_bg = '#323232'
        button_hover = '#3d3d3d'
        button_pressed = '#282828'
        text_primary = '#eeeeee'
        text_muted = '#888888'
        border_field = '#444444'
        border_radius = '3px'
        input_bg = '#222222'
        status_error = '#e07070'
        status_warning = '#c08060'
        status_success = '#6cbf6c'
        def primary_btn_style(self, h=None): return ''
        def secondary_btn_style(self, h=None): return ''
        def tab_bar_style(self): return ''
    theme = DummyTheme()
    def theme_qcolor(c):
        return QtGui.QColor(c)


def _make_dot_icon(color_val: str, size: int = 10) -> QtGui.QIcon:
    pm = QtGui.QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.Antialiasing, True)
    p.setPen(Qt.NoPen)
    p.setBrush(theme_qcolor(color_val))
    margin = 2.0
    p.drawEllipse(QtCore.QRectF(margin, margin, size - margin * 2, size - margin * 2))
    p.end()
    return QtGui.QIcon(pm)


def _make_search_icon(color_val: str, size: int = 14) -> QtGui.QIcon:
    pm = QtGui.QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.Antialiasing, True)
    pen = QtGui.QPen(theme_qcolor(color_val), 1.6)
    pen.setCapStyle(Qt.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    p.drawEllipse(QtCore.QRectF(2.2, 2.2, size * 0.52, size * 0.52))
    r_end = 2.2 + size * 0.52 * 0.85
    p.drawLine(QtCore.QPointF(r_end, r_end), QtCore.QPointF(size - 2.2, size - 2.2))
    p.end()
    return QtGui.QIcon(pm)


def _make_link_icon(color_val: str, size: int = 14) -> QtGui.QIcon:
    pm = QtGui.QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.Antialiasing, True)
    pen = QtGui.QPen(theme_qcolor(color_val), 1.6)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    # Chain-link glyph (two interlocking rounded capsules tilted 45°)
    p.translate(size * 0.5, size * 0.5)
    p.rotate(-45)
    p.drawRoundedRect(QtCore.QRectF(-5.2, -2.1, 5.8, 4.2), 2.1, 2.1)
    p.drawRoundedRect(QtCore.QRectF(-0.6, -2.1, 5.8, 4.2), 2.1, 2.1)
    p.end()
    return QtGui.QIcon(pm)


class VariableEditDialog(QtWidgets.QDialog):
    """Dialog to create or edit a project variable."""

    def __init__(self, var: Optional[ProjectVariable] = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Edit Variable' if var else 'New Project Variable')
        self.resize(520, 240)
        self.var = var

        layout = QtWidgets.QVBoxLayout(self)
        layout.setSpacing(12)

        form = QtWidgets.QFormLayout()
        form.setSpacing(10)

        # Name
        self.name_edit = QtWidgets.QLineEdit(var.name if var else '')
        self.name_edit.setPlaceholderText('e.g. ASSETS, CACHE')
        form.addRow('Variable Name:', self.name_edit)

        # Value / Path
        val_layout = QtWidgets.QHBoxLayout()
        val_layout.setSpacing(6)
        self.val_edit = QtWidgets.QLineEdit(var.value if var else '')
        self.val_edit.setPlaceholderText('e.g. D:/Projects/Assets or $JOB/assets')
        self.val_edit.textChanged.connect(self._check_auto_relativize)

        self.btn_browse = QtWidgets.QPushButton('Browse...')
        self.btn_browse.setStyleSheet(theme.secondary_btn_style())
        self.btn_browse.clicked.connect(self._on_browse)
        val_layout.addWidget(self.val_edit, 1)
        val_layout.addWidget(self.btn_browse)
        form.addRow('Path / Value:', val_layout)

        # Auto-relativize suggestion banner
        self.lbl_suggestion = QtWidgets.QLabel('')
        self.lbl_suggestion.setStyleSheet(f'color: {theme.accent}; font-size: 11px;')
        self.lbl_suggestion.setVisible(False)
        self.btn_apply_suggestion = QtWidgets.QPushButton('Use Relative Path')
        self.btn_apply_suggestion.setStyleSheet(theme.secondary_btn_style())
        self.btn_apply_suggestion.setVisible(False)
        self.btn_apply_suggestion.clicked.connect(self._apply_suggestion)
        sug_row = QtWidgets.QHBoxLayout()
        sug_row.addWidget(self.lbl_suggestion, 1)
        sug_row.addWidget(self.btn_apply_suggestion)
        form.addRow('', sug_row)

        # Description
        self.desc_edit = QtWidgets.QLineEdit(var.description if var else '')
        self.desc_edit.setPlaceholderText('Optional short description')
        form.addRow('Description:', self.desc_edit)

        layout.addLayout(form)
        layout.addStretch()

        # Buttons
        btn_box = QtWidgets.QHBoxLayout()
        btn_box.addStretch()
        self.btn_cancel = QtWidgets.QPushButton('Cancel')
        self.btn_cancel.setStyleSheet(theme.secondary_btn_style())
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_save = QtWidgets.QPushButton('Save Variable')
        self.btn_save.setStyleSheet(theme.primary_btn_style())
        self.btn_save.clicked.connect(self._on_save)
        btn_box.addWidget(self.btn_cancel)
        btn_box.addWidget(self.btn_save)
        layout.addLayout(btn_box)

        if var:
            self.name_edit.setEnabled(var.name not in ('JOB', 'HIP'))

    def _on_browse(self):
        curr = self.val_edit.text().strip()
        start = curr if os.path.isdir(curr) else os.path.expanduser('~')
        path = QtWidgets.QFileDialog.getExistingDirectory(self, 'Select Directory for Variable', start)
        if path:
            self.val_edit.setText(path.replace('\\', '/'))

    def _check_auto_relativize(self):
        txt = self.val_edit.text().strip()
        if not txt or txt.startswith('$'):
            self.lbl_suggestion.setVisible(False)
            self.btn_apply_suggestion.setVisible(False)
            return

        proposal = project_vars.auto_relativize_path_proposal(txt)
        if proposal and proposal[0] != txt:
            self._suggested_path, self._suggested_var = proposal
            self.lbl_suggestion.setText(f'Relative: {self._suggested_path}')
            self.lbl_suggestion.setVisible(True)
            self.btn_apply_suggestion.setVisible(True)
        else:
            self.lbl_suggestion.setVisible(False)
            self.btn_apply_suggestion.setVisible(False)

    def _apply_suggestion(self):
        if hasattr(self, '_suggested_path'):
            self.val_edit.setText(self._suggested_path)

    def _on_save(self):
        name = self.name_edit.text().strip().lstrip('$')
        val = self.val_edit.text().strip()
        desc = self.desc_edit.text().strip()

        if not name:
            QtWidgets.QMessageBox.warning(self, 'Invalid Name', 'Variable name cannot be empty.')
            return

        try:
            project_vars.set_project_variable(name, val, description=desc)
            self.accept()
        except Exception as e:
            QtWidgets.QMessageBox.critical(self, 'Error Saving Variable', str(e))


class _DeletableTableWidget(QtWidgets.QTableWidget):
    """QTableWidget that intercepts Delete and Backspace keys in Houdini's shortcut environment."""
    delete_requested = Signal()

    def event(self, event):
        if event.type() == QtCore.QEvent.ShortcutOverride and event.key() in (QtCore.Qt.Key_Delete, QtCore.Qt.Key_Backspace):
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event):
        if event.key() in (QtCore.Qt.Key_Delete, QtCore.Qt.Key_Backspace):
            self.delete_requested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class ProjectVarsWidget(QtWidgets.QWidget):
    """Embeddable Widget for Project Variables and File Link Manager.

    mode:
      - 'both': nested sub-tabs ('Variables' + 'File Linker') for standalone dialogs.
      - 'vars': Project Variables page only (no nested QTabWidget).
      - 'links': File Linker page only (no nested QTabWidget).
    """

    def __init__(self, parent=None, mode: str = 'both'):
        super().__init__(parent)
        self._mode = mode
        self._all_file_refs: List[SceneFileReference] = []

        main_layout = QtWidgets.QVBoxLayout(self)
        main_layout.setContentsMargins(10, 10, 10, 10)
        main_layout.setSpacing(10)

        self.tabs: Optional[QtWidgets.QTabWidget] = None
        if mode == 'both':
            self.tabs = QtWidgets.QTabWidget()
            main_layout.addWidget(self.tabs, 1)

            self.tab_vars = QtWidgets.QWidget()
            self._build_vars_tab()
            self.tabs.addTab(self.tab_vars, 'Variables')

            self.tab_links = QtWidgets.QWidget()
            self._build_links_tab()
            self.tabs.addTab(self.tab_links, 'File Linker')
        elif mode == 'vars':
            self.tab_vars = QtWidgets.QWidget(self)
            self._build_vars_tab(flat=True)
            main_layout.addWidget(self.tab_vars, 1)
        elif mode == 'links':
            self.tab_links = QtWidgets.QWidget(self)
            self._build_links_tab(flat=True)
            main_layout.addWidget(self.tab_links, 1)
        else:
            raise ValueError(f'Unknown ProjectVarsWidget mode: {mode!r}')

        # Initial load and styling
        self.restyle_theme()
        if hasattr(self, 'vars_table'):
            self.refresh_variables()

    def restyle_theme(self):
        """Update all widgets, tabs, buttons, icons, and tables to match active Houdini theme."""
        try:
            from soul_asset_browser.theme import theme, _derive_native_tokens
            _derive_native_tokens(theme)
            from soul_ui_theme import apply_table_style, table_header_style
        except ImportError:
            return

        if self.tabs is not None:
            tab_css = theme.tab_bar_style()
            if self.tabs.styleSheet() != tab_css:
                self.tabs.setStyleSheet(tab_css)

        p_style = theme.primary_btn_style()
        s_style = theme.secondary_btn_style()
        h_style = table_header_style(theme)

        if hasattr(self, 'vars_table'):
            if self.btn_add_var.styleSheet() != p_style:
                self.btn_add_var.setStyleSheet(p_style)
            if self.btn_edit_var.styleSheet() != s_style:
                self.btn_edit_var.setStyleSheet(s_style)
            if self.btn_del_var.styleSheet() != s_style:
                self.btn_del_var.setStyleSheet(s_style)
            if self.btn_refresh_vars.styleSheet() != s_style:
                self.btn_refresh_vars.setStyleSheet(s_style)
            apply_table_style(self.vars_table, theme)
            if self.vars_table.horizontalHeader().styleSheet() != h_style:
                self.vars_table.horizontalHeader().setStyleSheet(h_style)

        if hasattr(self, 'links_table'):
            if self.btn_scan.styleSheet() != p_style:
                self.btn_scan.setStyleSheet(p_style)
            if self.btn_fix.styleSheet() != p_style:
                self.btn_fix.setStyleSheet(p_style)
            on_acc = getattr(theme, 'text_on_accent', '#ffffff')
            self.btn_scan.setIcon(_make_search_icon(on_acc))
            self.btn_fix.setIcon(_make_link_icon(on_acc))
            self.lbl_stats.setStyleSheet(f'color: {theme.text_muted};')
            apply_table_style(self.links_table, theme)
            if self.links_table.horizontalHeader().styleSheet() != h_style:
                self.links_table.horizontalHeader().setStyleSheet(h_style)

        self._recolor_table_statuses()

    def _recolor_table_statuses(self):
        dot_ok = _make_dot_icon(theme.status_success)
        dot_err = _make_dot_icon(theme.status_error)
        dot_muted = _make_dot_icon(theme.text_muted)
        if hasattr(self, 'vars_table'):
            for row in range(self.vars_table.rowCount()):
                st = self.vars_table.item(row, 3)
                if st is None:
                    continue
                txt = st.text()
                if txt == 'Valid':
                    st.setIcon(dot_ok)
                    st.setForeground(QtGui.QBrush(theme_qcolor(theme.status_success)))
                elif txt == 'Missing':
                    st.setIcon(dot_err)
                    st.setForeground(QtGui.QBrush(theme_qcolor(theme.status_error)))
                else:
                    st.setIcon(dot_muted)
                    st.setForeground(QtGui.QBrush(theme_qcolor(theme.text_muted)))
        if hasattr(self, 'links_table'):
            for row in range(self.links_table.rowCount()):
                st = self.links_table.item(row, 4)
                if st is None:
                    continue
                if st.text() == 'Exists':
                    st.setIcon(dot_ok)
                    st.setForeground(QtGui.QBrush(theme_qcolor(theme.status_success)))
                else:
                    st.setIcon(dot_err)
                    st.setForeground(QtGui.QBrush(theme_qcolor(theme.status_error)))
                raw_item = self.links_table.item(row, 3)
                ref = (self.links_table.item(row, 0).data(Qt.UserRole)
                       if self.links_table.item(row, 0) else None)
                if raw_item is not None and ref is not None and ref.is_absolute:
                    raw_item.setForeground(QtGui.QBrush(theme_qcolor(theme.status_warning)))
                sug_item = self.links_table.item(row, 5)
                if sug_item is not None and sug_item.text():
                    sug_item.setForeground(QtGui.QBrush(theme_qcolor(theme.accent_border)))

    # -------------------------------------------------------------------------
    # TAB 1: Project Variables
    # -------------------------------------------------------------------------
    def _build_vars_tab(self, flat: bool = False):
        layout = QtWidgets.QVBoxLayout(self.tab_vars)
        layout.setContentsMargins(0, 4, 0, 0) if flat else layout.setContentsMargins(6, 10, 6, 6)
        layout.setSpacing(10)

        # Table
        self.vars_table = _DeletableTableWidget()
        self.vars_table.setColumnCount(5)
        self.vars_table.setHorizontalHeaderLabels(['Variable', 'Value', 'Resolved Path', 'Status', 'Scope'])
        self.vars_table.verticalHeader().setVisible(False)
        self.vars_table.setShowGrid(False)
        self.vars_table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        self.vars_table.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)
        self.vars_table.horizontalHeader().setSectionResizeMode(2, QtWidgets.QHeaderView.Stretch)
        self.vars_table.horizontalHeader().setSectionResizeMode(3, QtWidgets.QHeaderView.ResizeToContents)
        self.vars_table.horizontalHeader().setSectionResizeMode(4, QtWidgets.QHeaderView.ResizeToContents)
        self.vars_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.vars_table.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.vars_table.setAlternatingRowColors(True)
        self.vars_table.doubleClicked.connect(self._on_edit_variable)
        self.vars_table.delete_requested.connect(self._on_delete_variable)
        layout.addWidget(self.vars_table, 1)

        # Button Bar
        btn_bar = QtWidgets.QHBoxLayout()
        btn_bar.setSpacing(8)

        self.btn_add_var = QtWidgets.QPushButton('+ Add')
        self.btn_add_var.setStyleSheet(theme.primary_btn_style())
        self.btn_add_var.clicked.connect(self._on_add_variable)

        self.btn_edit_var = QtWidgets.QPushButton('Edit')
        self.btn_edit_var.setStyleSheet(theme.secondary_btn_style())
        self.btn_edit_var.clicked.connect(self._on_edit_variable)

        self.btn_del_var = QtWidgets.QPushButton('Delete')
        self.btn_del_var.setStyleSheet(theme.secondary_btn_style())
        self.btn_del_var.clicked.connect(self._on_delete_variable)

        self.btn_refresh_vars = QtWidgets.QPushButton('Refresh')
        self.btn_refresh_vars.setStyleSheet(theme.secondary_btn_style())
        self.btn_refresh_vars.clicked.connect(self.refresh_variables)

        btn_bar.addWidget(self.btn_add_var)
        btn_bar.addWidget(self.btn_edit_var)
        btn_bar.addWidget(self.btn_del_var)
        btn_bar.addWidget(self.btn_refresh_vars)
        btn_bar.addStretch()

        layout.addLayout(btn_bar)

    def refresh_variables(self):
        if not hasattr(self, 'vars_table'):
            return
        variables = project_vars.get_project_variables()
        self.vars_table.setRowCount(len(variables))
        dot_ok = _make_dot_icon(theme.status_success)
        dot_err = _make_dot_icon(theme.status_error)
        dot_muted = _make_dot_icon(theme.text_muted)

        for row, var in enumerate(variables):
            # Name
            name_item = QtWidgets.QTableWidgetItem(f"${var.name}")
            name_item.setFont(QtGui.QFont('Consolas', 9, QtGui.QFont.Bold))
            self.vars_table.setItem(row, 0, name_item)

            # Value
            val_item = QtWidgets.QTableWidgetItem(var.value)
            self.vars_table.setItem(row, 1, val_item)

            # Resolved
            exp_item = QtWidgets.QTableWidgetItem(var.expanded)
            exp_item.setForeground(QtGui.QBrush(theme_qcolor(theme.text_muted)))
            self.vars_table.setItem(row, 2, exp_item)

            # Status
            if var.exists:
                status_item = QtWidgets.QTableWidgetItem(dot_ok, 'Valid')
                status_item.setForeground(QtGui.QBrush(theme_qcolor(theme.status_success)))
            elif var.value and os.path.isabs(var.expanded or var.value):
                status_item = QtWidgets.QTableWidgetItem(dot_err, 'Missing')
                status_item.setForeground(QtGui.QBrush(theme_qcolor(theme.status_error)))
            else:
                status_item = QtWidgets.QTableWidgetItem(dot_muted, 'String')
                status_item.setForeground(QtGui.QBrush(theme_qcolor(theme.text_muted)))
            self.vars_table.setItem(row, 3, status_item)

            # Scope
            scope_label = var.description or var.scope
            if var.scope == 'scene':
                scope_label = 'Scene'
            elif var.scope == 'env_file':
                scope_label = var.description or 'Env File'
            elif var.scope == 'houdini':
                scope_label = 'Houdini'
            elif var.scope == 'environment':
                scope_label = 'System'
            desc_item = QtWidgets.QTableWidgetItem(scope_label)
            desc_item.setForeground(QtGui.QBrush(theme_qcolor(theme.text_muted)))
            self.vars_table.setItem(row, 4, desc_item)

        # Also refresh replace combo box in Tab 2
        self._update_replace_combo(variables)

    def _on_add_variable(self):
        dlg = VariableEditDialog(parent=self)
        if dlg.exec_():
            self.refresh_variables()

    def _on_edit_variable(self):
        row = self.vars_table.currentRow()
        if row < 0:
            return
        name = self.vars_table.item(row, 0).text().lstrip('$')
        variables = {v.name: v for v in project_vars.get_project_variables()}
        var = variables.get(name)
        if not var:
            return
        dlg = VariableEditDialog(var=var, parent=self)
        if dlg.exec_():
            self.refresh_variables()

    def _on_delete_variable(self):
        row = self.vars_table.currentRow()
        if row < 0:
            return
        name = self.vars_table.item(row, 0).text().lstrip('$')
        if project_vars.is_houdini_default_or_system(name):
            QtWidgets.QMessageBox.warning(self, 'Protected Variable', f'${name} is a core or system variable and cannot be deleted.')
            return
        reply = QtWidgets.QMessageBox.question(
            self, 'Delete Variable', f'Are you sure you want to delete ${name}?',
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No
        )
        if reply == QtWidgets.QMessageBox.Yes:
            project_vars.remove_project_variable(name)
            self.refresh_variables()

    # -------------------------------------------------------------------------
    # TAB 2: File Linker
    # -------------------------------------------------------------------------
    def _build_links_tab(self, flat: bool = False):
        layout = QtWidgets.QVBoxLayout(self.tab_links)
        layout.setContentsMargins(0, 4, 0, 0) if flat else layout.setContentsMargins(6, 10, 6, 6)
        layout.setSpacing(10)

        # Filter bar
        filter_row = QtWidgets.QHBoxLayout()
        filter_row.setSpacing(10)

        on_acc = getattr(theme, 'text_on_accent', '#ffffff')
        self.btn_scan = QtWidgets.QPushButton('Scan Scene')
        self.btn_scan.setIcon(_make_search_icon(on_acc))
        self.btn_scan.setCursor(Qt.PointingHandCursor)
        self.btn_scan.setToolTip('Scan scene nodes for hardcoded file references.')
        self.btn_scan.setStyleSheet(theme.primary_btn_style())
        self.btn_scan.clicked.connect(self.scan_scene_references)
        filter_row.addWidget(self.btn_scan)

        self.chk_abs_only = QtWidgets.QCheckBox('Absolute Only')
        self.chk_abs_only.setChecked(True)
        self.chk_abs_only.toggled.connect(self._apply_table_filters)
        filter_row.addWidget(self.chk_abs_only)

        self.chk_missing_only = QtWidgets.QCheckBox('Missing Only')
        self.chk_missing_only.setChecked(False)
        self.chk_missing_only.toggled.connect(self._apply_table_filters)
        filter_row.addWidget(self.chk_missing_only)

        self.combo_context = QtWidgets.QComboBox()
        self.combo_context.addItems(['All Contexts', 'Solaris (/stage)', 'SOPs (/obj)', 'Materials (/mat)', 'Outputs (/out)'])
        self.combo_context.currentIndexChanged.connect(self._apply_table_filters)
        filter_row.addWidget(self.combo_context)

        self.search_edit = QtWidgets.QLineEdit()
        self.search_edit.setPlaceholderText('Filter node or path...')
        self.search_edit.textChanged.connect(self._apply_table_filters)
        filter_row.addWidget(self.search_edit, 1)

        self.lbl_stats = QtWidgets.QLabel('')
        self.lbl_stats.setStyleSheet(f'color: {theme.text_muted};')
        filter_row.addWidget(self.lbl_stats)

        layout.addLayout(filter_row)

        # Table
        self.links_table = QtWidgets.QTableWidget()
        self.links_table.setColumnCount(7)
        self.links_table.setHorizontalHeaderLabels([
            'Node', 'Type', 'Parm', 'Path', 'Status', 'Suggested', 'Context'
        ])
        self.links_table.verticalHeader().setVisible(False)
        self.links_table.setShowGrid(False)
        self.links_table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        self.links_table.horizontalHeader().setSectionResizeMode(1, QtWidgets.QHeaderView.ResizeToContents)
        self.links_table.horizontalHeader().setSectionResizeMode(2, QtWidgets.QHeaderView.ResizeToContents)
        self.links_table.horizontalHeader().setSectionResizeMode(3, QtWidgets.QHeaderView.Stretch)
        self.links_table.horizontalHeader().setSectionResizeMode(4, QtWidgets.QHeaderView.ResizeToContents)
        self.links_table.horizontalHeader().setSectionResizeMode(5, QtWidgets.QHeaderView.Stretch)
        self.links_table.horizontalHeader().setSectionResizeMode(6, QtWidgets.QHeaderView.ResizeToContents)
        self.links_table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.links_table.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self.links_table.setAlternatingRowColors(True)
        self.links_table.itemSelectionChanged.connect(self._on_table_selection_changed)
        self.links_table.doubleClicked.connect(self._on_jump_to_node)
        layout.addWidget(self.links_table, 1)

        # Action Bar at bottom
        action_bar = QtWidgets.QHBoxLayout()
        action_bar.setContentsMargins(0, 4, 0, 0)
        action_bar.setSpacing(10)

        self.btn_fix = QtWidgets.QPushButton('Fix Paths')
        self.btn_fix.setIcon(_make_link_icon(on_acc))
        self.btn_fix.setCursor(Qt.PointingHandCursor)
        self.btn_fix.setToolTip('Replace matching absolute paths with project variables.')
        self.btn_fix.setStyleSheet(theme.primary_btn_style())
        self.btn_fix.clicked.connect(self._on_fix_paths)
        action_bar.addWidget(self.btn_fix)
        action_bar.addStretch()

        layout.addLayout(action_bar)

    def _update_replace_combo(self, variables: List[ProjectVariable]):
        pass

    def scan_scene_references(self):
        self.btn_scan.setEnabled(False)
        self.lbl_stats.setText('Scanning scene nodes...')
        QtWidgets.QApplication.processEvents()

        try:
            self._all_file_refs = project_vars.scan_scene_file_references()
        except Exception as e:
            QtWidgets.QMessageBox.critical(self, 'Scan Error', str(e))
            self._all_file_refs = []

        self._apply_table_filters()
        self.btn_scan.setEnabled(True)

    def _apply_table_filters(self):
        abs_only = self.chk_abs_only.isChecked()
        missing_only = self.chk_missing_only.isChecked()
        ctx_filter = self.combo_context.currentText()
        query = self.search_edit.text().strip().lower()

        filtered: List[SceneFileReference] = []
        for ref in self._all_file_refs:
            if abs_only and not ref.is_absolute:
                continue
            if missing_only and ref.exists:
                continue
            if ctx_filter != 'All Contexts':
                if 'Solaris' in ctx_filter and ref.context != 'stage':
                    continue
                if 'SOPs' in ctx_filter and ref.context != 'obj':
                    continue
                if 'Materials' in ctx_filter and ref.context != 'mat':
                    continue
                if 'Outputs' in ctx_filter and ref.context != 'out':
                    continue
            if query:
                text_block = f"{ref.node_path} {ref.raw_path} {ref.parm_name}".lower()
                if query not in text_block:
                    continue
            filtered.append(ref)

        self.links_table.setRowCount(len(filtered))
        mappable_count = 0
        dot_ok = _make_dot_icon(theme.status_success)
        dot_err = _make_dot_icon(theme.status_error)

        for row, ref in enumerate(filtered):
            # Node path
            n_item = QtWidgets.QTableWidgetItem(ref.node_path)
            n_item.setData(Qt.UserRole, ref)
            self.links_table.setItem(row, 0, n_item)

            # Node Type
            self.links_table.setItem(row, 1, QtWidgets.QTableWidgetItem(ref.node_type))

            # Parm
            self.links_table.setItem(row, 2, QtWidgets.QTableWidgetItem(ref.parm_name))

            # Raw Path
            raw_item = QtWidgets.QTableWidgetItem(ref.raw_path)
            if ref.is_absolute:
                raw_item.setForeground(QtGui.QBrush(theme_qcolor(theme.status_warning)))
            self.links_table.setItem(row, 3, raw_item)

            # Status
            if ref.exists:
                st = QtWidgets.QTableWidgetItem(dot_ok, 'Exists')
                st.setForeground(QtGui.QBrush(theme_qcolor(theme.status_success)))
            else:
                st = QtWidgets.QTableWidgetItem(dot_err, 'Missing')
                st.setForeground(QtGui.QBrush(theme_qcolor(theme.status_error)))
            self.links_table.setItem(row, 4, st)

            # Suggested Replacement
            sug_text = ref.suggested_replacement or ''
            sug_item = QtWidgets.QTableWidgetItem(sug_text)
            if sug_text:
                mappable_count += 1
                sug_item.setForeground(QtGui.QBrush(theme_qcolor(theme.accent_border)))
            self.links_table.setItem(row, 5, sug_item)

            # Context
            self.links_table.setItem(row, 6, QtWidgets.QTableWidgetItem(ref.context))

        total_abs = sum(1 for r in self._all_file_refs if r.is_absolute)
        self.lbl_stats.setText(f'{len(self._all_file_refs)} refs · {total_abs} absolute · {mappable_count} mappable')
        if mappable_count > 0:
            self.btn_fix.setText(f'Fix {mappable_count} Paths')
            self.btn_fix.setEnabled(True)
        else:
            self.btn_fix.setText('Fix Paths')
            self.btn_fix.setEnabled(False)

    def _on_table_selection_changed(self):
        rows = self.links_table.selectionModel().selectedRows()
        if rows:
            sel_fixable = 0
            for r in rows:
                item = self.links_table.item(r.row(), 0)
                if item:
                    ref: SceneFileReference = item.data(Qt.UserRole)
                    if ref and ref.is_absolute and ref.suggested_var:
                        sel_fixable += 1
            if sel_fixable > 0:
                self.btn_fix.setText(f'Fix {sel_fixable} Selected')
                self.btn_fix.setEnabled(True)
            else:
                self.btn_fix.setText('Fix Selected')
                self.btn_fix.setEnabled(False)
        else:
            mappable_count = sum(1 for r in self._all_file_refs if r.is_absolute and r.suggested_var)
            if mappable_count > 0:
                self.btn_fix.setText(f'Fix {mappable_count} Paths')
                self.btn_fix.setEnabled(True)
            else:
                self.btn_fix.setText('Fix Paths')
                self.btn_fix.setEnabled(False)

    def _on_jump_to_node(self):
        row = self.links_table.currentRow()
        if row < 0 or hou is None:
            return
        item = self.links_table.item(row, 0)
        if not item:
            return
        ref: SceneFileReference = item.data(Qt.UserRole)
        if not ref:
            return

        try:
            node = hou.node(ref.node_path)
            if node is not None:
                node.setCurrent(True, clear_all_selected=True)
                for pane in hou.ui.currentPaneTabs():
                    if pane.type() == hou.paneTabType.NetworkEditor:
                        pane.frameSelection()
                        break
        except Exception:
            pass

    def _on_fix_paths(self):
        """Replace absolute paths with configured project variables."""
        selected_rows = self.links_table.selectionModel().selectedRows()
        if selected_rows:
            candidate_refs = []
            for r in selected_rows:
                item = self.links_table.item(r.row(), 0)
                if item:
                    ref: SceneFileReference = item.data(Qt.UserRole)
                    if ref:
                        candidate_refs.append(ref)
            is_selection = True
        else:
            candidate_refs = self._all_file_refs
            is_selection = False

        if not candidate_refs:
            QtWidgets.QMessageBox.information(
                self, 'Scan First', 'Please click "Scan Scene" first to find file references in this scene.'
            )
            return

        vars_map = {v.name: (v.expanded or v.value) for v in project_vars.get_project_variables()}
        targets_by_prefix: dict[tuple[str, str], list] = {}
        for ref in candidate_refs:
            if ref.is_absolute and ref.suggested_var:
                pfx = vars_map.get(ref.suggested_var)
                if pfx:
                    key = (pfx, f"${ref.suggested_var}")
                    targets_by_prefix.setdefault(key, []).append((ref.node_path, ref.parm_name, ref.raw_path))

        if not targets_by_prefix:
            if is_selection:
                QtWidgets.QMessageBox.warning(
                    self, 'No Matching Variables',
                    'None of the selected absolute paths match any configured project variables.\n\n'
                    'Configure matching project variables in the Variables tab first.'
                )
            else:
                QtWidgets.QMessageBox.information(
                    self, 'No Matches Found',
                    'No absolute paths match any configured project variables.\n\n'
                    'Add matching variables in the Variables tab first.'
                )
            return

        total_nodes = sum(len(items) for items in targets_by_prefix.values())
        var_names = ", ".join(sorted({f"${k[1].lstrip('$')}" for k in targets_by_prefix.keys()}))

        scope_str = f"{total_nodes} selected parameter(s)" if is_selection else f"{total_nodes} parameter(s) across the scene"
        reply = QtWidgets.QMessageBox.question(
            self, 'Fix Absolute Paths',
            f'Convert {scope_str} to use project variable(s):\n{var_names}?\n\n'
            'This replaces machine-specific paths with portable variable expressions in one undo step.',
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No
        )
        if reply != QtWidgets.QMessageBox.Yes:
            return

        total_success = 0
        all_errors = []
        for (old_pfx, new_pfx), items in targets_by_prefix.items():
            s_count, errs = project_vars.batch_replace_prefixes(items, old_pfx, new_pfx)
            total_success += s_count
            all_errors.extend(errs)

        if all_errors:
            QtWidgets.QMessageBox.warning(
                self, 'Finished with Warnings',
                f'Successfully updated {total_success} parameter(s).\n\nErrors encountered:\n' + '\n'.join(all_errors[:10])
            )
        else:
            QtWidgets.QMessageBox.information(
                self, 'Paths Fixed',
                f'Successfully converted {total_success} absolute path(s) to relative variables ({var_names})!'
            )

        self.scan_scene_references()


class ProjectVarsDialog(QtWidgets.QDialog):
    """Floating Dialog Wrapper for ProjectVarsWidget."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('SoulThemedDialog')
        self.setWindowTitle('SoulAssetLib — Project Variables & File Link Manager')
        self.resize(1120, 700)
        self.setAttribute(Qt.WA_DeleteOnClose, True)
        try:
            from soul_asset_browser.theme import theme as _ab_theme, active_theme_qss
            chrome = _ab_theme.panel_chrome_qss() + (active_theme_qss() or '')
            if chrome:
                self.setStyleSheet(chrome)
        except Exception:
            pass

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.widget = ProjectVarsWidget(self, mode='both')
        layout.addWidget(self.widget)

        # Bottom close button
        bottom_row = QtWidgets.QHBoxLayout()
        bottom_row.setContentsMargins(14, 0, 14, 12)
        bottom_row.addStretch()
        self.btn_close = QtWidgets.QPushButton('Close')
        self.btn_close.setStyleSheet(theme.secondary_btn_style())
        self.btn_close.setFixedWidth(100)
        self.btn_close.clicked.connect(self.close)
        bottom_row.addWidget(self.btn_close)
        layout.addLayout(bottom_row)

    @property
    def tabs(self):
        return self.widget.tabs

    def __getattr__(self, name):
        if 'widget' in self.__dict__:
            return getattr(self.widget, name)
        raise AttributeError(f"'{type(self).__name__}' object has no attribute '{name}'")

    def __setattr__(self, name, value):
        if name != 'widget' and 'widget' in self.__dict__ and hasattr(self.widget, name):
            setattr(self.widget, name, value)
        else:
            super().__setattr__(name, value)


_DIALOG_INSTANCE: Optional[ProjectVarsDialog] = None


def show(tab_index: int = 0) -> QtWidgets.QWidget:
    """Launch or focus the Project Variables & File Link Manager.
    If SoulAssetBrowser panel is open, focuses its Project Variables tab directly.
    Otherwise opens the floating ProjectVarsDialog."""
    global _DIALOG_INSTANCE

    # If SoulAssetBrowser panel is open in Houdini, focus the matching top-level tab
    if hou is not None:
        try:
            panel = getattr(hou.session, 'soul_asset_browser_panel', None)
            host = getattr(panel, '_content', None) or panel
            if host is not None and hasattr(host, '_tabs'):
                target_kw = 'File Linker' if tab_index == 1 else 'Variable'
                for i in range(host._tabs.count()):
                    if target_kw in host._tabs.tabText(i):
                        host._tabs.setCurrentIndex(i)
                        if tab_index == 1 and hasattr(host, '_file_linker_widget'):
                            return host._file_linker_widget
                        if hasattr(host, '_project_vars_widget'):
                            if host._project_vars_widget.tabs is not None:
                                host._project_vars_widget.tabs.setCurrentIndex(tab_index)
                            host._project_vars_widget.refresh_variables()
                            return host._project_vars_widget
        except Exception:
            pass

    parent = hou.qt.mainWindow() if hou is not None else None
    if _DIALOG_INSTANCE is not None:
        try:
            _DIALOG_INSTANCE.tabs.setCurrentIndex(tab_index)
            _DIALOG_INSTANCE.widget.refresh_variables()
            _DIALOG_INSTANCE.show()
            _DIALOG_INSTANCE.raise_()
            _DIALOG_INSTANCE.activateWindow()
            return _DIALOG_INSTANCE
        except Exception:
            _DIALOG_INSTANCE = None

    dlg = ProjectVarsDialog(parent=parent)
    dlg.tabs.setCurrentIndex(tab_index)
    dlg.show()
    dlg.raise_()
    dlg.activateWindow()
    _DIALOG_INSTANCE = dlg
    return dlg

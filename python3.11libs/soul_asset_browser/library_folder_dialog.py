"""Interactive dialog to select or create a folder within configured asset libraries.

Restricts browsing to user-registered asset libraries (not the raw filesystem)
and returns variable-formatted paths (e.g. $SAL/Materials) to ensure portable,
relative paths across workstations.
"""

from __future__ import annotations

import os
from typing import Dict, List, Optional, Tuple

try:
    from PySide6 import QtCore, QtGui, QtWidgets
    from PySide6.QtCore import Qt, Signal
    from PySide6.QtWidgets import (
        QDialog,
        QVBoxLayout,
        QHBoxLayout,
        QLabel,
        QPushButton,
        QTreeWidget,
        QTreeWidgetItem,
        QInputDialog,
        QMessageBox,
        QFrame,
    )
    _PYSIDE6 = True
except ImportError:
    from PySide2 import QtCore, QtGui, QtWidgets
    from PySide2.QtCore import Qt, Signal
    from PySide2.QtWidgets import (
        QDialog,
        QVBoxLayout,
        QHBoxLayout,
        QLabel,
        QPushButton,
        QTreeWidget,
        QTreeWidgetItem,
        QInputDialog,
        QMessageBox,
        QFrame,
    )
    _PYSIDE6 = False

from soul_ui_theme import theme_qcolor
from . import library_paths
from .theme import theme, active_theme_qss, _derive_native_tokens
from soul_path_utils import to_env_relative, path_under


def _get_houdini_icon(name: str) -> Optional[QtGui.QIcon]:
    try:
        import hou
        if hasattr(hou, 'qt') and hasattr(hou.qt, 'createIcon'):
            return hou.qt.createIcon(name)
    except Exception:
        pass
    return None


def _load_default_user_libs() -> List[dict]:
    libs = []
    # 1. Check user_libraries.json
    try:
        from .main_panel import _USER_LIBS_FILE
        p = _USER_LIBS_FILE
    except Exception:
        p = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            'user_libraries.json'
        )
    if os.path.isfile(p):
        try:
            import json
            with open(p, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, dict):
                libs = list(data.get('libraries', []))
        except Exception:
            pass

    # 2. Check machine_config for library bindings
    try:
        from . import machine_config
        cfg = machine_config.load()
        bindings = cfg.get('library_variable_roots', {})
        existing_vars = {l.get('variable') for l in libs if isinstance(l, dict) and l.get('variable')}
        for v_name, v_path in bindings.items():
            if v_name not in existing_vars and v_path:
                libs.append({'name': v_name, 'path': v_path, 'variable': v_name})
    except Exception:
        pass

    return libs


def relativize_path_to_library_var(path: str, user_libs: Optional[List[dict]] = None) -> str:
    """Convert an absolute or relative path to a variable-relative path (e.g. $SAL/Materials)."""
    if not path:
        return ''
    raw = path.strip()
    norm_target = os.path.normpath(raw).replace('\\', '/')
    c_target = os.path.normcase(os.path.normpath(raw)).replace('\\', '/')

    if user_libs is None:
        user_libs = _load_default_user_libs()

    # 1. Match against configured user libraries (longest root first)
    valid_libs = []
    for lib in (user_libs or []):
        if isinstance(lib, dict):
            r = library_paths.root(lib)
            if not r:
                p = lib.get('path', '')
                if os.path.isabs(p):
                    r = p
                elif p:
                    try:
                        from .libraries.base import _expand_path
                        expanded = _expand_path(p)
                        if expanded and os.path.isabs(expanded):
                            r = expanded
                    except Exception:
                        pass
            if r:
                valid_libs.append((lib, r))
    valid_libs.sort(key=lambda item: len(item[1]), reverse=True)

    for lib, lib_root in valid_libs:
        norm_root = os.path.normpath(lib_root).replace('\\', '/')
        c_root = os.path.normcase(os.path.normpath(lib_root)).replace('\\', '/')
        c_root_sep = c_root if c_root.endswith('/') else c_root + '/'

        if c_target == c_root or c_target.startswith(c_root_sep):
            var_name = lib.get('variable') or ''
            raw_path = lib.get('path', '').strip()
            base_prefix = f'${var_name}' if var_name else (raw_path if raw_path.startswith('$') else None)

            try:
                rel = os.path.relpath(os.path.normpath(raw), os.path.normpath(lib_root)).replace('\\', '/').strip('/')
            except ValueError:
                rel = ''

            if not rel or rel == '.':
                return (base_prefix or norm_root).replace('\\', '/')
            if base_prefix:
                return f"{base_prefix}/{rel}".replace('\\', '/')
            return f"{norm_root}/{rel}".replace('\\', '/')

    # 2. Check machine_config library_variable_roots directly
    try:
        from . import machine_config
        cfg = machine_config.load()
        bindings = cfg.get('library_variable_roots', {})
        sorted_bindings = sorted(bindings.items(), key=lambda it: len(it[1]), reverse=True)
        for v_name, v_root in sorted_bindings:
            if not v_root:
                continue
            norm_v = os.path.normpath(v_root).replace('\\', '/')
            c_v = os.path.normcase(norm_v)
            c_v_sep = c_v if c_v.endswith('/') else c_v + '/'
            if c_target == c_v or c_target.startswith(c_v_sep):
                try:
                    rel = os.path.relpath(os.path.normpath(raw), os.path.normpath(v_root)).replace('\\', '/').strip('/')
                except ValueError:
                    rel = ''
                if not rel or rel == '.':
                    return f'${v_name}'
                return f'${v_name}/{rel}'.replace('\\', '/')
    except Exception:
        pass

    # 3. Check general environment variable roots ($JOB, $HIP, $ASSETS, $SOULASSETLIB_ASSETS, etc.)
    env_rel = to_env_relative(norm_target)
    if env_rel:
        return env_rel.replace('\\', '/')

    return norm_target


def expand_library_var_path(path: str, user_libs: Optional[List[dict]] = None) -> str:
    """Expand a variable-relative path (e.g. $SAL/Materials) into an absolute disk path."""
    if not path:
        return ''
    raw = path.strip()
    if user_libs is None:
        user_libs = _load_default_user_libs()

    # Check against user configured library variables first
    if raw.startswith('$'):
        parts = raw.split('/', 1)
        var_token = parts[0].lstrip('$')
        sub = parts[1] if len(parts) > 1 else ''
        for lib in user_libs:
            if not isinstance(lib, dict):
                continue
            if lib.get('variable', '') == var_token or lib.get('path', '').lstrip('$') == var_token:
                root_path = library_paths.root(lib)
                if root_path:
                    full = os.path.join(root_path, sub) if sub else root_path
                    return os.path.normpath(full).replace('\\', '/')

    # Try hou.text.expandString if available
    try:
        import hou
        if hasattr(hou, 'text') and hasattr(hou.text, 'expandString'):
            expanded = hou.text.expandString(raw).strip()
            if expanded and '$' not in expanded:
                return os.path.normpath(expanded).replace('\\', '/')
    except Exception:
        pass

    # Fall back to os.path.expandvars
    expanded = os.path.expandvars(raw)
    return os.path.normpath(expanded).replace('\\', '/')


class LibraryFolderPickerDialog(QDialog):
    """Modal dialog allowing users to pick or create a folder inside their configured asset libraries."""

    _PATH_ROLE = Qt.ItemDataRole.UserRole if _PYSIDE6 else Qt.UserRole
    _VAR_PATH_ROLE = (Qt.ItemDataRole.UserRole + 1) if _PYSIDE6 else (Qt.UserRole + 1)
    _LIB_ENTRY_ROLE = (Qt.ItemDataRole.UserRole + 2) if _PYSIDE6 else (Qt.UserRole + 2)

    def __init__(
        self,
        user_libs: List[dict],
        current_path: str = '',
        parent: Optional[QtWidgets.QWidget] = None,
        title: str = 'Select Library Folder',
        prompt: str = 'Choose an existing folder or create a new folder within your asset libraries:',
    ):
        super().__init__(parent)
        _derive_native_tokens(theme)
        self.setObjectName('SoulThemedDialog')
        self.setWindowTitle(f'{title} [Soul]')
        self.setMinimumSize(500, 440)
        self.resize(540, 500)
        chrome = theme.panel_chrome_qss() + (active_theme_qss() or '')
        if chrome:
            self.setStyleSheet(chrome)

        self._user_libs = list(user_libs) if user_libs else []
        self._initial_path = current_path.strip()
        self._selected_var_path = ''
        self._selected_abs_path = ''

        self._folder_icon = _get_houdini_icon('BUTTONS_folder') or _get_houdini_icon('COMMON_folder')
        if not self._folder_icon or self._folder_icon.isNull():
            style = self.style()
            sp = QtWidgets.QStyle.StandardPixmap.SP_DirIcon if _PYSIDE6 else QtWidgets.QStyle.SP_DirIcon
            self._folder_icon = style.standardIcon(sp)

        self._build_ui(prompt)
        self._populate_tree()
        self._preselect(self._initial_path)

    def _build_ui(self, prompt: str):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.gap_xl, theme.gap_xl, theme.gap_xl, theme.gap_xl)
        layout.setSpacing(theme.gap_md)

        # Header description
        lbl_prompt = QLabel(prompt)
        lbl_prompt.setWordWrap(True)
        f = self.font()
        f.setBold(True)
        lbl_prompt.setFont(f)
        lbl_prompt.setStyleSheet(f'color: {theme.text_primary};')
        layout.addWidget(lbl_prompt)

        # Library Folder Tree
        self._tree = QTreeWidget(self)
        self._tree.setHeaderHidden(True)
        self._tree.setAlternatingRowColors(False)
        self._tree.setIndentation(theme.nav_indent)
        self._tree.setContextMenuPolicy(Qt.CustomContextMenu if _PYSIDE6 else Qt.CustomContextMenu)
        self._tree.customContextMenuRequested.connect(self._on_tree_context_menu)
        self._tree.setStyleSheet(f"""
            QTreeWidget {{
                background-color: {theme.surface_canvas};
                color: {theme.text_primary};
                border: 1px solid {theme.border_subtle};
                border-radius: {theme.radius_lg};
                padding: 6px;
                outline: none;
            }}
            QTreeWidget::item {{
                min-height: 26px;
                padding: 4px 8px;
                margin: 1px 0px;
                border-radius: {theme.radius_sm};
                border: 1px solid transparent;
                color: {theme.text_primary};
            }}
            QTreeWidget::item:hover:!selected {{
                background: {theme.surface_elevated};
                color: {theme.text_primary};
            }}
            QTreeWidget::item:selected, QTreeWidget::item:selected:hover {{
                background: {theme.accent_soft};
                border: 1px solid {theme.accent_border_soft};
                color: {theme.text_on_accent_soft};
                font-weight: 600;
            }}
        """)
        self._tree.itemSelectionChanged.connect(self._on_tree_selection_changed)
        self._tree.itemDoubleClicked.connect(self._on_tree_double_clicked)
        layout.addWidget(self._tree, 1)

        # Action bar above path preview
        act_row = QHBoxLayout()
        act_row.setSpacing(theme.gap_sm)

        self._btn_new_folder = QPushButton('+ New Folder...')
        self._btn_new_folder.setStyleSheet(theme.secondary_btn_style())
        self._btn_new_folder.clicked.connect(self._on_new_folder)
        act_row.addWidget(self._btn_new_folder)
        act_row.addStretch()

        layout.addLayout(act_row)

        # Compact preview card for selected path and resolved variable
        preview_card = QFrame(self)
        preview_card.setObjectName('pathPreviewCard')
        preview_card.setStyleSheet(f"""
            QFrame#pathPreviewCard {{
                background-color: {theme.surface_panel};
                border: 1px solid {theme.border_subtle};
                border-radius: {theme.radius_lg};
            }}
        """)
        preview_layout = QVBoxLayout(preview_card)
        preview_layout.setContentsMargins(12, 8, 12, 8)
        preview_layout.setSpacing(4)

        # Row 1: Selected / Configured Path
        row_var = QHBoxLayout()
        row_var.setSpacing(8)
        lbl_var = QLabel('Configured Path:')
        lbl_var.setFixedWidth(105)
        lbl_var.setStyleSheet(f'color: {theme.text_secondary}; font-size: 11px; font-weight: 500;')
        self._lbl_var_path = QLabel('None selected')
        self._lbl_var_path.setStyleSheet(f'color: {theme.text_primary}; font-size: 11px; font-family: Consolas, "Segoe UI", sans-serif;')
        self._lbl_var_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse if _PYSIDE6 else Qt.TextSelectableByMouse)
        row_var.addWidget(lbl_var)
        row_var.addWidget(self._lbl_var_path, 1)
        preview_layout.addLayout(row_var)

        # Row 2: Resolved Disk Path
        row_abs = QHBoxLayout()
        row_abs.setSpacing(8)
        lbl_abs = QLabel('Resolved Disk:')
        lbl_abs.setFixedWidth(105)
        lbl_abs.setStyleSheet(f'color: {theme.text_muted}; font-size: 11px;')
        self._lbl_abs_path = QLabel('-')
        self._lbl_abs_path.setStyleSheet(f'color: {theme.text_muted}; font-size: 11px; font-family: Consolas, "Segoe UI", sans-serif;')
        self._lbl_abs_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse if _PYSIDE6 else Qt.TextSelectableByMouse)
        row_abs.addWidget(lbl_abs)
        row_abs.addWidget(self._lbl_abs_path, 1)
        preview_layout.addLayout(row_abs)

        layout.addWidget(preview_card)

        # Dialog Buttons
        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(theme.gap_md)
        btn_layout.addStretch()

        self._btn_cancel = QPushButton('Cancel')
        self._btn_cancel.setStyleSheet(theme.secondary_btn_style())
        self._btn_cancel.clicked.connect(self.reject)

        self._btn_select = QPushButton('Select Folder')
        self._btn_select.setStyleSheet(theme.primary_btn_style())
        self._btn_select.clicked.connect(self.accept)
        self._btn_select.setEnabled(False)

        btn_layout.addWidget(self._btn_cancel)
        btn_layout.addWidget(self._btn_select)
        layout.addLayout(btn_layout)

    def _on_tree_context_menu(self, pos):
        item = self._tree.itemAt(pos)
        if not item or not item.data(0, self._PATH_ROLE):
            return
        menu = QtWidgets.QMenu(self)
        menu.setStyleSheet(theme.popup_menu_style())
        act_new = menu.addAction('+ New Folder...')
        act_new.triggered.connect(self._on_new_folder)
        menu.exec_(self._tree.viewport().mapToGlobal(pos))

    def _populate_tree(self):
        self._tree.clear()
        if not self._user_libs:
            empty_item = QTreeWidgetItem(self._tree, ['No asset libraries configured.'])
            empty_item.setFlags(Qt.ItemFlag.NoItemFlags if _PYSIDE6 else Qt.NoItemFlags)
            self._btn_new_folder.setEnabled(False)
            return

        for lib in self._user_libs:
            if not isinstance(lib, dict) or lib.get('read_only', False):
                continue
            lib_name = lib.get('name', 'Library')
            lib_root = library_paths.root(lib)
            if not lib_root or not os.path.isdir(lib_root):
                continue

            var_name = lib.get('variable') or ''
            header_text = f"{lib_name} (${var_name})" if var_name else lib_name
            root_item = QTreeWidgetItem(self._tree, [header_text])
            if self._folder_icon:
                root_item.setIcon(0, self._folder_icon)
            norm_root = os.path.normpath(lib_root).replace('\\', '/')
            root_item.setData(0, self._PATH_ROLE, norm_root)
            var_path = f"${var_name}" if var_name else (lib.get('path') if lib.get('path', '').startswith('$') else norm_root)
            root_item.setData(0, self._VAR_PATH_ROLE, var_path)
            root_item.setData(0, self._LIB_ENTRY_ROLE, lib)

            self._build_subfolders(root_item, norm_root, lib)
            root_item.setExpanded(True)

    def _build_subfolders(self, parent_item: QTreeWidgetItem, dir_path: str, lib_entry: dict):
        try:
            entries = sorted(os.listdir(dir_path))
        except OSError:
            return

        for name in entries:
            # Skip hidden, cache, and system folders
            if name.startswith('.') or name.startswith('__') or name.lower() in ('thumbs', 'cache', '.usd_bake'):
                continue
            full_path = os.path.join(dir_path, name)
            if not os.path.isdir(full_path):
                continue

            norm_full = os.path.normpath(full_path).replace('\\', '/')
            child_item = QTreeWidgetItem(parent_item, [name])
            if self._folder_icon:
                child_item.setIcon(0, self._folder_icon)

            child_item.setData(0, self._PATH_ROLE, norm_full)
            child_var = relativize_path_to_library_var(norm_full, [lib_entry])
            child_item.setData(0, self._VAR_PATH_ROLE, child_var)
            child_item.setData(0, self._LIB_ENTRY_ROLE, lib_entry)

            self._build_subfolders(child_item, norm_full, lib_entry)

    def _preselect(self, target_path: str):
        if not target_path:
            # Default to first library root if available
            if self._tree.topLevelItemCount() > 0:
                first = self._tree.topLevelItem(0)
                if first.data(0, self._PATH_ROLE):
                    self._tree.setCurrentItem(first)
            return

        resolved_target = expand_library_var_path(target_path, self._user_libs).lower()
        matched_item = None

        def search_item(item: QTreeWidgetItem) -> bool:
            nonlocal matched_item
            p = (item.data(0, self._PATH_ROLE) or '').lower()
            vp = (item.data(0, self._VAR_PATH_ROLE) or '').lower()
            if p == resolved_target or vp == target_path.lower():
                matched_item = item
                return True
            for i in range(item.childCount()):
                if search_item(item.child(i)):
                    return True
            return False

        for idx in range(self._tree.topLevelItemCount()):
            if search_item(self._tree.topLevelItem(idx)):
                break

        if matched_item:
            self._tree.setCurrentItem(matched_item)
            self._tree.scrollToItem(matched_item)
            matched_item.setExpanded(True)
        elif self._tree.topLevelItemCount() > 0:
            first = self._tree.topLevelItem(0)
            if first.data(0, self._PATH_ROLE):
                self._tree.setCurrentItem(first)

    def _on_tree_selection_changed(self):
        items = self._tree.selectedItems()
        if not items:
            self._selected_abs_path = ''
            self._selected_var_path = ''
            self._lbl_var_path.setText('None selected')
            self._lbl_abs_path.setText('-')
            self._btn_select.setEnabled(False)
            self._btn_new_folder.setEnabled(False)
            return

        item = items[0]
        abs_path = item.data(0, self._PATH_ROLE) or ''
        var_path = item.data(0, self._VAR_PATH_ROLE) or ''
        if not abs_path:
            self._btn_select.setEnabled(False)
            self._btn_new_folder.setEnabled(False)
            return

        self._selected_abs_path = abs_path
        self._selected_var_path = var_path
        self._lbl_var_path.setText(var_path)
        self._lbl_abs_path.setText(abs_path)
        self._btn_select.setEnabled(True)
        self._btn_new_folder.setEnabled(True)

    def _on_tree_double_clicked(self, item: QTreeWidgetItem, column: int):
        if item and item.data(0, self._PATH_ROLE):
            self.accept()

    def _on_new_folder(self):
        items = self._tree.selectedItems()
        if not items:
            return
        parent_item = items[0]
        parent_abs = parent_item.data(0, self._PATH_ROLE)
        lib_entry = parent_item.data(0, self._LIB_ENTRY_ROLE)
        if not parent_abs or not os.path.isdir(parent_abs):
            return

        from .ui_helpers import prompt_text
        name, ok = prompt_text(
            self, 'Create New Folder', 'Folder name:',
            text='Materials'
        )
        if not ok or not name:
            return
        name = name.strip()
        if not name or any(c in name for c in '\\/:*?"<>|') or name in ('.', '..'):
            QMessageBox.warning(self, 'Invalid Name', 'Please enter a valid folder name without special characters.')
            return

        new_abs = os.path.join(parent_abs, name).replace('\\', '/')
        if os.path.exists(new_abs):
            QMessageBox.warning(self, 'Folder Exists', f'A folder named "{name}" already exists.')
            return

        try:
            os.makedirs(new_abs, exist_ok=True)
        except OSError as e:
            QMessageBox.critical(self, 'Error', f'Could not create folder:\n{e}')
            return

        # Add to tree
        child_item = QTreeWidgetItem(parent_item, [name])
        if self._folder_icon:
            child_item.setIcon(0, self._folder_icon)
        child_item.setData(0, self._PATH_ROLE, new_abs)
        child_var = relativize_path_to_library_var(new_abs, [lib_entry] if lib_entry else self._user_libs)
        child_item.setData(0, self._VAR_PATH_ROLE, child_var)
        child_item.setData(0, self._LIB_ENTRY_ROLE, lib_entry)

        parent_item.setExpanded(True)
        self._tree.setCurrentItem(child_item)
        self._tree.scrollToItem(child_item)

    def selected_variable_path(self) -> str:
        """Return the selected path formatted with library or environment variables."""
        return self._selected_var_path

    def selected_absolute_path(self) -> str:
        """Return the resolved disk path of the selected folder."""
        return self._selected_abs_path


def pick_library_folder(
    parent: Optional[QtWidgets.QWidget],
    user_libs: List[dict],
    current_path: str = '',
    title: str = 'Select Library Folder',
    prompt: str = 'Choose an existing folder or create a new folder within your asset libraries:',
) -> Optional[str]:
    """Open the LibraryFolderPickerDialog and return the chosen variable path, or None if cancelled."""
    dialog = LibraryFolderPickerDialog(
        user_libs=user_libs,
        current_path=current_path,
        parent=parent,
        title=title,
        prompt=prompt,
    )
    if dialog.exec_() == QDialog.DialogCode.Accepted if _PYSIDE6 else QDialog.Accepted:
        return dialog.selected_variable_path()
    return None

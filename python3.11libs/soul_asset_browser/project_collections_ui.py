"""Small project-collection toolbar inheriting the browser's current Qt theme."""
import os

try:
    from PySide6.QtWidgets import QWidget, QHBoxLayout, QLabel, QComboBox, QPushButton, QMenu, QInputDialog, QMessageBox
except ImportError:
    from PySide2.QtWidgets import QWidget, QHBoxLayout, QLabel, QComboBox, QPushButton, QMenu, QInputDialog, QMessageBox

from .project_collections import CollectionStore, asset_key


class ProjectCollectionsMixin:
    def _build_project_collections(self, package_root):
        self._project_store = CollectionStore(os.path.join(package_root, 'project_collections.json'))
        self._project_id = None
        self._project_last_error = None
        bar = QWidget(self)
        row = QHBoxLayout(bar)
        row.setContentsMargins(0, 4, 0, 4)
        row.setSpacing(8)
        row.addWidget(QLabel('Project collection'))
        self._project_combo = QComboBox()
        self._project_combo.setMinimumWidth(160)
        self._project_combo.setMaximumWidth(300)
        self._project_combo.setToolTip('Virtual collections across all indexed libraries. Asset files stay where they are.')
        row.addWidget(self._project_combo, 1)
        self._project_combo.currentIndexChanged.connect(self._project_changed)
        add = QPushButton('Add selected')
        add.setToolTip('Add selected assets to a collection without copying files.')
        if hasattr(self, '_houdini_icon'):
            _add_ico = self._houdini_icon('BUTTONS_add')
            if _add_ico and not _add_ico.isNull():
                add.setIcon(_add_ico)
        add.clicked.connect(self._project_add)
        row.addWidget(add)

        manage = QPushButton('Manage')
        manage.setToolTip('Collection management actions')
        if hasattr(self, '_houdini_icon'):
            _m_ico = self._houdini_icon('BUTTONS_gear')
            if _m_ico and not _m_ico.isNull():
                manage.setIcon(_m_ico)

        menu = QMenu(manage)
        def _add_m_action(text, slot, icon_name=None):
            act = menu.addAction(text, slot)
            if icon_name and hasattr(self, '_houdini_icon'):
                ico = self._houdini_icon(icon_name)
                if ico and not ico.isNull():
                    act.setIcon(ico)
            return act

        _add_m_action('New empty collection...', lambda: self._project_create(False), 'BUTTONS_add')
        _add_m_action('New from selected assets...', lambda: self._project_create(True), 'BUTTONS_folder')
        menu.addSeparator()
        _add_m_action('Remove selected from collection', self._project_remove, 'BUTTONS_delete')
        _add_m_action('Rename collection...', self._project_rename, 'BUTTONS_edit')
        _add_m_action('Delete collection...', self._project_delete, 'BUTTONS_delete')
        menu.addSeparator()
        _add_m_action('Refresh collections', self._project_refresh_view, 'BUTTONS_reload')
        manage.setMenu(menu)
        row.addWidget(manage)
        self._project_status = QLabel('')
        self._project_status.setToolTip('Indexed members / saved members. Unavailable members are retained.')
        row.addWidget(self._project_status)
        row.addStretch()
        # Report invalid sidecars in the bar without interrupting browser startup.
        try:
            self._project_refresh()
        except (OSError, ValueError) as exc:
            self._project_status.setText('Collections unavailable')
            self._project_status.setToolTip(str(exc))
        return bar

    def _project_guard(self, operation):
        try:
            operation()
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, 'SoulAssetLib — Project collections', str(exc))

    def _project_refresh(self, selected=None):
        items = self._project_store.list()
        selected = self._project_id if selected is None else selected
        combo = self._project_combo
        combo.blockSignals(True)
        try:
            combo.clear()
            combo.addItem('All — normal browsing', None)
            for item in items:
                combo.addItem('{} ({})'.format(item['name'], len(item['members'])), item['id'])
            index = combo.findData(selected)
            combo.setCurrentIndex(max(0, index))
            self._project_id = combo.currentData()
        finally:
            combo.blockSignals(False)

    def _project_changed(self, *args):
        self._project_id = self._project_combo.currentData()
        self._project_status.setText('')
        self._apply_filter()

    def _project_refresh_view(self):
        def operation():
            self._project_refresh()
            self._apply_filter()
        self._project_guard(operation)

    def _project_selected_keys(self):
        return [asset_key(e) for e in self._grid.selected_entries() if e.asset_type != 'folder']

    def _project_create(self, from_selection=False):
        keys = self._project_selected_keys() if from_selection else []
        if from_selection and not keys:
            QMessageBox.information(self, 'Project collection', 'Select one or more assets first.')
            return
        name, ok = QInputDialog.getText(self, 'New project collection', 'Name (for example, NES — Scene 3):')
        if ok:
            def operation():
                identifier = self._project_store.create(name, keys)
                self._project_refresh(identifier)
                self._apply_filter()
            self._project_guard(operation)

    def _project_add(self):
        keys = self._project_selected_keys()
        if not keys:
            QMessageBox.information(self, 'Project collection', 'Select one or more assets first.')
            return
        def operation():
            items = self._project_store.list()
            if not items:
                self._project_create(True)
                return
            names = [item['name'] for item in items]
            current = next((i for i, item in enumerate(items) if item['id'] == self._project_id), 0)
            choice, ok = QInputDialog.getItem(self, 'Add selected assets', 'Collection:', names, current, False)
            if ok:
                self._project_store.update_members(items[names.index(choice)]['id'], keys)
                self._project_refresh()
                self._apply_filter()
        self._project_guard(operation)

    def _project_require_current(self):
        if not self._project_id:
            QMessageBox.information(self, 'Project collection', 'Choose a project collection first.')
            return False
        return True

    def _project_remove(self):
        if not self._project_require_current():
            return
        def operation():
            self._project_store.update_members(self._project_id, self._project_selected_keys(), remove=True)
            self._project_refresh()
            self._apply_filter()
        self._project_guard(operation)

    def _project_rename(self):
        if not self._project_require_current():
            return
        def operation():
            item = self._project_store._find(self._project_store.list(), self._project_id)
            name, ok = QInputDialog.getText(self, 'Rename project collection', 'Name:', text=item['name'])
            if ok:
                self._project_store.rename(self._project_id, name)
                self._project_refresh()
        self._project_guard(operation)

    def _project_delete(self):
        if not self._project_require_current():
            return
        reply = QMessageBox.question(self, 'Delete project collection',
            'Delete this collection? Asset files will stay in their original locations.',
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if reply == QMessageBox.Yes:
            def operation():
                self._project_store.delete(self._project_id)
                self._project_id = None
                self._project_refresh()
                self._apply_filter()
            self._project_guard(operation)

    def _project_filter_base(self, entries):
        try:
            item = self._project_store._find(self._project_store.list(), self._project_id)
            wanted = set(item['members'])
            base, found = [], set()
            for entry in entries:
                key = asset_key(entry)
                if entry.asset_type != 'folder' and key in wanted and key not in found:
                    base.append(entry)
                    found.add(key)
            self._project_status.setText('{} / {} indexed'.format(len(found), len(wanted)))
            self._project_status.setToolTip('Unavailable members are retained. Refresh libraries to find them. '
                'Renamed libraries/assets must be re-added. Search and other filters refine this collection.')
            self._project_last_error = None
            return base
        except (OSError, ValueError) as exc:
            # Never fall back to showing every asset when a collection fails.
            self._project_status.setText('Collection unavailable')
            self._project_status.setToolTip(str(exc))
            return []

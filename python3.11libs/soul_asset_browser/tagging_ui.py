"""Integrated bulk tagging, indexed tag filters and dynamic saved searches."""
import os
import sqlite3
try:
    from PySide6 import QtCore, QtWidgets
    _PYSIDE6 = True
except ImportError:
    from PySide2 import QtCore, QtWidgets
    _PYSIDE6 = False
from .project_collections import asset_key
from .tag_index import TagStore, TagIndex, parse_filter


class _TagCheckDropdown(QtWidgets.QPushButton):
    """Modern checkable dropdown for filtering assets by tag without typing in search."""
    tags_changed = QtCore.Signal()

    def __init__(self, parent=None):
        super().__init__('Tags ▾', parent)
        self.setToolTip('Filter assets by tag (combines with search)')
        self._checked_tags = set()
        self._tag_items = []  # list of (tag, count)
        self._menu = QtWidgets.QMenu(self)
        self.setMenu(self._menu)
        self._build_popup()
        self._update_button_label()

    def _build_popup(self):
        self._menu.clear()
        container = QtWidgets.QWidget(self._menu)
        vbox = QtWidgets.QVBoxLayout(container)
        vbox.setContentsMargins(6, 6, 6, 6)
        vbox.setSpacing(5)

        self._search_input = QtWidgets.QLineEdit(container)
        self._search_input.setPlaceholderText('Search tags...')
        self._search_input.textChanged.connect(self._filter_tag_list)
        vbox.addWidget(self._search_input)

        clear_row = QtWidgets.QHBoxLayout()
        self._count_lbl = QtWidgets.QLabel('0 tags', container)
        self._count_lbl.setStyleSheet('color: #888; font-size: 11px;')
        clear_row.addWidget(self._count_lbl)
        clear_row.addStretch()
        clear_btn = QtWidgets.QPushButton('Clear', container)
        clear_btn.setStyleSheet('font-size: 11px; padding: 2px 8px;')
        clear_btn.clicked.connect(self.clear_selection)
        clear_row.addWidget(clear_btn)
        vbox.addLayout(clear_row)

        self._list_widget = QtWidgets.QListWidget(container)
        self._list_widget.setMinimumWidth(200)
        self._list_widget.setMaximumHeight(260)
        self._list_widget.itemChanged.connect(self._on_item_changed)
        vbox.addWidget(self._list_widget)

        action = QtWidgets.QWidgetAction(self._menu)
        action.setDefaultWidget(container)
        self._menu.addAction(action)

    def set_tags(self, tag_counts):
        """tag_counts: iterable of (tag, count)"""
        self._tag_items = list(tag_counts)
        self._repopulate_list()

    def _repopulate_list(self):
        self._list_widget.blockSignals(True)
        self._list_widget.clear()
        q = self._search_input.text().strip().lower()
        visible_count = 0
        user_role = QtCore.Qt.ItemDataRole.UserRole if _PYSIDE6 else QtCore.Qt.UserRole
        checkable_flag = QtCore.Qt.ItemFlag.ItemIsUserCheckable if _PYSIDE6 else QtCore.Qt.ItemIsUserCheckable
        checked_state = QtCore.Qt.CheckState.Checked if _PYSIDE6 else QtCore.Qt.Checked
        unchecked_state = QtCore.Qt.CheckState.Unchecked if _PYSIDE6 else QtCore.Qt.Unchecked

        for tag, count in self._tag_items:
            if q and q not in tag.lower():
                continue
            visible_count += 1
            item = QtWidgets.QListWidgetItem('{} ({})'.format(tag, count))
            item.setData(user_role, tag)
            item.setFlags(item.flags() | checkable_flag)
            is_checked = tag in self._checked_tags
            item.setCheckState(checked_state if is_checked else unchecked_state)
            self._list_widget.addItem(item)
        self._list_widget.blockSignals(False)
        self._count_lbl.setText('{} of {} tags'.format(visible_count, len(self._tag_items)))

    def _filter_tag_list(self, text):
        self._repopulate_list()

    def _on_item_changed(self, item):
        user_role = QtCore.Qt.ItemDataRole.UserRole if _PYSIDE6 else QtCore.Qt.UserRole
        tag = item.data(user_role)
        checked_state = QtCore.Qt.CheckState.Checked if _PYSIDE6 else QtCore.Qt.Checked
        if item.checkState() == checked_state:
            self._checked_tags.add(tag)
        else:
            self._checked_tags.discard(tag)
        self._update_button_label()
        self.tags_changed.emit()

    def _update_button_label(self):
        count = len(self._checked_tags)
        if count == 0:
            self.setText('Tags ▾')
            self.setToolTip('Filter assets by tag (combines with search)')
        elif count == 1:
            tag = next(iter(self._checked_tags))
            self.setText('Tag: {} ▾'.format(tag))
            self.setToolTip('Active tag filter: ' + tag)
        else:
            self.setText('Tags ({}) ▾'.format(count))
            self.setToolTip('Active tag filters: ' + ', '.join(sorted(self._checked_tags)))

    def clear_selection(self):
        if not self._checked_tags:
            return
        self._checked_tags.clear()
        self._update_button_label()
        self._repopulate_list()
        self.tags_changed.emit()

    def checked_tags(self):
        return set(self._checked_tags)

    # Compatibility methods
    def clear(self):
        self._tag_items = []
        self._checked_tags.clear()
        self._update_button_label()
        self._repopulate_list()

    def addItem(self, text, data=None):
        if data:
            self._tag_items.append((data, 0))
            self._repopulate_list()

    def setCurrentIndex(self, idx):
        pass

    def itemData(self, idx):
        return None


class TaggingMixin:
    def _build_tagging(self, package_root):
        self._tag_store = None
        self._tag_index = TagIndex([], {})
        self._checked_filter_tags = set()
        self._tag_mode = None  # deprecated ALL/ANY dropdown removed from UI

        self._tag_input = None
        self._tag_picker = None
        self._tag_views = None
        self._tag_status = None

        self._tag_timer = QtCore.QTimer(self)
        self._tag_timer.setSingleShot(True)
        self._tag_timer.setInterval(180)
        self._tag_timer.timeout.connect(self._apply_filter)

        try:
            self._tag_store = TagStore(os.path.join(package_root, 'asset_tags.sqlite3'))
            self._tags_views_refresh()
        except (ValueError, OSError, sqlite3.Error) as exc:
            pass
        return None

    def _on_checked_tags_changed(self):
        if hasattr(self, '_tag_picker') and self._tag_picker is not None and hasattr(self._tag_picker, 'checked_tags'):
            self._checked_filter_tags = self._tag_picker.checked_tags()
        else:
            self._checked_filter_tags = set()
        self._tag_timer.start()

    def _clear_all_tag_filters(self):
        if hasattr(self, '_tag_input') and self._tag_input is not None:
            self._tag_input.clear()
        if hasattr(self, '_tag_picker') and self._tag_picker is not None and hasattr(self._tag_picker, 'clear_selection'):
            self._tag_picker.clear_selection()
        self._checked_filter_tags = set()
        self._apply_filter()

    def _tags_guard(self, operation):
        try:
            if self._tag_store is None:
                raise ValueError('Tag storage is unavailable. Check the tag status tooltip.')
            operation()
        except (ValueError, OSError, sqlite3.Error) as exc:
            QtWidgets.QMessageBox.warning(self, 'SoulAssetLib - Tags', str(exc))

    def _tags_reindex(self, entries):
        if not hasattr(self, '_tag_store') or self._tag_store is None:
            return
        try:
            from .asset_identity import IdentityStore
            aliases = IdentityStore().aliases()
            self._tag_store.migrate_keys(aliases)
            self._project_store.migrate_keys(aliases)
            self._tag_index = TagIndex(entries, self._tag_store.assignments())
            self._tag_counts_cache = None

            tag_counts = [(tag, len(keys)) for tag, keys in sorted(self._tag_index.postings.items())]
            if hasattr(self, '_tag_picker') and self._tag_picker is not None and hasattr(self._tag_picker, 'set_tags'):
                self._tag_picker.set_tags(tag_counts)

            if hasattr(self, '_tag_status') and self._tag_status is not None:
                self._tag_status.setText('{} tags'.format(len(self._tag_index.postings)))
                self._tag_status.setToolTip('Indexed tags include imported metadata, file formats, asset types and custom tags. Counts cover all indexed libraries.')
        except (ValueError, OSError, sqlite3.Error) as exc:
            if hasattr(self, '_tag_status') and self._tag_status is not None:
                self._tag_status.setText('Tag index unavailable')
                self._tag_status.setToolTip(str(exc))

    def _tags_active(self):
        has_checked = bool(getattr(self, '_checked_filter_tags', None))
        has_input = bool(getattr(self, '_tag_input', None) and self._tag_input.text().strip())
        return has_checked or has_input

    def _tags_filter_entries(self, entries):
        if not self._tags_active():
            return entries

        # Filter by checkable dropdown tags without writing to search field
        checked = getattr(self, '_checked_filter_tags', set())
        if checked:
            matching_keys = None
            for tag in checked:
                keys = self._tag_index.postings.get(tag, set())
                if matching_keys is None:
                    matching_keys = set(keys)
                else:
                    matching_keys.intersection_update(keys)
            if matching_keys is not None:
                entries = [e for e in entries if (getattr(e, '_soul_asset_key', None) or asset_key(e)) in matching_keys]
            else:
                entries = []

        # Filter by text tag input if present
        if getattr(self, '_tag_input', None) and self._tag_input.text().strip():
            try:
                mode = getattr(self, '_tag_mode', None)
                mode_text = mode.currentText() if mode is not None else 'ALL'
                keys = self._tag_index.select(self._tag_input.text(), mode_text)
                self._tag_input.setToolTip('Exact tags; commas separate them. Minus excludes a tag.')
                entries = [e for e in entries if (getattr(e, '_soul_asset_key', None) or asset_key(e)) in keys]
            except ValueError as exc:
                self._tag_input.setToolTip(str(exc))
                return []
        return entries

    def _tags_pick(self, index):
        if not hasattr(self, '_tag_picker'):
            return
        tag = self._tag_picker.itemData(index) if hasattr(self._tag_picker, 'itemData') else None
        if tag and hasattr(self, '_tag_input'):
            current = self._tag_input.text().strip().strip(',')
            self._tag_input.setText((current + ', ' if current else '') + tag)
        if hasattr(self._tag_picker, 'setCurrentIndex'):
            self._tag_picker.setCurrentIndex(0)

    def _tags_selection(self):
        entries = [e for e in self._grid.selected_entries() if e.asset_type != 'folder']
        if not entries:
            raise ValueError('Select one or more asset cards first.')
        return entries

    def _tags_edit(self, remove):
        def operation():
            entries = self._tags_selection()
            suggested = self._tag_index.suggestions(entries)
            text, ok = QtWidgets.QInputDialog.getText(self, 'Remove custom tags' if remove else 'Add custom tags',
                '{} selected assets. Separate tags with commas.\nSuggestions: {}'.format(len(entries), ', '.join(suggested[:8])))
            if ok and text.strip():
                tags = [t.strip() for t in text.split(',') if t.strip()]
                self._tag_store.edit([asset_key(e) for e in entries], tags, remove)
                self._tags_refresh()
        self._tags_guard(operation)

    def _tags_refresh(self):
        self._tags_reindex(self._all_entries)
        self._tags_guard(self._tags_views_refresh)
        self._apply_filter()

    def _tags_inspect(self):
        def operation():
            entries = self._tags_selection()
            common = set.intersection(*(set(e._filter_tags) for e in entries))
            custom = set().union(*(self._tag_index.custom.get(asset_key(e), set()) for e in entries))
            QtWidgets.QMessageBox.information(self, 'Selection tags',
                'Shared tags: {}\n\nCustom tags anywhere in selection: {}\n\nName-based suggestions (not automatically assigned): {}'.format(
                    ', '.join(sorted(common)) or '(none)', ', '.join(sorted(custom)) or '(none)',
                    ', '.join(self._tag_index.suggestions(entries)) or '(none)'))
        self._tags_guard(operation)

    def _tags_custom_choice(self, title):
        choices = sorted(set().union(*self._tag_store.assignments().values()))
        if not choices:
            raise ValueError('No custom tags have been added yet.')
        return QtWidgets.QInputDialog.getItem(self, title, 'Custom tag:', choices, 0, False)

    def _tags_rename(self):
        def operation():
            old, ok = self._tags_custom_choice('Rename / merge custom tag')
            if not ok: return
            new, ok = QtWidgets.QInputDialog.getText(self, 'Rename / merge', 'New tag (existing names merge memberships):', text=old)
            if ok:
                self._tag_store.rename(old, new)
                from .tag_index import normalize
                if hasattr(self, '_tag_input') and self._tag_input is not None:
                    positive, negative = parse_filter(self._tag_input.text())
                    if old in positive: positive.remove(old); positive.add(normalize(new))
                    if old in negative: negative.remove(old); negative.add(normalize(new))
                    self._tag_input.setText(', '.join(sorted(positive) + ['-' + t for t in sorted(negative)]))
                self._tags_refresh()
        self._tags_guard(operation)

    def _tags_delete(self):
        def operation():
            tag, ok = self._tags_custom_choice('Delete custom tag')
            if ok and QtWidgets.QMessageBox.question(self, 'Delete tag', 'Remove "{}" from all assets? Imported tags remain.'.format(tag),
                    QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No, QtWidgets.QMessageBox.No) == QtWidgets.QMessageBox.Yes:
                self._tag_store.delete(tag)
                self._tags_refresh()
        self._tags_guard(operation)

    def _tags_views_refresh(self):
        if not hasattr(self, '_tag_views') or self._tag_views is None:
            return
        selected = self._tag_views.currentData()
        self._tag_views.blockSignals(True)
        self._tag_views.clear()
        self._tag_views.addItem('Saved searches...', None)
        for name, rule in self._tag_store.views():
            self._tag_views.addItem(name, name)
        self._tag_views.setCurrentIndex(max(0, self._tag_views.findData(selected)))
        self._tag_views.blockSignals(False)

    def _tags_save_view(self):
        def operation():
            name, ok = QtWidgets.QInputDialog.getText(self, 'Save dynamic view', 'Name (saves search text + tag conditions; respects current library/collection scope):')
            if ok:
                mode = getattr(self, '_tag_mode', None)
                mode_text = mode.currentText() if mode is not None else 'ALL'
                self._tag_store.save_view(name, {'search': self._search.toPlainText(), 'tags': self._tag_input.text(), 'mode': mode_text})
                self._tags_views_refresh()
        self._tags_guard(operation)

    def _tags_view_changed(self, *args):
        if not hasattr(self, '_tag_views') or self._tag_views is None:
            return
        name = self._tag_views.currentData()
        if not name: return
        def operation():
            rule = dict(self._tag_store.views())[name]
            self._search.setPlainText(rule['search'])
            self._tag_input.setText(rule['tags'])
            if hasattr(self, '_tag_mode') and self._tag_mode is not None:
                self._tag_mode.setCurrentText(rule.get('mode', 'ALL'))
            self._apply_filter()
        self._tags_guard(operation)

    def _tags_delete_view(self):
        if not hasattr(self, '_tag_views') or self._tag_views is None:
            return
        name = self._tag_views.currentData()
        if not name: return
        def operation():
            if QtWidgets.QMessageBox.question(self, 'Delete saved search', 'Delete "{}"?'.format(name),
                    QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No, QtWidgets.QMessageBox.No) == QtWidgets.QMessageBox.Yes:
                self._tag_store.delete_view(name)
                self._tags_views_refresh()
        self._tags_guard(operation)

    def _tags_collection(self):
        def operation():
            if not self._tags_active():
                raise ValueError('Enter a tag filter first. This command snapshots matches across active indexed libraries.')
            entries = self._tags_filter_entries(self._active_entries)
            name_q, tag_queries = self._parse_search(self._search.toPlainText())
            keys = {asset_key(e) for e in entries if e.asset_type != 'folder' and self._entry_matches(e, name_q, tag_queries)}
            name, ok = QtWidgets.QInputDialog.getText(self, 'Snapshot tag results', '{} matches across active libraries. Collection name:'.format(len(keys)))
            if ok:
                identifier = self._project_store.create(name, keys)
                self._project_refresh(identifier)
                self._apply_filter()
        self._tags_guard(operation)

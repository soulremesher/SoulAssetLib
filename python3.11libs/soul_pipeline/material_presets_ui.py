"""Named look presets for an existing shader or populated Edit Material Properties LOP."""
import json
from . import material_presets as presets


def show(folder, node=None, parent=None, read_only=False):
    import hou
    try:
        from PySide6 import QtCore, QtWidgets
    except ImportError:
        from PySide2 import QtCore, QtWidgets
    dialog = QtWidgets.QDialog(parent)
    dialog.setWindowTitle('Material parameter presets')
    dialog.resize(850, 650)
    layout = QtWidgets.QVBoxLayout(dialog)
    info = QtWidgets.QLabel('Capture one selected shader / exposed uber shader interface, or a populated Edit Material Properties node.\nChoose fields below; Apply edits values on that node in one Houdini Undo step.')
    info.setWordWrap(True)
    layout.addWidget(info)
    location = QtWidgets.QLabel('Preset folder: ' + str(presets.directory(folder)))
    location.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
    layout.addWidget(location)
    target = QtWidgets.QLabel()
    layout.addWidget(target)
    choices = QtWidgets.QComboBox()
    layout.addWidget(choices)
    name = QtWidgets.QLineEdit()
    name.setPlaceholderText('Look name, e.g. Wet concrete / Polished copper')
    layout.addWidget(name)
    cross_type = QtWidgets.QCheckBox('Match parameter names across different node types (review compatible fields)')
    layout.addWidget(cross_type)
    table = QtWidgets.QTableWidget(0, 4)
    table.setHorizontalHeaderLabels(['Use', 'Parameter', 'Type', 'Saved value / compatibility'])
    table.horizontalHeader().setStretchLastSection(True)
    table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
    layout.addWidget(table)
    status = QtWidgets.QLabel()
    status.setWordWrap(True)
    layout.addWidget(status)
    state = {'node': node, 'data': None}
    selector_names = {'primpattern', 'primpath', 'primpaths', 'materialpath', 'matpath'}

    def warn(exc):
        QtWidgets.QMessageBox.warning(dialog, 'Material presets', str(exc))

    def fill(data):
        state['data'] = data
        name.setText(data.get('name', ''))
        if state['node'] is not None:
            target.setText('Target: {} ({})'.format(state['node'].path(), state['node'].type().name()))
        else:
            target.setText('Target: None (select a node in Houdini and click Capture)')
        table.setRowCount(0)
        allowed, reasons = set(), {}
        if state['node'] is not None:
            try:
                ready, skipped = presets.plan(state['node'], data, match_names=cross_type.isChecked())
                allowed = {p.name() for p, _ in ready}
                reasons = dict(skipped)
            except ValueError as exc:
                allowed, reasons = set(), {n: str(exc) for n in data.get('parameters', {})}
        for parameter, spec in data.get('parameters', {}).items():
            row = table.rowCount()
            table.insertRow(row)
            use = QtWidgets.QTableWidgetItem()
            use.setFlags(QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsUserCheckable)
            use.setCheckState(QtCore.Qt.Checked if (state['node'] is None or (parameter in allowed and parameter not in selector_names)) else QtCore.Qt.Unchecked)
            table.setItem(row, 0, use)
            table.setItem(row, 1, QtWidgets.QTableWidgetItem(parameter))
            table.setItem(row, 2, QtWidgets.QTableWidgetItem(spec.get('kind', 'Unknown')))
            value = json.dumps(spec.get('value', ''), ensure_ascii=False)
            detail = reasons.get(parameter, value)
            item = QtWidgets.QTableWidgetItem(detail)
            item.setToolTip(spec.get('label', parameter) + '\n' + value + '\n' + reasons.get(parameter, 'Compatible'))
            table.setItem(row, 3, item)
        table.resizeColumnsToContents()
        table.setColumnWidth(3, 400)
        num_fields = len(data.get('parameters', {}))
        if state['node'] is not None:
            status.setText('{} captured fields; {} compatible. Animated/driven and locked target values are preserved. Multiparm layouts must already match; texture paths remain references.'.format(num_fields, len(allowed)))
        else:
            status.setText('{} preset fields loaded. Select a node in Houdini to apply.'.format(num_fields))

    def refresh(selected_id=None):
        choices.blockSignals(True)
        choices.clear()
        choices.addItem('Current capture (unsaved)' if state['node'] is not None else 'Select a preset below...', None)
        preset_rows = presets.list_presets(folder)
        for data in preset_rows:
            choices.addItem('{} — {}'.format(data['name'], data['node_type']), data)
            if data['id'] == selected_id:
                choices.setCurrentIndex(choices.count() - 1)
        choices.blockSignals(False)

    def select(index):
        data = choices.itemData(index)
        if data:
            fill(data)
        elif state['node'] is not None:
            capture()

    def capture():
        try:
            nodes = hou.selectedNodes() if hou else []
            if len(nodes) != 1:
                raise ValueError('Select exactly one shader or material property node in Houdini.')
            state['node'] = nodes[0]
            fill(presets.capture(nodes[0], name.text() or nodes[0].name()))
            choices.blockSignals(True)
            choices.setCurrentIndex(0)
            choices.blockSignals(False)
        except Exception as exc:
            warn(exc)

    def names():
        return {table.item(row, 1).text() for row in range(table.rowCount())
                if table.item(row, 0).checkState() == QtCore.Qt.Checked}

    def save():
        try:
            if not state.get('data'):
                raise ValueError('Capture a node or select a preset to save.')
            selected = names()
            if not selected or not name.text().strip():
                raise ValueError('Enter a preset name and check at least one parameter.')
            data = dict(state['data'], name=name.text().strip(),
                        parameters={n: v for n, v in state['data']['parameters'].items() if n in selected})
            result = presets.save(folder, data)
            refresh(result['id'])
            fill(result)
            status.setText('Saved "{}" with {} fields.'.format(result['name'], len(selected)))
        except Exception as exc:
            warn(exc)

    def apply():
        try:
            if state['node'] is None:
                nodes = hou.selectedNodes() if hou else []
                if len(nodes) == 1:
                    state['node'] = nodes[0]
                else:
                    raise ValueError('Select exactly one shader or material property node in Houdini.')
            if not state.get('data'):
                raise ValueError('Select a preset to apply.')
            result = presets.apply(state['node'], state['data'], names(), cross_type.isChecked())
            status.setText('Applied {} fields to {}. {} skipped. Use Houdini Undo to revert.'.format(len(result['applied']), state['node'].path(), len(result['skipped'])))
        except Exception as exc:
            warn(exc)

    choices.currentIndexChanged.connect(select)
    cross_type.toggled.connect(lambda _: fill(state['data']) if state['data'] else None)
    buttons = QtWidgets.QHBoxLayout()
    for label, callback, enabled in [('Capture selected node', capture, True),
                                      ('Save checked as new preset', save, not read_only),
                                      ('Apply checked values', apply, True)]:
        button = QtWidgets.QPushButton(label)
        button.setEnabled(enabled)
        button.clicked.connect(callback)
        buttons.addWidget(button)
    layout.addLayout(buttons)
    refresh()
    if node is not None:
        fill(presets.capture(node, node.name()))
    elif choices.count() > 1:
        choices.setCurrentIndex(1)
    dialog.exec() if hasattr(dialog, 'exec') else dialog.exec_()

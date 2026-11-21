try:
    from PySide6.QtCore import Qt, QRect, QSize
    from PySide6.QtWidgets import (
        QCheckBox, QFormLayout, QLabel, QLayout, QSizePolicy, QStyle,
        QStyleOptionButton, QStylePainter, QToolButton, QVBoxLayout, QWidget,
        QHBoxLayout, QWidgetItem,
    )
except ImportError:
    from PySide2.QtCore import Qt, QRect, QSize
    from PySide2.QtWidgets import (
        QCheckBox, QFormLayout, QLabel, QLayout, QSizePolicy, QStyle,
        QStyleOptionButton, QStylePainter, QToolButton, QVBoxLayout, QWidget,
        QHBoxLayout, QWidgetItem,
    )

from .theme import theme
from .ui_helpers import ui_scale


class WrappingCheckBox(QCheckBox):
    def __init__(self, text='', parent=None):
        super().__init__(text, parent)
        self._label = QLabel(text, self)
        self._label.setWordWrap(True)
        self._label.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        policy = QSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)

    def _inset(self):
        return (self.style().pixelMetric(QStyle.PM_IndicatorWidth, None, self)
                + self.style().pixelMetric(QStyle.PM_CheckBoxLabelSpacing, None, self))

    def minimumSizeHint(self):
        return QSize(self._inset() + self._label.minimumSizeHint().width(),
                     super().sizeHint().height())

    def sizeHint(self):
        width = min(super().sizeHint().width(), round(theme.prefs_combo_w_major * ui_scale()))
        return QSize(width, self.heightForWidth(width))

    def heightForWidth(self, width):
        return max(super().sizeHint().height(), self._label.heightForWidth(max(1, width - self._inset())))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        inset = self._inset()
        self._label.setGeometry(inset, 0, max(0, self.width() - inset), self.height())

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, event):
        option = QStyleOptionButton()
        self.initStyleOption(option)
        option.text = ''
        painter = QStylePainter(self)
        painter.drawControl(QStyle.CE_CheckBox, option)


class PreferenceForm(QLayout):
    def __init__(self, spacing=None):
        super().__init__()
        self._rows = []
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(theme.prefs_row_gap if spacing is None else spacing)

    def addRow(self, *args):
        label = None
        if len(args) == 2 and isinstance(args[0], QLabel):
            label = args[0]
            label.setProperty('prefs_label_width', label.minimumWidth())
            label.setProperty('prefs_label_font_height', label.fontMetrics().height())
            label.setMinimumWidth(0)
            label.setMaximumWidth(QWidget().maximumWidth())
            label.setWordWrap(True)
            if not label.text():
                label.hide()
            self.addChildWidget(label)
            label = QWidgetItem(label)
        field = args[-1]
        if isinstance(field, QLayout):
            self.addChildLayout(field)
        else:
            self.addChildWidget(field)
            field = QWidgetItem(field)
        self._rows.append((label, field))
        self.invalidate()

    def addItem(self, item):
        self._rows.append((None, item))

    def count(self):
        return len(self._items())

    def _items(self):
        return [item for pair in self._rows for item in pair if item is not None]

    def itemAt(self, index):
        items = self._items()
        if 0 <= index < len(items):
            return items[index]
        return None

    def takeAt(self, index):
        item = self.itemAt(index)
        if item is not None:
            self._rows = [tuple(None if entry is item else entry for entry in pair)
                          for pair in self._rows]
        return item

    def _label_width(self):
        widths = []
        for label, field in self._rows:
            if label:
                widget = label.widget()
                widths.append(round(widget.property('prefs_label_width') * widget.fontMetrics().height()
                                    / max(1, widget.property('prefs_label_font_height'))))
        return max(widths, default=0)

    def _preferred_width(self):
        fields = max((field.sizeHint().width() for label, field in self._rows
                      if field and not field.isEmpty()), default=0)
        return self._label_width() + fields + self.spacing()

    def sizeHint(self):
        width = self._preferred_width()
        return QSize(width, self.heightForWidth(width))

    def minimumSize(self):
        width = max((field.minimumSize().width() for label, field in self._rows
                     if field and not field.isEmpty()), default=0)
        return QSize(width, 0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._arrange(QRect(0, 0, width, 0), False)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._arrange(rect, True)

    def _arrange(self, rect, apply):
        narrow = rect.width() < self._preferred_width()
        rail = self._label_width()
        y = 0
        for label, field in self._rows:
            if not field or field.isEmpty():
                continue
            if y:
                y += self.spacing()
            label_height = 0
            if label and not label.isEmpty():
                label_width = min(rect.width(), rail)
                label_height = label.heightForWidth(label_width)
                if label_height < 0:
                    label_height = label.sizeHint().height()
                if apply:
                    label.setGeometry(QRect(rect.x(), rect.y() + y, label_width, label_height))
                if narrow:
                    y += label_height + self.spacing()
            offset = rail + self.spacing() if label and not narrow else 0
            width = max(0, min(rect.width() - offset, field.maximumSize().width()))
            height = field.heightForWidth(width) if field.hasHeightForWidth() else field.sizeHint().height()
            height = max(height, field.minimumSize().height())
            if apply:
                field.setGeometry(QRect(rect.x() + offset, rect.y() + y, width, height))
            y += height if narrow else max(height, label_height)
        return y


class _FlowLayout(QLayout):
    def __init__(self, parent, gap, columns=None, stack_together=False, equal_height=False, center_items=False):
        super().__init__(parent)
        self._items = []
        self._columns = columns
        self._stack_together = stack_together
        self._equal_height = equal_height
        self._center_items = center_items
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(gap)

    def addItem(self, item):
        self._items.append(item)
        self.invalidate()

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._arrange(QRect(0, 0, width, 0), False)

    def minimumSize(self):
        items = [i for i in self._items if not i.isEmpty()]
        return QSize(max((i.minimumSize().width() for i in items), default=0), 0)

    def sizeHint(self):
        items = [i for i in self._items if not i.isEmpty()]
        width = sum(i.sizeHint().width() for i in items) + self.spacing() * max(0, len(items) - 1)
        return QSize(width, self.heightForWidth(width))

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._arrange(rect, True)

    def _arrange(self, rect, apply):
        items = [i for i in self._items if not i.isEmpty()]
        gap = self.spacing()
        preferred = max((i.sizeHint().width() for i in items), default=1)
        columns = min(self._columns or len(items), max(1, (rect.width() + gap) // max(1, preferred + gap)))
        if self._stack_together and columns < min(self._columns, len(items)):
            columns = 1
        cell = max(0, (rect.width() - gap * (columns - 1)) // max(1, columns))
        x, y, row_height, count = 0, 0, 0, 0
        placements = []
        for item in items:
            width = cell if self._columns else min(rect.width(), item.sizeHint().width())
            if count and ((self._columns and count == columns) or x + width > rect.width()):
                x, y, row_height, count = 0, y + row_height + gap, 0, 0
            height = item.heightForWidth(width) if item.hasHeightForWidth() else item.sizeHint().height()
            height = max(height, item.minimumSize().height())
            if apply:
                placements.append((item, QRect(rect.x() + x, rect.y() + y, width, height)))
            x += width + gap
            count += 1
            row_height = max(row_height, height)
        if apply:
            heights = {}
            if self._equal_height or self._center_items:
                for item, geometry in placements:
                    heights[geometry.y()] = max(heights.get(geometry.y(), 0), geometry.height())
            for item, geometry in placements:
                if self._equal_height:
                    geometry.setHeight(heights[geometry.y()])
                elif self._center_items:
                    geometry.translate(0, (heights[geometry.y()] - geometry.height()) // 2)
                item.setGeometry(geometry)
        return y + row_height


class PreferenceColumns(QWidget):
    def __init__(self, widgets, gap, columns=None, stack_together=False, equal_height=False):
        super().__init__()
        box = _FlowLayout(self, gap, columns or len(widgets), stack_together, equal_height)
        for widget in widgets:
            box.addWidget(widget)


class PreferenceActions(QWidget):
    def __init__(self, widgets, gap=None, center_items=False):
        super().__init__()
        box = _FlowLayout(self, theme.gap_sm if gap is None else gap, center_items=center_items)
        for widget in widgets:
            box.addWidget(widget)


class SingleLineHint(QLabel):
    def __init__(self, text):
        super().__init__(text)
        self._full_text = text
        self.setToolTip(text)
        self.setAccessibleName(text)

    def minimumSizeHint(self):
        return QSize(0, super().sizeHint().height())

    def sizeHint(self):
        hint = super().sizeHint()
        metrics = self.fontMetrics()
        hint.setWidth(hint.width() + metrics.horizontalAdvance(self._full_text)
                      - metrics.horizontalAdvance(self.text()))
        return hint

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.setText(self.fontMetrics().elidedText(self._full_text, Qt.ElideRight, self.contentsRect().width()))


class _PathLayout(_FlowLayout):
    def _arrange(self, rect, apply):
        field, button = self._items
        button_width = button.sizeHint().width()
        field_width = rect.width() - button_width - self.spacing()
        stacked = field_width < field.minimumSize().width()
        if stacked:
            field_width = rect.width()
        field_height = field.sizeHint().height()
        button_height = button.sizeHint().height()
        if apply:
            field.setGeometry(QRect(rect.x(), rect.y(), max(0, field_width), field_height))
            x = 0 if stacked else field_width + self.spacing()
            y = field_height + self.spacing() if stacked else 0
            button.setGeometry(QRect(rect.x() + x, rect.y() + y, button_width, button_height))
        return field_height + self.spacing() + button_height if stacked else max(field_height, button_height)


class PreferencePath(QWidget):
    def __init__(self, field, button):
        super().__init__()
        box = _PathLayout(self, theme.gap_sm)
        box.addWidget(field)
        box.addWidget(button)


def disclosure(layout, title, widgets):
    toggle = QToolButton()
    toggle.setCheckable(True)
    toggle.setArrowType(Qt.RightArrow)
    toggle.setAccessibleName(title)
    toggle.setStyleSheet(theme.disclosure_style())
    label = QLabel(title)
    label.setStyleSheet(theme.muted_label_style())
    label.setCursor(Qt.PointingHandCursor)
    label.mousePressEvent = lambda event: toggle.click()
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(theme.gap_sm)
    row.addWidget(toggle)
    row.addWidget(label)
    row.addStretch()
    layout.addLayout(row)
    body = QWidget()
    box = QVBoxLayout(body)
    box.setContentsMargins(theme.gap_xl, theme.gap_xs, 0, 0)
    box.setSpacing(theme.prefs_row_gap)
    for widget in widgets:
        box.addWidget(widget)
    body.hide()
    layout.addWidget(body)
    toggle.toggled.connect(body.setVisible)
    toggle.toggled.connect(lambda on: toggle.setArrowType(Qt.DownArrow if on else Qt.RightArrow))
    return toggle
